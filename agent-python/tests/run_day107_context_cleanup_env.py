"""Throwaway PostgreSQL for transaction-context cleanup tests.

    python tests/run_day107_context_cleanup_env.py up

The database is tmpfs-backed and is not day83_auth_shadow, it_day105, or the
production database. Auth scripts are 001, 002-005 and 010. Scripts 006, 007
and 009 are not copied or executed. No repository-root .env is read. Redis is
not started and production Redis is not contacted.
"""

from __future__ import annotations

import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ENV_DIR = Path(__file__).resolve().parent / "_integration"
ENV_FILE = ENV_DIR / "day107.env"
INIT_DIR = ROOT / "database" / "postgres" / "init"
AUTH_DIR = ROOT / "database" / "postgres" / "migrations" / "authorization"

PG_NAME = "enterprise-agent-it-pg-day107"
PG_PORT = 55620
DATABASE = "it_day107"
ADMIN = "it_admin"
PG_IMAGE = "pgvector/pgvector:0.8.7-pg16"
LABEL = "day107-context-cleanup"
KNOWN_IDENTIFIERS = {
    "7706444388902686758",
    "7712685834394865702",
    "7713836660027031590",
    "7714949918365888551",
}
AUTH_FILES = (
    "001_create_authorization_roles.sql",
    "002_create_auth_schema.sql",
    "003_create_authorization_tables.sql",
    "004_create_authorization_functions.sql",
    "005_grant_authorization_privileges.sql",
    "apply_phase1.sql",
    "010_freeze_issued_grant_scope.sql",
)
FORBIDDEN_AUTH_FILES = (
    "006_add_memory_context_policies.sql",
    "007_replace_memory_guc_policies.sql",
    "009_add_checkpoint_context_policies.sql",
)
PRODUCTION_CONTAINERS = ("enterprise-agent-postgres-1", "enterprise-agent-redis-1", "enterprise-agent-minio-1")


def docker(*args: str, check: bool = True, timeout: int = 180) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [_docker_bin(), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
    )
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise SystemExit(f"docker {args[0]} 失败: {detail[:400]}")
    return result


def _docker_bin() -> str:
    found = shutil.which("docker")
    if found:
        return found
    windows = Path(r"C:\Users\kongmo\AppData\Local\Programs\DockerDesktop\resources\bin\docker.exe")
    if windows.is_file():
        return str(windows)
    raise SystemExit("找不到 docker，可执行文件不在 PATH 中")


