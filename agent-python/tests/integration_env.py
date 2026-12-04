"""Explicit connection settings for the real PostgreSQL and Redis tests.

The integration tests used to read the repository-root ``.env`` and then run
migrations, DELETEs, ALTER TABLE and REVOKE statements against whatever
database it named. That file holds the real configuration, so a plain
``pytest`` run could reach it. This module replaces that behaviour:

* The only source is the file named by ``INTEGRATION_ENV_FILE``. The
  repository-root ``.env`` is never read.
* Nothing is guessed. When the variable is missing the real-service tests
  skip, or fail when ``INTEGRATION_REQUIRED=1`` so a missing environment can
  not be mistaken for a pass.
* The target must declare itself isolated. A database or Redis endpoint that
  looks like production or like the long-lived Shadow stack is refused with a
  failure, never a skip.

``tests/run_day104_integration_env.py`` creates a matching throwaway
PostgreSQL and Redis pair and writes the file.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

ISOLATION_MARKER = "day104"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
# 本机生产容器和长期保留的 Shadow 容器端口。测试环境不得指向这些端口。
FORBIDDEN_POSTGRES_PORTS = {5432, 55540}
FORBIDDEN_REDIS_PORTS = {6379, 56390}
FORBIDDEN_DATABASES = {"enterprise", "postgres", "day83_auth_shadow"}
_REPO_ENV = (Path(__file__).resolve().parents[2] / ".env").resolve()


def load_integration_env() -> dict[str, str]:
    """Return the explicit test environment, or ``{}`` when none is configured."""
    raw = os.environ.get("INTEGRATION_ENV_FILE", "").strip()
    if not raw:
        if os.environ.get("INTEGRATION_REQUIRED") == "1":
            pytest.fail("INTEGRATION_REQUIRED=1，但没有设置 INTEGRATION_ENV_FILE，真实 PostgreSQL/Redis 测试无法执行")
        return {}
    path = Path(raw).expanduser().resolve()
    if path == _REPO_ENV or path.name == ".env":
        pytest.fail("INTEGRATION_ENV_FILE 不能指向仓库根目录的 .env")
    if not path.is_file():
        pytest.fail(f"INTEGRATION_ENV_FILE 指向的文件不存在: {path.name}")
    values = _parse(path)
    _assert_isolated(values)
    return values


def _parse(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _assert_isolated(values: dict[str, str]) -> None:
    problems: list[str] = []
    if values.get("INTEGRATION_ISOLATED") != ISOLATION_MARKER:
        problems.append("缺少 INTEGRATION_ISOLATED=day104 标记")
    host = values.get("POSTGRES_HOST", "127.0.0.1")
    if host not in LOOPBACK:
        problems.append("POSTGRES_HOST 必须是本机回环地址")
    if values.get("REDIS_HOST", "127.0.0.1") not in LOOPBACK:
        problems.append("REDIS_HOST 必须是本机回环地址")
    database = values.get("POSTGRES_DB", "")
    if not database.startswith("it_") or database in FORBIDDEN_DATABASES:
        problems.append("POSTGRES_DB 必须以 it_ 开头，且不能是生产库或 Shadow 库")
    if _port(values, "POSTGRES_PORT", 5432) in FORBIDDEN_POSTGRES_PORTS:
        problems.append("POSTGRES_PORT 指向生产或 Shadow PostgreSQL 端口")
    if values.get("REDIS_PASSWORD") and _port(values, "REDIS_PORT", 6379) in FORBIDDEN_REDIS_PORTS:
        problems.append("REDIS_PORT 指向生产或 Shadow Redis 端口")
    if problems:
        pytest.fail("集成测试环境未通过隔离检查: " + "；".join(problems))


def _port(values: dict[str, str], key: str, default: int) -> int:
    try:
        return int(values.get(key, default))
    except ValueError:
        pytest.fail(f"{key} 不是整数")
        raise
