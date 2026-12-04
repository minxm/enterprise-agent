"""Start an isolated approval database and run the approval tests.

The database is tmpfs, loopback port 55630, name it_day108_approval.
This script does not read the repository-root .env, does not connect to
production, and does not delete a volume.
"""

from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PYTHON = ROOT / "agent-python"
JAVA = ROOT / "backend-java"
ENV_FILE = PYTHON / "tests" / "_integration" / "day108.env"
CONTAINER = "enterprise-agent-it-pg-day108"
IMAGE = "pgvector/pgvector:0.8.7-pg16"
PORT = 55630
DB = "it_day108_approval"
DOCKER = os.environ.get("DOCKER_EXE") or shutil.which("docker") or r"C:\Users\kongmo\AppData\Local\Programs\DockerDesktop\resources\bin\docker.exe"
FORBIDDEN = {
    "7706444388902686758",
    "7712685834394865702",
    "7713836660027031590",
    "7714949918365888551",
    "7714984497919598637",
}


def run(args: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, check=False, text=True, capture_output=True, **kwargs)


def require_ok(result: subprocess.CompletedProcess[str], label: str) -> None:
    if result.returncode != 0:
        detail = result.stderr or result.stdout or ""
        for value in list(os.environ.values()):
            if isinstance(value, str) and len(value) >= 16:
                detail = detail.replace(value, "redacted")
        raise SystemExit(f"{label} failed\n{detail[-2000:]}")


def load_env() -> dict[str, str]:
    if ENV_FILE.exists():
        values = {}
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key] = value
        return values
    values = {
        "POSTGRES_PASSWORD": secrets.token_hex(24),
        "BUSINESS_MIGRATOR_PASSWORD": secrets.token_hex(24),
        "BUSINESS_APP_PASSWORD": secrets.token_hex(24),
        "AGENT_MIGRATOR_PASSWORD": secrets.token_hex(24),
        "AGENT_APP_PASSWORD": secrets.token_hex(24),
    }
    return values


def save_env(values: dict[str, str]) -> None:
    ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"{key}={value}" for key, value in values.items()]
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def container_running() -> bool:
    result = run([DOCKER, "inspect", "-f", "{{.State.Running}}", CONTAINER])
    return result.returncode == 0 and result.stdout.strip() == "true"


def ensure_container(values: dict[str, str]) -> None:
    if run([DOCKER, "inspect", CONTAINER]).returncode == 0:
        if not container_running():
            require_ok(run([DOCKER, "start", CONTAINER]), "start existing isolated postgres")
        return
    require_ok(run([
        DOCKER, "run", "-d", "--name", CONTAINER,
        "--tmpfs", "/var/lib/postgresql/data",
        "-p", f"127.0.0.1:{PORT}:5432",
        "-e", "POSTGRES_USER=it_admin",
        "-e", f"POSTGRES_PASSWORD={values['POSTGRES_PASSWORD']}",
        "-e", f"POSTGRES_DB={DB}",
        "-e", f"BUSINESS_MIGRATOR_PASSWORD={values['BUSINESS_MIGRATOR_PASSWORD']}",
        "-e", f"BUSINESS_APP_PASSWORD={values['BUSINESS_APP_PASSWORD']}",
        "-e", f"AGENT_MIGRATOR_PASSWORD={values['AGENT_MIGRATOR_PASSWORD']}",
        "-e", f"AGENT_APP_PASSWORD={values['AGENT_APP_PASSWORD']}",
        "--label", "enterprise-agent.purpose=day108-approval",
        IMAGE,
    ]), "create isolated postgres")


def wait_ready(values: dict[str, str]) -> None:
    for _ in range(60):
        result = run([
            DOCKER, "exec", "-e", f"PGPASSWORD={values['POSTGRES_PASSWORD']}", CONTAINER,
            "pg_isready", "-h", "127.0.0.1", "-U", "it_admin", "-d", DB,
        ])
        if result.returncode == 0:
            return
        time.sleep(1)
    raise SystemExit("isolated postgres did not become ready")


def psql(values: dict[str, str], user: str, password_key: str, sql: str) -> str:
    result = run([
        DOCKER, "exec", "-e", f"PGPASSWORD={values[password_key]}", "-i", CONTAINER,
        "psql", "-h", "127.0.0.1", "-U", user, "-d", DB, "-v", "ON_ERROR_STOP=1", "-tA",
    ], input=sql)
    require_ok(result, f"psql {user}")
    return result.stdout.strip()


def sync_passwords(values: dict[str, str]) -> None:
    sql = "\n".join(
        f"ALTER ROLE {role} PASSWORD '{values[key]}';"
        for role, key in (
            ("business_app", "BUSINESS_APP_PASSWORD"),
            ("business_migrator", "BUSINESS_MIGRATOR_PASSWORD"),
            ("agent_app", "AGENT_APP_PASSWORD"),
            ("agent_migrator", "AGENT_MIGRATOR_PASSWORD"),
        )
    )
    result = run([
        DOCKER, "exec", "-e", f"PGPASSWORD={values['POSTGRES_PASSWORD']}", "-i", CONTAINER,
        "psql", "-h", "127.0.0.1", "-U", "it_admin", "-d", DB, "-v", "ON_ERROR_STOP=1",
    ], input=sql)
    require_ok(result, "sync isolated role passwords")


