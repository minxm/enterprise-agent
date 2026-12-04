"""Create, inspect and remove the throwaway PostgreSQL + Redis pair used by the real-service tests.

    python tests/run_day104_integration_env.py up
    python tests/run_day104_integration_env.py status
    python tests/run_day104_integration_env.py down

What it guarantees:

* Two new containers with fixed names (``enterprise-agent-it-pg`` and
  ``enterprise-agent-it-redis``), host ports 55600 and 56400 on 127.0.0.1.
* Data lives in tmpfs. No Docker volume is created and none is removed.
* Passwords are generated here and written only to ``tests/_integration/it.env``
  (git-ignored). Nothing is copied from the repository-root ``.env``; that file
  is never opened.
* ``down`` removes only the two containers above. It never touches any other
  container, volume or the Shadow stack.
* If Docker is not running the script stops and says so. It does not start Docker.
"""

from __future__ import annotations

import secrets
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ENV_DIR = Path(__file__).resolve().parent / "_integration"
ENV_FILE = ENV_DIR / "it.env"
INIT_DIR = ROOT / "database" / "postgres" / "init"

PG_NAME = "enterprise-agent-it-pg"
REDIS_NAME = "enterprise-agent-it-redis"
PG_PORT = 55600
REDIS_PORT = 56400
DATABASE = "it_day104"
ADMIN = "it_admin"
PG_IMAGE = "pgvector/pgvector:0.8.7-pg16"
REDIS_IMAGE = "redis:7.4.12-alpine"
LABEL = "enterprise-agent.purpose=day104-integration"
# 生产库和 Shadow 库的 system_identifier。隔离库必须和它们都不同。
KNOWN_IDENTIFIERS = {"7706444388902686758", "7713836660027031590"}


def docker(*args: str, check: bool = True, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["docker", *args], capture_output=True, text=True, encoding="utf-8", timeout=timeout
    )
    if check and result.returncode != 0:
        raise SystemExit(f"docker {args[0]} 失败: {result.stderr.strip()[:300]}")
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
        print("Docker 没有运行。本脚本不会自行启动 Docker，请先确认后再启动。")
        return 2
    states = {name: container_state(name) for name in (PG_NAME, REDIS_NAME)}
    if any(states.values()):
        if all(state == "running" for state in states.values()) and ENV_FILE.is_file():
            print("隔离环境已经在运行，直接复用。")
            return status()
        print(f"发现同名容器但状态不完整: {states}。不会删除它们，请先运行 down 或手动处理。")
        return 3
    ENV_DIR.mkdir(parents=True, exist_ok=True)
    init_dir = prepare_init_dir()
    passwords = {name: secrets.token_urlsafe(24) for name in (
        "ADMIN", "BUSINESS_MIGRATOR", "BUSINESS_APP", "AGENT_MIGRATOR", "AGENT_APP", "REDIS",
    )}
    docker(
        "run", "-d", "--name", PG_NAME, "--label", LABEL,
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
        "run", "-d", "--name", REDIS_NAME, "--label", LABEL,
        "-e", f"REDISCLI_AUTH={passwords['REDIS']}",
        "-p", f"127.0.0.1:{REDIS_PORT}:6379",
        REDIS_IMAGE, "redis-server", "--requirepass", passwords["REDIS"],
        "--appendonly", "no", "--save", "", "--protected-mode", "yes",
    )
    ENV_FILE.write_text(
        "\n".join([
            "# 隔离测试环境。由 run_day104_integration_env.py 生成，不要提交。",
            "INTEGRATION_ISOLATED=day104",
            "POSTGRES_HOST=127.0.0.1",
            f"POSTGRES_PORT={PG_PORT}",
            f"POSTGRES_DB={DATABASE}",
            f"POSTGRES_ADMIN_USER={ADMIN}",
            f"POSTGRES_ADMIN_PASSWORD={passwords['ADMIN']}",
            f"AGENT_APP_PASSWORD={passwords['AGENT_APP']}",
            f"AGENT_MIGRATOR_PASSWORD={passwords['AGENT_MIGRATOR']}",
            "REDIS_HOST=127.0.0.1",
            f"REDIS_PORT={REDIS_PORT}",
            f"REDIS_PASSWORD={passwords['REDIS']}",
            "",
        ]),
        encoding="utf-8",
    )
    if not wait_ready():
        print("隔离环境没有在时限内就绪，请查看 docker logs。")
        return 4
    return status()


