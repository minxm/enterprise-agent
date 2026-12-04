"""SQL budget probe mounted only when DAY101_SQL_PROBE=1.

The route is absent unless that variable is set. It reads session limits and
can hold one business transaction idle. It refuses the production database
and does not write memory, audit, or checkpoint rows.
"""

from __future__ import annotations

import time

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from psycopg.pq import TransactionStatus

from app.core.internal_auth import require_gateway
from app.persistence import infra
from app.persistence.sql_budget import read_session_budget

router = APIRouter(dependencies=[Depends(require_gateway)])


def _cell(row: object) -> object:
    if isinstance(row, dict):
        return next(iter(row.values()))
    return row[0]  # type: ignore[index]


def _pools():
    postgres = infra.postgres
    checkpoints = infra.checkpoints
    if postgres is None or postgres.pool is None or checkpoints is None or checkpoints.pool is None:
        raise HTTPException(status_code=503, detail="连接池尚未打开")
    return postgres.pool, checkpoints.pool


def _session(connection: object) -> dict[str, object]:
    database = _cell(connection.execute("select current_database()").fetchone())  # type: ignore[attr-defined]
    if database == "enterprise":
        raise HTTPException(status_code=403, detail="拒绝在生产库上读取会话时限")
    budget = read_session_budget(connection)  # type: ignore[arg-type]
    return {
        "database": database,
        "pid": int(_cell(connection.execute("select pg_backend_pid()").fetchone())),  # type: ignore[attr-defined]
        "transaction_status": TransactionStatus(connection.pgconn.transaction_status).name,  # type: ignore[attr-defined]
        "closed": bool(connection.closed),  # type: ignore[attr-defined]
        "statement_timeout_ms": budget[0],
        "lock_timeout_ms": budget[1],
        "idle_in_transaction_timeout_ms": budget[2],
    }


@router.get("/day101/session")
def session() -> dict[str, object]:
    business_pool, checkpoint_pool = _pools()
    with business_pool.connection() as business:
        business_session = _session(business)
    with checkpoint_pool.connection() as checkpoint:
        checkpoint_session = _session(checkpoint)
    return {"business": business_session, "checkpoint": checkpoint_session}


@router.post("/day101/idle")
def idle(seconds: float = 3) -> dict[str, object]:
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not 0.2 <= float(seconds) <= 20:
        raise HTTPException(status_code=422, detail="等待时间不合法")
    business_pool, _checkpoint_pool = _pools()
    outcome: dict[str, object] = {}
    try:
        with business_pool.connection() as business:
            started = _session(business)
            outcome["before"] = started
            time.sleep(float(seconds))
            business.execute("select 1")
            outcome["sqlstate"] = None
            outcome["closed_during_wait"] = bool(business.closed)
    except psycopg.Error as exc:
        outcome["sqlstate"] = exc.sqlstate
        outcome["error"] = exc.__class__.__name__
    with business_pool.connection() as fresh:
        outcome["after"] = _session(fresh)
    return outcome