def apply_sql(values: dict[str, str]) -> None:
    exists = psql(values, "it_admin", "POSTGRES_PASSWORD",
                  "select to_regclass('business.approval_task') is not null")
    if exists == "t":
        return
    schema = psql(values, "it_admin", "POSTGRES_PASSWORD",
                  "select exists (select 1 from information_schema.schemata where schema_name = 'business')")
    staging = PYTHON / "tests" / "_integration" / "day108_sql"
    staging.mkdir(parents=True, exist_ok=True)
    if schema != "t":
        init = (ROOT / "database" / "postgres" / "init" / "01-init.sh").read_bytes().replace(b"\r\n", b"\n")
        (staging / "01-init.sh").write_bytes(init)
        require_ok(run([DOCKER, "cp", str(staging / "01-init.sh"), f"{CONTAINER}:/tmp/01-init.sh"]), "copy init")
        require_ok(run([DOCKER, "exec", CONTAINER, "bash", "/tmp/01-init.sh"]), "apply roles")
    migration_dir = JAVA / "src" / "main" / "resources" / "db" / "migration"
    names = ["V7__create_approval_task.sql"] if schema == "t" else [path.name for path in sorted(migration_dir.glob("V*.sql"))]
    for name in names:
        path = migration_dir / name
        text = path.read_bytes().replace(b"\r\n", b"\n")
        target = staging / path.name
        target.write_bytes(text)
        require_ok(run([DOCKER, "cp", str(target), f"{CONTAINER}:/tmp/{path.name}"]), f"copy {path.name}")
        require_ok(run([
            DOCKER, "exec", "-e", f"PGPASSWORD={values['BUSINESS_MIGRATOR_PASSWORD']}", CONTAINER,
            "psql", "-h", "127.0.0.1", "-U", "business_migrator", "-d", DB,
            "-v", "ON_ERROR_STOP=1", "-f", f"/tmp/{path.name}",
        ]), f"apply {path.name}")


def main() -> None:
    if not Path(DOCKER).exists() and shutil.which(DOCKER) is None:
        raise SystemExit("docker is not available")
    values = load_env()
    if not ENV_FILE.exists():
        save_env(values)
    ensure_container(values)
    wait_ready(values)
    identifier = psql(values, "it_admin", "POSTGRES_PASSWORD",
                      "select system_identifier from pg_control_system()")
    if identifier in FORBIDDEN:
        raise SystemExit("isolated database identifier collided with a known database")
    apply_sql(values)
    sync_passwords(values)
    dsn = (
        "postgresql://agent_migrator:"
        f"{values['AGENT_MIGRATOR_PASSWORD']}@127.0.0.1:{PORT}/{DB}?options=-csearch_path%3Dagent"
    )
    values["APPROVAL_IT_JDBC_URL"] = f"jdbc:postgresql://127.0.0.1:{PORT}/{DB}"
    values["APPROVAL_IT_USER"] = "business_app"
    values["APPROVAL_IT_PASSWORD"] = values["BUSINESS_APP_PASSWORD"]
    values["APPROVAL_IT_CHECKPOINT_DSN"] = dsn
    save_env(values)
    env = os.environ.copy()
    for key in (
        "BUSINESS_APP_PASSWORD", "BUSINESS_MIGRATOR_PASSWORD", "AGENT_APP_PASSWORD",
        "AGENT_MIGRATOR_PASSWORD", "REDIS_PASSWORD", "POSTGRES_PASSWORD",
    ):
        env.pop(key, None)
    env["JWT_SECRET"] = "day108-approval-jwt-secret-not-production"
    env["APPROVAL_IT_JDBC_URL"] = values["APPROVAL_IT_JDBC_URL"]
    env["APPROVAL_IT_USER"] = "business_app"
    env["APPROVAL_IT_PASSWORD"] = values["BUSINESS_APP_PASSWORD"]
    env["APPROVAL_IT_CHECKPOINT_DSN"] = dsn
    env["JAVA_HOME"] = env.get("JAVA_HOME") or r"D:\Program Files\Java\jdk-25.0.4.1+1"
    mvn = r"D:\Programs\maven\apache-maven-3.9.11\bin\mvn.cmd"
    result = subprocess.run(
        [mvn, "-q", "-Dtest=ApprovalServiceTest,ApprovalControllerTest,HttpApprovalNotifierTest,InternalApprovalControllerTest,ApprovalPersistenceTest,ApprovalLoopTest", "test"],
        cwd=JAVA,
        env=env,
        check=False,
    )
    print(f"isolated_database={DB}")
    print(f"isolated_port={PORT}")
    print(f"system_identifier={identifier}")
    print(f"maven_exit={result.returncode}")
    if result.returncode != 0:
        raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