def prepare_init_dir() -> Path:
    """Copy 01-init.sh with LF endings.

    Only the role and schema bootstrap is needed. 02-authorizer.sh is optional and
    does nothing without AGENT_AUTHORIZER_PASSWORD; on Windows checkouts it may carry
    CRLF line endings, which stops the container from starting.
    """
    target = ENV_DIR / "init"
    target.mkdir(parents=True, exist_ok=True)
    text = (INIT_DIR / "01-init.sh").read_bytes().replace(b"\r\n", b"\n")
    (target / "01-init.sh").write_bytes(text)
    return target


def wait_ready(timeout: float = 90) -> bool:
    deadline = time.monotonic() + timeout
    pg_ok = redis_ok = False
    while time.monotonic() < deadline:
        if not pg_ok:
            # 初始化脚本跑完后 PostgreSQL 会重启一次，所以要求能以业务角色真正查询。
            result = docker(
                "exec", PG_NAME, "psql", "-U", ADMIN, "-d", DATABASE, "-Atc",
                "select count(*) from pg_roles where rolname = 'agent_app'",
                check=False, timeout=20,
            )
            pg_ok = result.returncode == 0 and result.stdout.strip() == "1"
        if not redis_ok:
            result = docker("exec", REDIS_NAME, "redis-cli", "ping", check=False, timeout=20)
            redis_ok = "PONG" in result.stdout
        if pg_ok and redis_ok:
            return True
        time.sleep(2)
    return False


def status() -> int:
    if not docker_running():
        print("Docker 没有运行。")
        return 2
    for name in (PG_NAME, REDIS_NAME):
        print(f"{name}: {container_state(name) or '不存在'}")
    if container_state(PG_NAME) != "running" or container_state(REDIS_NAME) != "running":
        return 1
    identifier = docker(
        "exec", PG_NAME, "psql", "-U", ADMIN, "-d", DATABASE, "-Atc",
        "select system_identifier from pg_control_system()",
    ).stdout.strip()
    database = docker(
        "exec", PG_NAME, "psql", "-U", ADMIN, "-d", DATABASE, "-Atc", "select current_database()",
    ).stdout.strip()
    extension = docker(
        "exec", PG_NAME, "psql", "-U", ADMIN, "-d", DATABASE, "-Atc",
        "select extversion from pg_extension where extname = 'vector'",
    ).stdout.strip()
    print(f"PostgreSQL: 127.0.0.1:{PG_PORT} 库={database} system_identifier={identifier} pgvector={extension or '无'}")
    if identifier in KNOWN_IDENTIFIERS:
        print("隔离检查失败：system_identifier 与生产或 Shadow 相同。")
        return 5
    print(f"Redis: 127.0.0.1:{REDIS_PORT} 独立实例，仅用测试专用密码")
    print(f"环境文件: {ENV_FILE}（已列入 .gitignore）")
    print(f'用法: $env:INTEGRATION_ENV_FILE="{ENV_FILE}"; $env:INTEGRATION_REQUIRED="1"; pytest ...')
    return 0


def down() -> int:
    if not docker_running():
        print("Docker 没有运行，无需清理。")
        return 0
    for name in (PG_NAME, REDIS_NAME):
        label = docker("inspect", "-f", "{{index .Config.Labels \"enterprise-agent.purpose\"}}", name, check=False)
        if label.returncode != 0:
            print(f"{name}: 不存在")
            continue
        if label.stdout.strip() != "day104-integration":
            print(f"{name}: 没有本脚本的标签，拒绝删除")
            return 6
        docker("rm", "-f", name)
        print(f"{name}: 已删除（tmpfs 数据随容器消失，未涉及任何 Docker volume）")
    ENV_FILE.unlink(missing_ok=True)
    return 0


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else "status"
    if command == "up":
        return up()
    if command == "status":
        return status()
    if command == "down":
        return down()
    print("用法: up | status | down")
    return 64


if __name__ == "__main__":
    sys.exit(main(sys.argv))
