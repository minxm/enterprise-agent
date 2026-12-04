"""Throwaway PostgreSQL + Redis for the Grant consume and Memory Recall tests.

    python tests/run_day105_grant_integration_env.py up
    python tests/run_day105_grant_integration_env.py status
    python tests/run_day105_grant_integration_env.py down

This is a second isolated stack, not the Day104 containers and not the Shadow
database. It follows the Day104 rules: loopback ports, an ``it_`` database,
tmpfs data, no Docker volume, and no repository-root ``.env``.

Auth objects come only from the formal draft scripts 001, 002–005 (via
``apply_phase1.sql``) and 010. Authorization scripts 006, 007 and 009 are not
copied into the container and are not executed. Agent schema migrations stay
with ``apply_migrations`` (``agent-python/migrations`` 001–007).
"""

from __future__ import annotations

import secrets
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ENV_DIR = Path(__file__).resolve().parent / "_integration"
ENV_FILE = ENV_DIR / "day105.env"
INIT_DIR = ROOT / "database" / "postgres" / "init"
AUTH_DIR = ROOT / "database" / "postgres" / "migrations" / "authorization"

PG_NAME = "enterprise-agent-it-pg-day105"
REDIS_NAME = "enterprise-agent-it-redis-day105"
PG_PORT = 55610
REDIS_PORT = 56410
DATABASE = "it_day105"
ADMIN = "it_admin"
PG_IMAGE = "pgvector/pgvector:0.8.7-pg16"
REDIS_IMAGE = "redis:7.4.12-alpine"
LABEL = "day105-integration"
# 生产库、Day73 演练库和现有 Shadow 库的 system_identifier。
KNOWN_IDENTIFIERS = {
    "7706444388902686758",
    "7712685834394865702",
    "7713836660027031590",
}
# 授权迁移 006、007、009 不在此列表中，脚本不会读取它们。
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


def docker(*args: str, check: bool = True, timeout: int = 180) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["docker", *args], capture_output=True, text=True, encoding="utf-8", timeout=timeout
    )
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise SystemExit(f"docker {args[0]} 失败: {detail[:400]}")
    return result


