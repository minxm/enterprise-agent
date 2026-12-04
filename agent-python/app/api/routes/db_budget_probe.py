"""Request-budget probe mounted only when DAY102_DB_PROBE=1.

It runs controlled statements on the business pool through the same deadline
used by Knowledge QA. It does not write memory, audit, or checkpoints.
"""

from __future__ import annotations

import threading

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.internal_auth import require_gateway
from app.persistence import infra
from app.persistence.db_budget import (
    DbBudgetExhausted,
    current_request_budget,
    open_request_budget,
)
from app.persistence.postgres import tenant_transaction

router = APIRouter(dependencies=[Depends(require_gateway)])


class StatementBatch(BaseModel):
    tenant_id: str = Field(min_length=36, max_length=36)
    sleeps: list[float] = Field(min_length=1, max_length=8)
    retry_last: bool = False


def _cell(row: object) -> object:
    if isinstance(row, dict):
        return next(iter(row.values()))
    return row[0]  # type: ignore[index]


def _one(connection: object, seconds: float) -> dict[str, object]:
    database = _cell(connection.execute("select current_database()").fetchone())  # type: ignore[attr-defined]
    if database == "enterprise":
        raise HTTPException(status_code=403, detail="拒绝在生产库上执行预算探测")
    pid = int(_cell(connection.execute("select pg_backend_pid()").fetchone()))  # type: ignore[attr-defined]
    connection.execute("select pg_sleep(%s)", (seconds,))  # type: ignore[attr-defined]
    budget = current_request_budget()
    return {
        "pid": pid,
        "sqlstate": None,
        "refused": False,
        "remaining_ms": None if budget is None else budget.remaining_ms(),
    }


@router.post("/day102/statements")
def statements(body: StatementBatch) -> dict[str, object]:
    for seconds in body.sleeps:
        if isinstance(seconds, bool) or not 0.05 <= float(seconds) <= 5:
            raise HTTPException(status_code=422, detail="等待时间不合法")
    postgres = infra.postgres
    if postgres is None or postgres.pool is None:
        raise HTTPException(status_code=503, detail="连接池尚未打开")
    pool = postgres.pool
    results: list[dict[str, object]] = []
    with open_request_budget(
        "day102-probe",
        budget_ms=settings.postgres_request_budget_ms,
        statement_cap_ms=settings.postgres_statement_timeout_ms,
    ) as budget:
        planned = list(body.sleeps)
        if body.retry_last:
            planned.append(body.sleeps[-1])
        for index, seconds in enumerate(planned):
            try:
                with tenant_transaction(pool, body.tenant_id, phase=f"probe-{index}") as connection:
                    results.append(_one(connection, float(seconds)))
            except DbBudgetExhausted:
                results.append(
                    {
                        "sqlstate": None,
                        "refused": True,
                        "error": "DbBudgetExhausted",
                        "remaining_ms": budget.remaining_ms(),
                    }
                )
                break
            except psycopg.Error as exc:
                results.append(
                    {
                        "sqlstate": exc.sqlstate,
                        "refused": False,
                        "error": exc.__class__.__name__,
                        "remaining_ms": budget.remaining_ms(),
                    }
                )
        snapshot = {
            "request_id": budget.request_id,
            "token": budget.token,
            "thread": threading.get_ident(),
            "created_wall": budget.created_wall,
            "deadline_wall": budget.deadline_wall,
            "budget_ms": budget.budget_ms,
            "statement_cap_ms": budget.statement_cap_ms,
            "remaining_ms": budget.remaining_ms(),
        }
    return {"budget": snapshot, "results": results}
