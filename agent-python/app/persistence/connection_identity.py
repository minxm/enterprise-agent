"""Observability label for a PostgreSQL connection.

application_name is chosen by the client and shown in pg_stat_activity. It is
not a credential, not an RLS predicate, and not evidence that a Grant may be
consumed. A missing row does not prove that every old process has exited:
another host, a connection opened before this label existed, or a client that
sets the same string can all be absent from a single query.
"""

from __future__ import annotations

import re
from uuid import uuid4

from psycopg import Connection

SERVICE_NAME = "ea.py"
POOL_AGENT = "agent"
POOL_CHECKPOINT = "checkpoint"
POOL_MEMORY = "memory"
_POOLS = frozenset({POOL_AGENT, POOL_CHECKPOINT, POOL_MEMORY})
_BUILD = re.compile(r"[A-Za-z0-9._-]{1,7}")
_INSTANCE = re.compile(r"[0-9a-f]{12}")
_APPLICATION_NAME_LIMIT = 63

_process_identity: ConnectionIdentity | None = None


class ConnectionIdentity:
    """One process label. All pools share its instance id and mode."""

    def __init__(self, authorization_mode: str, build_version: object, instance_id: str | None = None) -> None:
        mode = str(authorization_mode).strip().lower()
        if mode not in {"legacy", "grant"}:
            raise ValueError("必须明确配置 memory 授权模式")
        self.authorization_mode = mode
        self.build_version = normalize_build_version(build_version)
        chosen = new_instance_id() if instance_id is None else instance_id
        if not isinstance(chosen, str) or _INSTANCE.fullmatch(chosen) is None:
            raise ValueError("实例标识不合法")
        self.instance_id = chosen

    def application_name(self, pool_name: str) -> str:
        if pool_name not in _POOLS:
            raise ValueError("连接池名称不合法")
        name = (
            f"{SERVICE_NAME};id={self.instance_id};auth={self.authorization_mode};"
            f"build={self.build_version};pool={pool_name}"
        )
        if len(name.encode("ascii")) > _APPLICATION_NAME_LIMIT:
            raise ValueError("连接身份标识超过 PostgreSQL application_name 限制")
        return name


def normalize_build_version(value: object) -> str:
    """Return a short token, or unknown when no trustworthy build id exists.

    A longer or punctuated value is not truncated. Truncation could look like
    a different build.
    """
    if not isinstance(value, str):
        return "unknown"
    token = value.strip()
    if _BUILD.fullmatch(token) is None:
        return "unknown"
    return token


def new_instance_id() -> str:
    return uuid4().hex[:12]


def process_connection_identity(settings: object) -> ConnectionIdentity:
    """Return the identity created for this process.

    The mode comes from the Settings object after its startup validator has
    accepted it. A second call with a different mode or build fails instead of
    quietly relabeling the process.
    """
    global _process_identity
    mode = getattr(settings, "memory_authorization_mode", None)
    build = getattr(settings, "build_version", "")
    if _process_identity is None:
        _process_identity = ConnectionIdentity(str(mode), build)
        return _process_identity
    candidate = ConnectionIdentity(str(mode), build, _process_identity.instance_id)
    if (
        candidate.authorization_mode != _process_identity.authorization_mode
        or candidate.build_version != _process_identity.build_version
    ):
        raise RuntimeError("进程连接身份与当前配置不一致")
    return _process_identity


def read_application_name(connection: Connection) -> str:
    row = connection.execute("select current_setting('application_name') as application_name").fetchone()
    if row is None:
        return ""
    if isinstance(row, dict):
        value = row.get("application_name")
    else:
        value = row[0]
    return "" if value is None else str(value)


def configure_application_name(connection: Connection, expected: str) -> None:
    """Check the startup label, then leave the connection idle for the pool.

    The check is a single read during connection establishment. It does not
    issue SET application_name, and it does not run again for each statement.
    """
    require_application_name(connection, expected)
    if not connection.autocommit:
        connection.rollback()


def require_application_name(connection: Connection, expected: str) -> None:
    """Fail pool startup when the server did not keep the startup name."""
    actual = read_application_name(connection)
    if actual != expected:
        raise RuntimeError("连接身份标识未能写入，不能把该连接池用于排空判断")
