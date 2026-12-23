#Requires -Version 5.1
<#
.SYNOPSIS
  Create a timestamped PostgreSQL custom-format dump and a SHA-256 sidecar.

.DESCRIPTION
  Uses native pg_dump. Never overwrites an existing backup. Does not delete
  old backups. Passwords are not accepted as command-line arguments.

  Docker mode (-Container) uses the container local socket and does not
  require a password. Host mode uses pg_dump on PATH and reads PGPASSWORD
  from the environment when a password is required.

.EXAMPLE
  .\deploy\backup\backup-postgres.ps1 -Database day119_accept -OutputDir D:\WindowsTemp\day119accept-v9-current-backup -Container day119accept-postgres-1 -User day119_admin
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateNotNullOrEmpty()]
    [string]$Database,

    [Parameter(Mandatory = $true)]
    [ValidateNotNullOrEmpty()]
    [string]$OutputDir,

    [string]$Container = "",

    [string]$User = "postgres",

    [string]$HostName = "127.0.0.1",

    [int]$Port = 5432
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Write-BackupError {
    param([string]$Message)
    [Console]::Error.WriteLine("BACKUP_FAILED: $Message")
}

function Invoke-Native {
    param(
        [Parameter(Mandatory = $true)]
        [string]$FilePath,
        [Parameter(Mandatory = $true)]
        [string[]]$ArgumentList
    )
    & $FilePath @ArgumentList
    if ($LASTEXITCODE -ne 0) {
        throw "$FilePath exited with code $LASTEXITCODE"
    }
}

function Get-NativeOutput {
    param(
        [Parameter(Mandatory = $true)]
        [string]$FilePath,
        [Parameter(Mandatory = $true)]
        [string[]]$ArgumentList
    )
    $output = & $FilePath @ArgumentList 2>&1
    if ($LASTEXITCODE -ne 0) {
        $text = ($output | Out-String).Trim()
        throw "$FilePath exited with code $LASTEXITCODE. $text"
    }
    return $output
}

function ConvertTo-SafeFileToken {
    param([string]$Value)
    $token = [regex]::Replace($Value, "[^A-Za-z0-9._-]", "_")
    if ([string]::IsNullOrWhiteSpace($token)) {
        throw "Database name cannot be converted to a safe file name."
    }
    return $token
}

function Invoke-PsqlScalar {
    param([string]$Sql)
    if ($script:UseDocker) {
        $raw = Get-NativeOutput -FilePath "docker" -ArgumentList @(
            "exec", $Container, "psql", "-U", $User, "-d", $Database,
            "-v", "ON_ERROR_STOP=1", "-tA", "-c", $Sql
        )
    }
    else {
        $env:PGHOST = $HostName
        $env:PGPORT = "$Port"
        $env:PGUSER = $User
        $env:PGDATABASE = $Database
        $raw = Get-NativeOutput -FilePath "psql" -ArgumentList @(
            "-v", "ON_ERROR_STOP=1", "-tA", "-c", $Sql
        )
    }
    return (($raw | Out-String).Trim())
}

$script:UseDocker = -not [string]::IsNullOrWhiteSpace($Container)
$createdDump = $null
$createdHash = $null
$containerTmp = $null
$exitCode = 1