def container_state(name: str) -> str | None:
    result = docker("inspect", "-f", "{{.State.Status}}", name, check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def up() -> int:
    if docker("info", check=False, timeout=30).returncode != 0:
        print("Docker 没有运行。不会改用现有数据库。")
        return 2
    if set(AUTH_FILES) & set(FORBIDDEN_AUTH_FILES):
        raise SystemExit("禁止的授权迁移出现在执行列表中")
    state = container_state(PG_NAME)
    if state and (state != "running" or not ENV_FILE.is_file()):
        print(f"发现同名容器但状态不完整: {state}。不会删除它。")
        return 3
    if not state:
        _create()
    if not _wait_ready():
        print("隔离库没有在时限内就绪。未删除容器。")
        return 4
    identity = _assert_target()
    _apply_auth_if_needed()
    _assert_cleanup_contract()
    print(
        f"PostgreSQL: 127.0.0.1:{PG_PORT} 库={identity['database']} "
        f"system_identifier={identity['system_identifier']}"
    )
    print("未执行授权迁移 006、007、009。未连接生产库，未连接 Redis。")
    print("production_database_observation=unknown")
    print(f"环境文件: {ENV_FILE}")
    return 0


def _create() -> None:
    ENV_DIR.mkdir(parents=True, exist_ok=True)
    init_dir = ENV_DIR / "day107-init"
    init_dir.mkdir(parents=True, exist_ok=True)
    (init_dir / "01-init.sh").write_bytes((INIT_DIR / "01-init.sh").read_bytes().replace(b"\r\n", b"\n"))
    passwords = {
        name: secrets.token_hex(24)
        for name in ("ADMIN", "BUSINESS_MIGRATOR", "BUSINESS_APP", "AGENT_MIGRATOR", "AGENT_APP")
    }
    authorizer = secrets.token_hex(24)
    docker(
        "run", "-d", "--name", PG_NAME, "--label", f"enterprise-agent.purpose={LABEL}",
        "-e", f"POSTGRES_DB={DATABASE}",
        "-e", f"POSTGRES_USER={ADMIN}",
        "-e", f"POSTGRES_PASSWORD={passwords['ADMIN']}",
        "-e", f"BUSINESS_MIGRATOR_PASSWORD={passwords['BUSINESS_MIGRATOR']}",
        "-e", f"BUSINESS_APP_PASSWORD={passwords['BUSINESS_APP']}",
        "-e", f"AGENT_MIGRATOR_PASSWORD={passwords['AGENT_MIGRATOR']}",
        "-e", f"AGENT_APP_PASSWORD={passwords['AGENT_APP']}",
        "--tmpfs", "/var/lib/postgresql/data:rw",
        "-v", f"{init_dir}:/docker-entrypoint-initdb.d:ro",
        "-p", f"127.0.0.1:{PG_PORT}:5432",
        PG_IMAGE,
    )
    ENV_FILE.write_text(
        "\n".join([
            "# Day107 隔离测试环境。由 run_day107_context_cleanup_env.py 生成，不要提交。",
            "INTEGRATION_ISOLATED=day104",
            "POSTGRES_HOST=127.0.0.1",
            f"POSTGRES_PORT={PG_PORT}",
            f"POSTGRES_DB={DATABASE}",
            f"POSTGRES_ADMIN_USER={ADMIN}",
            f"POSTGRES_ADMIN_PASSWORD={passwords['ADMIN']}",
            f"AGENT_APP_PASSWORD={passwords['AGENT_APP']}",
            f"AGENT_MIGRATOR_PASSWORD={passwords['AGENT_MIGRATOR']}",
            f"BUSINESS_APP_PASSWORD={passwords['BUSINESS_APP']}",
            f"AGENT_AUTHORIZER_PASSWORD={authorizer}",
            "",
        ]),
        encoding="utf-8",
    )


def _wait_ready(timeout: float = 90) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = docker(
            "exec", PG_NAME, "psql", "-U", ADMIN, "-d", DATABASE, "-Atc",
            "select count(*) from pg_roles where rolname = 'agent_app'",
            check=False, timeout=20,
        )
        if result.returncode == 0 and result.stdout.strip() == "1":
            return True
        time.sleep(1)
    return False


def _assert_target() -> dict[str, str]:
    published = docker("port", PG_NAME, "5432").stdout.strip()
    if published != f"127.0.0.1:{PG_PORT}":
        raise SystemExit(f"容器端口不是 127.0.0.1:{PG_PORT}")
    database = _psql("select current_database()")
    identifier = _psql("select system_identifier from pg_control_system()")
    if database != DATABASE or database in {"enterprise", "postgres", "day83_auth_shadow", "it_day105"}:
        raise SystemExit(f"当前库是 {database}，拒绝继续")
    if identifier in KNOWN_IDENTIFIERS:
        raise SystemExit("system_identifier 与生产、Shadow 或 Day105 相同，拒绝继续")
    return {"database": database, "system_identifier": identifier}


def _apply_auth_if_needed() -> None:
    remote = "/tmp/day107-auth"
    docker("exec", PG_NAME, "mkdir", "-p", remote)
    local = ENV_DIR / "day107-auth"
    local.mkdir(parents=True, exist_ok=True)
    for name in AUTH_FILES:
        text = (AUTH_DIR / name).read_bytes().replace(b"\r\n", b"\n")
        (local / name).write_bytes(text)
        docker("cp", str(local / name), f"{PG_NAME}:{remote}/{name}")
    authorizer_password = _env_value("AGENT_AUTHORIZER_PASSWORD")
    if _psql("select to_regnamespace('auth') is not null") != "t":
        _psql_file(
            "001_create_authorization_roles.sql",
            remote,
            extra=["-v", f"auth_authorizer_password={authorizer_password}", "-v", "rotate_authorizer_password=no"],
        )
        _psql_file("apply_phase1.sql", remote)
    if _psql("select to_regprocedure('auth.grant_scope_frozen()') is not null") != "t":
        _psql_file("010_freeze_issued_grant_scope.sql", remote)
    _psql("ALTER ROLE agent_authorizer PASSWORD " + _quote_literal(authorizer_password))


def _assert_cleanup_contract() -> None:
    owner = _psql(
        "select rolname from pg_proc p join pg_namespace n on n.oid = p.pronamespace "
        "join pg_roles r on r.oid = p.proowner "
        "where n.nspname = 'auth' and p.proname = 'cleanup_finished_contexts'"
    )
    if owner != "agent_auth_context_owner":
        raise SystemExit(f"cleanup_finished_contexts 所有者是 {owner or '缺失'}")
    config = _psql(
        "select coalesce(array_to_string(proconfig, ','), '') from pg_proc p "
        "join pg_namespace n on n.oid = p.pronamespace "
        "where n.nspname = 'auth' and p.proname = 'cleanup_finished_contexts'"
    )
    if "statement_timeout=2s" not in config:
        raise SystemExit(f"清理函数没有 2 秒语句时限: {config}")
    denied = _psql(
        "select has_function_privilege('agent_app', 'auth.cleanup_finished_contexts()', 'EXECUTE')::text "
        "|| '|' || has_function_privilege('business_app', 'auth.cleanup_finished_contexts()', 'EXECUTE')::text"
    )
    if denied != "false|false":
        raise SystemExit(f"业务角色获得了清理权限: {denied}")


def _quote_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _psql(sql: str) -> str:
    result = docker(
        "exec", "-e", "PGCLIENTENCODING=UTF8", PG_NAME,
        "psql", "-U", ADMIN, "-d", DATABASE, "-v", "ON_ERROR_STOP=1", "-Atc", sql,
    )
    return result.stdout.strip()


def _psql_file(name: str, remote: str, extra: list[str] | None = None) -> None:
    wrapper = f"wrap_{name}"
    local = ENV_DIR / "day107-auth" / wrapper
    local.write_bytes(
        (
            "\\set ON_ERROR_STOP on\n"
            "select pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\n"
            f"\\ir {name}\n"
        ).encode()
    )
    docker("cp", str(local), f"{PG_NAME}:{remote}/{wrapper}")
    result = docker(
        "exec", "-w", remote, "-e", "PGCLIENTENCODING=UTF8", PG_NAME,
        "psql", "-U", ADMIN, "-d", DATABASE, "-v", "ON_ERROR_STOP=1",
        *(extra or []),
        "-f", f"{remote}/{wrapper}",
        check=False, timeout=180,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise SystemExit(f"{name} 失败: {detail[:500]}")


def _env_value(key: str) -> str:
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        if line.startswith(key + "="):
            return line.split("=", 1)[1].strip()
    raise SystemExit(f"环境文件缺少 {key}")


def production_container_observation() -> dict[str, object]:
    containers: dict[str, object] = {}
    for name in PRODUCTION_CONTAINERS:
        completed = docker(
            "inspect", "-f", "{{.Id}}|{{.State.Status}}|{{.State.StartedAt}}|{{.RestartCount}}",
            name, check=False,
        )
        if completed.returncode != 0:
            containers[name] = {"present": False}
            continue
        identifier, status, started, restarts = completed.stdout.strip().split("|")
        containers[name] = {
            "id": identifier[:12],
            "status": status,
            "started_at": started,
            "restart_count": int(restarts),
        }
    return {"env_file_read": False, "database_connected": False, "containers": containers}


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else "up"
    if command == "up":
        return up()
    print("用法: up")
    return 64


if __name__ == "__main__":
    sys.exit(main(sys.argv))
