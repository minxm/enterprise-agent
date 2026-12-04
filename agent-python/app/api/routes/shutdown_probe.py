"""Drain probe mounted only when DAY94_DRAIN_PROBE=1.

The route is absent from a normal process. It checks out the business pool and
the checkpoint pool, then waits. It refuses the production database name and
does not write memory, audit, or checkpoint rows.
"""

from __future__ import annotations

import asyncio
import logging
import time

from fastapi import APIRouter, Depends, HTTPException
from starlette.responses import StreamingResponse

from app.core.internal_auth import require_gateway
from app.persistence import infra

logger = logging.getLogger(__name__)
router = APIRouter(dependencies=[Depends(require_gateway)])


def _hold_pools(seconds: float) -> str:
    postgres = infra.postgres
    checkpoints = infra.checkpoints
    if postgres is None or postgres.pool is None or checkpoints is None or checkpoints.pool is None:
        raise RuntimeError("连接池尚未打开")
    with postgres.pool.connection() as business:
        database = business.execute("select current_database()").fetchone()[0]
        if database == "enterprise":
            raise RuntimeError("拒绝在生产库上执行排空探针")
        with checkpoints.pool.connection() as checkpoint:
            checkpoint.execute("select 1").fetchone()
            logger.info("day94 hold started seconds=%s", seconds)
            time.sleep(seconds)
            logger.info("day94 hold finished")
    return str(database)


def _seconds(value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.2 <= float(value) <= 20:
        raise HTTPException(status_code=422, detail="等待时间不合法")
    return float(value)


@router.post("/day94/hold")
async def hold(seconds: float = 4):
    database = await asyncio.to_thread(_hold_pools, _seconds(seconds))
    return {"status": "finished", "database": database}


@router.get("/day94/stream")
async def stream(seconds: float = 4):
    delay = _seconds(seconds)

    async def chunks():
        logger.info("day94 sse started")
        try:
            yield b"event: start\ndata: {}\n\n"
            database = await asyncio.to_thread(_hold_pools, delay)
            if database == "enterprise":
                raise RuntimeError("拒绝在生产库上执行排空探针")
            yield b"event: done\ndata: {}\n\n"
        finally:
            logger.info("day94 sse finished")

    return StreamingResponse(chunks(), media_type="text/event-stream")