try {
    if ($Database -match "[\s]") {
        throw "Database name must not contain whitespace."
    }
    if ($User -match "[\s]") {
        throw "User name must not contain whitespace."
    }

    $resolvedOutputDir = $OutputDir
    if (-not [System.IO.Path]::IsPathRooted($resolvedOutputDir)) {
        $resolvedOutputDir = Join-Path (Get-Location) $resolvedOutputDir
    }
    $resolvedOutputDir = [System.IO.Path]::GetFullPath($resolvedOutputDir)

    if (Test-Path -LiteralPath $resolvedOutputDir) {
        $item = Get-Item -LiteralPath $resolvedOutputDir
        if (-not $item.PSIsContainer) {
            throw "OutputDir exists and is not a directory: $resolvedOutputDir"
        }
    }
    else {
        New-Item -ItemType Directory -Path $resolvedOutputDir | Out-Null
    }

    if ($script:UseDocker) {
        $running = Get-NativeOutput -FilePath "docker" -ArgumentList @(
            "inspect", "-f", "{{.State.Running}}", $Container
        )
        if ((($running | Out-String).Trim()) -ne "true") {
            throw "Container is not running: $Container"
        }
        Get-NativeOutput -FilePath "docker" -ArgumentList @(
            "exec", $Container, "pg_dump", "--version"
        ) | Out-Null
    }
    else {
        if (-not (Get-Command pg_dump -ErrorAction SilentlyContinue)) {
            throw "pg_dump was not found on PATH. Pass -Container to dump through Docker."
        }
        if (-not (Get-Command psql -ErrorAction SilentlyContinue)) {
            throw "psql was not found on PATH. Pass -Container to query through Docker."
        }
    }

    $currentDatabase = Invoke-PsqlScalar -Sql "SELECT current_database();"
    if ($currentDatabase -ne $Database) {
        throw "Connected database '$currentDatabase' does not match requested database '$Database'."
    }

    $postgresVersion = Invoke-PsqlScalar -Sql "SHOW server_version;"
    $flywayVersion = "unavailable"
    try {
        $flywayVersion = Invoke-PsqlScalar -Sql "SELECT COALESCE(MAX(version), 'none') FROM business.flyway_schema_history WHERE success;"
        if ([string]::IsNullOrWhiteSpace($flywayVersion)) {
            $flywayVersion = "unavailable"
        }
    }
    catch {
        $flywayVersion = "unavailable"
    }

    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $safeDb = ConvertTo-SafeFileToken -Value $Database
    $dumpName = "$safeDb-$stamp.dump"
    $dumpPath = Join-Path $resolvedOutputDir $dumpName
    $hashPath = "$dumpPath.sha256"

    if ((Test-Path -LiteralPath $dumpPath) -or (Test-Path -LiteralPath $hashPath)) {
        throw "Refusing to overwrite existing backup path: $dumpPath"
    }

    if ($script:UseDocker) {
        $containerTmp = "/tmp/$safeDb-$stamp-$PID.dump"
        Invoke-Native -FilePath "docker" -ArgumentList @(
            "exec", $Container, "pg_dump",
            "-U", $User, "-d", $Database, "-Fc", "-f", $containerTmp
        )
        Invoke-Native -FilePath "docker" -ArgumentList @(
            "cp", "${Container}:${containerTmp}", $dumpPath
        )
        $createdDump = $dumpPath
        Invoke-Native -FilePath "docker" -ArgumentList @(
            "exec", $Container, "rm", "-f", $containerTmp
        )
        $containerTmp = $null
    }
    else {
        $env:PGHOST = $HostName
        $env:PGPORT = "$Port"
        $env:PGUSER = $User
        $env:PGDATABASE = $Database
        Invoke-Native -FilePath "pg_dump" -ArgumentList @(
            "-Fc", "-f", $dumpPath, $Database
        )
        $createdDump = $dumpPath
    }

    if (-not (Test-Path -LiteralPath $dumpPath)) {
        throw "Dump file was not created: $dumpPath"
    }

    $dumpItem = Get-Item -LiteralPath $dumpPath
    if ($dumpItem.Length -le 0) {
        throw "Dump file is empty: $dumpPath"
    }

    $headerBytes = New-Object byte[] 5
    $stream = [System.IO.File]::OpenRead($dumpPath)
    try {
        $read = $stream.Read($headerBytes, 0, 5)
    }
    finally {
        $stream.Dispose()
    }
    $header = [System.Text.Encoding]::ASCII.GetString($headerBytes, 0, $read)
    if ($header -ne "PGDMP") {
        throw "Dump file is not PostgreSQL custom format: $dumpPath"
    }

    if ($script:UseDocker) {
        $verifyTmp = "/tmp/$safeDb-$stamp-$PID.verify.dump"
        Invoke-Native -FilePath "docker" -ArgumentList @(
            "cp", $dumpPath, "${Container}:${verifyTmp}"
        )
        try {
            Get-NativeOutput -FilePath "docker" -ArgumentList @(
                "exec", $Container, "pg_restore", "--list", $verifyTmp
            ) | Out-Null
        }
        finally {
            & docker exec $Container rm -f $verifyTmp | Out-Null
        }
    }
    elseif (Get-Command pg_restore -ErrorAction SilentlyContinue) {
        Get-NativeOutput -FilePath "pg_restore" -ArgumentList @("--list", $dumpPath) | Out-Null
    }

    $sha256 = (Get-FileHash -LiteralPath $dumpPath -Algorithm SHA256).Hash.ToUpperInvariant()
    $sidecar = "$sha256  $dumpName"
    [System.IO.File]::WriteAllText($hashPath, $sidecar + [Environment]::NewLine)
    $createdHash = $hashPath

    $recomputed = (Get-FileHash -LiteralPath $dumpPath -Algorithm SHA256).Hash.ToUpperInvariant()
    if ($recomputed -ne $sha256) {
        throw "SHA-256 changed between calculations for $dumpPath"
    }

    Write-Output "BACKUP_OK"
    Write-Output "path=$dumpPath"
    Write-Output "size_bytes=$($dumpItem.Length)"
    Write-Output "sha256=$sha256"
    Write-Output "sha256_file=$hashPath"
    Write-Output "database=$Database"
    Write-Output "postgres_version=$postgresVersion"
    Write-Output "flyway_version=$flywayVersion"
    Write-Output "format=custom"
    Write-Output "result=success"
    $exitCode = 0
}
catch {
    Write-BackupError -Message $_.Exception.Message
    if ($containerTmp -and $script:UseDocker) {
        & docker exec $Container rm -f $containerTmp 2>$null | Out-Null
    }
    if ($createdDump -and (Test-Path -LiteralPath $createdDump)) {
        Remove-Item -LiteralPath $createdDump -Force -ErrorAction SilentlyContinue
    }
    if ($createdHash -and (Test-Path -LiteralPath $createdHash)) {
        Remove-Item -LiteralPath $createdHash -Force -ErrorAction SilentlyContinue
    }
    $exitCode = 1
}

exit $exitCode
