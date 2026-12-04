"""Session time limits for Knowledge QA database connections.

The three values are PostgreSQL session settings on the business pool and the
checkpoint pool. They are not the time spent waiting to borrow a connection.
Startup options apply before any transaction, so a later rollback does not
clear them. Unset test delays do nothing.
"""

from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass

from psycopg import Connection, OperationalError
from psycopg.pq import TransactionStatus

logger = logging.getLogger(__name__)

_once_lock = threading.Lock()
_used_delays: set[str] = set()


@dataclass(frozen=True)
class SessionBudget:
    statement_timeout_ms: int
    lock_timeout_ms: int
    idle_in_transaction_timeout_ms: int

    def options(self) -> str:
        return (
            "-c search_path=agent "
            f"-c statement_timeout={self.statement_timeout_ms} "
            f"-c lock_timeout={self.lock_timeout_ms} "
            f"-c idle_in_transaction_session_timeout={self.idle_in_transaction_timeout_ms}"
        )


def budget_from_settings(settings: object) -> SessionBudget:
    return SessionBudget(
        int(getattr(settings, "postgres_statement_timeout_ms")),
        int(getattr(settings, "postgres_lock_timeout_ms")),
        int(getattr(settings, "postgres_idle_in_transaction_timeout_ms")),
    )


def timeout_ms(value: str) -> int:
    text = value.strip().lower()
    if text.endswith("ms"):
        return int(float(text[:-2]))
    if text.endswith("min"):
        return int(float(text[:-3]) * 60_000)
    if text.endswith("s"):
        return int(float(text[:-1]) * 1000)
    return int(float(text))


def read_session_budget(connection: Connection) -> tuple[int, int, int]:
    """Read the three limits. The connection must already be idle or autocommit."""
    row = connection.execute(
        """
        select current_setting('statement_timeout') as statement_timeout,
               current_setting('lock_timeout') as lock_timeout,
               current_setting('idle_in_transaction_session_timeout') as idle_timeout
        """
    ).fetchone()
    if row is None:
        raise OperationalError("数据库会话时限没有返回")
    try:
        values = (row[0], row[1], row[2])
    except (KeyError, IndexError, TypeError):
        values = tuple(row.values())  # type: ignore[attr-defined]
    return timeout_ms(str(values[0])), timeout_ms(str(values[1])), timeout_ms(str(values[2]))


def verify_pooled_session(connection: Connection, budget: SessionBudget) -> None:
    """Reject a closed or still-aborted connection before it is handed out.

    A statement timeout leaves the transaction aborted until rollback. A
    terminated session cannot be rolled back and must not be reused. This
    check runs before the caller starts work. It leaves the connection idle.
    """
    status = connection.pgconn.transaction_status
    if connection.closed or status == TransactionStatus.UNKNOWN:
        raise OperationalError("数据库连接已关闭")
    if status != TransactionStatus.IDLE:
        connection.rollback()
    if connection.pgconn.transaction_status != TransactionStatus.IDLE:
        raise OperationalError("数据库连接事务未能恢复为空闲")
    restore_autocommit = connection.autocommit
    if not restore_autocommit:
        connection.autocommit = True
    try:
        observed = read_session_budget(connection)
    finally:
        if connection.autocommit != restore_autocommit:
            connection.autocommit = restore_autocommit
    expected = (
        budget.statement_timeout_ms,
        budget.lock_timeout_ms,
        budget.idle_in_transaction_timeout_ms,
    )
    if observed != expected or 0 in observed:
        raise OperationalError("数据库会话时限未生效")


def controlled_statement_sleep(executor: object, env_name: str) -> None:
    """Run pg_sleep on the caller's connection when a test delay is configured."""
    raw = os.environ.get(env_name, "").strip()
    if raw in {"", "0", "0.0"}:
        return
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        return
    if seconds < 0.2 or seconds > 30:
        return
    if os.environ.get(env_name + "_ONCE", "") == "1":
        with _once_lock:
            if env_name in _used_delays:
                return
            _used_delays.add(env_name)
    logger.info("day101 sql sleep kind=%s seconds=%.3f", env_name, seconds)
    executor.execute("select pg_sleep(%s)", (seconds,))  # type: ignore[attr-defined]
