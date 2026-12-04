"""One long-lived fenced checkpoint saver for Knowledge QA threads.

The pool is opened with the process and closed with it. Requests borrow a
connection from that pool. This module does not call PostgresSaver.setup();
migration 004 owns the tables.
"""

from __future__ import annotations

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.persistence.connection_identity import configure_application_name
from app.persistence.fenced_saver import FencedPostgresSaver
from app.persistence.postgres import _public_error, logger, reject_superuser
from app.persistence.sql_budget import SessionBudget, read_session_budget, verify_pooled_session


class CheckpointResources:
    """Checkpoint pool. Its application_name is an operations label only."""

    def __init__(
        self,
        conninfo: str,
        secret: str = "",
        application_name: str | None = None,
        budget: SessionBudget | None = None,
    ) -> None:
        self.conninfo = conninfo
        self.secret = secret
        self.application_name = application_name
        self.budget = budget or SessionBudget(10_000, 3_000, 10_000)
        self.pool: ConnectionPool | None = None
        self.saver: FencedPostgresSaver | None = None

    def open(self) -> None:
        budget = self.budget
        kwargs: dict[str, object] = {
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
            "options": budget.options(),
        }
        if self.application_name:
            kwargs["application_name"] = self.application_name

        def configure(connection: object) -> None:
            if self.application_name:
                configure_application_name(connection, self.application_name)  # type: ignore[arg-type]
            verify_pooled_session(connection, budget)  # type: ignore[arg-type]

        pool = ConnectionPool(
            self.conninfo,
            min_size=1,
            max_size=4,
            timeout=10,
            open=False,
            kwargs=kwargs,
            configure=configure,
            check=configure,
        )
        try:
            pool.open(wait=True, timeout=5)
            with pool.connection() as connection:
                reject_superuser(connection)
                observed = read_session_budget(connection)
            logger.info(
                "数据库会话时限 pool=checkpoint statement_timeout_ms=%s lock_timeout_ms=%s idle_in_transaction_timeout_ms=%s",
                observed[0],
                observed[1],
                observed[2],
            )
        except Exception as exc:
            pool.close()
            raise _public_error("工作流状态存储连接失败", exc, self.secret) from exc
        self.pool = pool
        self.saver = FencedPostgresSaver(pool)

    def close(self) -> None:
        pool = self.pool
        self.pool = None
        self.saver = None
        if pool is not None:
            pool.close()