def docker_running() -> bool:
    try:
        return docker("info", check=False, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def container_state(name: str) -> str | None:
    result = docker("inspect", "-f", "{{.State.Status}}", name, check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def up() -> int:
    if not docker_running():
        print("Docker 没有运行。本脚本不会自行启动 Docker，也不会改用现有数据库。")
        return 2
    _refuse_forbidden_scripts()
    states = {name: container_state(name) for name in (PG_NAME, REDIS_NAME)}
    if any(states.values()):
        if not all(state == "running" for state in states.values()) or not ENV_FILE.is_file():
            print(f"发现同名容器但状态不完整: {states}。不会删除它们。")
            return 3
        print("Day105 隔离环境已经在运行，直接复用，不重新生成口令。")
    else:
        _create()
    if not wait_ready():
        print("隔离环境没有在时限内就绪。未删除容器。")
        return 4
    identity = _assert_target()
    _apply_auth_if_needed()
    _assert_auth_objects()
    print(
        f"PostgreSQL: 127.0.0.1:{PG_PORT} 库={identity['database']} "
        f"system_identifier={identity['system_identifier']}"
    )
    print(f"auth schema owner={_auth_owner()} consume_grant=已建立")
    print("未执行授权迁移 006、007、009。未连接生产库，未使用 day83_auth_shadow。")
    print(f"环境文件: {ENV_FILE}")
    print(f'$env:INTEGRATION_ENV_FILE="{ENV_FILE}"; $env:INTEGRATION_REQUIRED="1"')
    return 0


def _create() -> None:
    ENV_DIR.mkdir(parents=True, exist_ok=True)
    init_dir = _prepare_init_dir()
    passwords = {
        name: secrets.token_hex(24)
        for name in ("ADMIN", "BUSINESS_MIGRATOR", "BUSINESS_APP", "AGENT_MIGRATOR", "AGENT_APP", "REDIS")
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
    docker(
        "run", "-d", "--name", REDIS_NAME, "--label", f"enterprise-agent.purpose={LABEL}",
        "-e", f"REDISCLI_AUTH={passwords['REDIS']}",
        "-p", f"127.0.0.1:{REDIS_PORT}:6379",
        REDIS_IMAGE, "redis-server", "--requirepass", passwords["REDIS"],
        "--appendonly", "no", "--save", "", "--protected-mode", "yes",
    )
    ENV_FILE.write_text(
        "\n".join([
            "# Day105 隔离测试环境。由 run_day105_grant_integration_env.py 生成，不要提交。",
            "# 隔离标记沿用 Day104 检查器要求的值。库名、端口和容器都是 Day105 专用的。",
            "INTEGRATION_ISOLATED=day104",
            "POSTGRES_HOST=127.0.0.1",
            f"POSTGRES_PORT={PG_PORT}",
            f"POSTGRES_DB={DATABASE}",
            f"POSTGRES_ADMIN_USER={ADMIN}",
            f"POSTGRES_ADMIN_PASSWORD={passwords['ADMIN']}",
            f"AGENT_APP_PASSWORD={passwords['AGENT_APP']}",
            f"AGENT_MIGRATOR_PASSWORD={passwords['AGENT_MIGRATOR']}",
            f"AGENT_AUTHORIZER_PASSWORD={authorizer}",
            "REDIS_HOST=127.0.0.1",
            f"REDIS_PORT={REDIS_PORT}",
            f"REDIS_PASSWORD={passwords['REDIS']}",
            "",
        ]),
        encoding="utf-8",
    )


def _prepare_init_dir() -> Path:
    target = ENV_DIR / "day105-init"
    target.mkdir(parents=True, exist_ok=True)
    text = (INIT_DIR / "01-init.sh").read_bytes().replace(b"\r\n", b"\n")
    (target / "01-init.sh").write_bytes(text)
    return target


def wait_ready(timeout: float = 90) -> bool:
    deadline = time.monotonic() + timeout
    pg_ok = redis_ok = False
    while time.monotonic() < deadline:
        if not pg_ok:
            result = docker(
                "exec", PG_NAME, "psql", "-U", ADMIN, "-d", DATABASE, "-Atc",
                "select count(*) from pg_roles where rolname = 'agent_app'",
                check=False, timeout=20,
            )
            pg_ok = result.returncode == 0 and result.stdout.strip() == "1"
        if not redis_ok:
            # 已有容器可能没有 REDISCLI_AUTH，所以从环境文件传入，不打印口令。
            result = docker(
                "exec", "-e", f"REDISCLI_AUTH={_env_value('REDIS_PASSWORD')}",
                REDIS_NAME, "redis-cli", "--no-auth-warning", "ping",
                check=False, timeout=20,
            )
            redis_ok = result.stdout.strip() == "PONG"
        if pg_ok and redis_ok:
            return True
        time.sleep(2)
    return False


def _assert_target() -> dict[str, str]:
    published = docker("port", PG_NAME, "5432").stdout.strip()
    if published != f"127.0.0.1:{PG_PORT}":
        raise SystemExit(f"容器端口不是 127.0.0.1:{PG_PORT}，停止建库: {published}")
    database = _psql("select current_database()")
    identifier = _psql("select system_identifier from pg_control_system()")
    if database != DATABASE:
        raise SystemExit(f"当前库是 {database}，拒绝继续")
    if identifier in KNOWN_IDENTIFIERS:
        raise SystemExit("system_identifier 与生产或 Shadow 相同，拒绝继续")
    if database in {"enterprise", "postgres", "day83_auth_shadow"}:
        raise SystemExit("目标库名被拒绝")
    return {"database": database, "system_identifier": identifier, "owner": _auth_owner()}


def _auth_owner() -> str:
    owner = _psql("select coalesce(pg_get_userbyid(nspowner), '') from pg_namespace where nspname = 'auth'")
    return owner or "尚未建立"


def _apply_auth_if_needed() -> None:
    remote = "/tmp/day105-auth"
    docker("exec", PG_NAME, "mkdir", "-p", remote)
    local = ENV_DIR / "day105-auth"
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
            extra=[
                "-v", f"auth_authorizer_password={authorizer_password}",
                "-v", "rotate_authorizer_password=no",
            ],
        )
        _psql_file("apply_phase1.sql", remote)
    if _psql("select to_regprocedure('auth.grant_scope_frozen()') is not null") != "t":
        _psql_file("010_freeze_issued_grant_scope.sql", remote)
    # 001 只在角色不存在时写口令。这里再同步一次，保证环境文件里的口令可以登录。
    # 只作用于本容器的 agent_authorizer，不读取、不修改生产库。
    _psql("ALTER ROLE agent_authorizer PASSWORD " + _quote_literal(authorizer_password))


def _quote_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _assert_auth_objects() -> None:
    owner = _auth_owner()
    if owner != "agent_auth_owner":
        raise SystemExit(f"auth schema 所有者是 {owner or '缺失'}")
    present = _psql(
        "select count(*) from pg_proc p join pg_namespace n on n.oid = p.pronamespace "
        "where n.nspname = 'auth' and p.proname in "
        "('consume_grant','issue_memory_grant','current_context','revoke_unconsumed_grant')"
    )
    if present != "4":
        raise SystemExit(f"auth 函数不完整: {present}")
    frozen = _psql("select to_regprocedure('auth.grant_scope_frozen()') is not null")
    if frozen != "t":
        raise SystemExit("010 的范围冻结函数不存在")


def _psql(sql: str) -> str:
    result = docker(
        "exec", "-e", "PGCLIENTENCODING=UTF8", PG_NAME,
        "psql", "-U", ADMIN, "-d", DATABASE, "-v", "ON_ERROR_STOP=1", "-Atc", sql,
    )
    return result.stdout.strip()


def _psql_file(name: str, remote: str, extra: list[str] | None = None) -> None:
    wrapper = f"wrap_{name}"
    local = ENV_DIR / "day105-auth" / wrapper
    local.write_bytes(
        (
            "\\set ON_ERROR_STOP on\n"
            "select pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\n"
            f"\\ir {name}\n"
        ).encode()
    )
    docker("cp", str(local), f"{PG_NAME}:{remote}/{wrapper}")
    result = docker(
        "exec", "-e", "PGCLIENTENCODING=UTF8", PG_NAME,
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


def _refuse_forbidden_scripts() -> None:
    overlap = set(AUTH_FILES) & set(FORBIDDEN_AUTH_FILES)
    if overlap:
        raise SystemExit("禁止的授权迁移出现在执行列表中")


def down() -> int:
    if not docker_running():
        print("Docker 没有运行，无需清理。")
        return 0
    for name in (PG_NAME, REDIS_NAME):
        label = docker("inspect", "-f", "{{index .Config.Labels \"enterprise-agent.purpose\"}}", name, check=False)
        if label.returncode != 0:
            print(f"{name}: 不存在")
            continue
        if label.stdout.strip() != LABEL:
            print(f"{name}: 没有 Day105 标签，拒绝删除")
            return 6
        docker("rm", "-f", name)
        print(f"{name}: 已删除。tmpfs 数据随容器消失，未删除任何 Docker volume。")
    ENV_FILE.unlink(missing_ok=True)
    return 0


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else "status"
    if command == "up":
        return up()
    if command == "status":
        return up() if container_state(PG_NAME) == "running" else 1
    if command == "down":
        return down()
    print("用法: up | status | down")
    return 64


if __name__ == "__main__":
    sys.exit(main(sys.argv))
