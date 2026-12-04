"""Test-only stand-in for the Knowledge QA model node.

DAY95_QA_HOLD_SECONDS replaces the model call with a timed wait that holds a
business connection and a checkpoint connection. The graph, checkpointer, and
pools stay real. The model is not called. Unset or 0 keeps the production node.
DAY96_HOLD_MODE=sleep waits in Python instead of pg_sleep. The default mode
runs pg_sleep on the borrowed business connection.
"""

from __future__ import annotations

import logging
import os
import threading
import time

logger = logging.getLogger(__name__)


def _cell(row: object) -> object:
    if isinstance(row, dict):
        return next(iter(row.values()))
    return row[0]  # type: ignore[index]


def pre_consume_hold(control: object | None = None) -> bool:
    """Wait before memory grant consumption. Unset or 0 continues immediately.

    The Knowledge QA model hold runs inside the graph node, after consume_grant
    has already committed. Shutdown coverage before that commit needs its own
    bounded wait. It does not open a database connection. A drain requested
    during the wait returns False so the caller does not consume the grant.
    """
    raw = os.environ.get("DAY100_PRE_CONSUME_HOLD_SECONDS", "")
    if raw.strip() in {"", "0", "0.0"}:
        return True
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return True
    if value < 0.2 or value > 20:
        return True
    logger.info("day100 pre-consume hold thread=%s seconds=%.3f", threading.get_ident(), value)
    deadline = time.monotonic() + value
    while time.monotonic() < deadline:
        if control is not None and getattr(control, "drain_requested", False):
            logger.info("day100 pre-consume hold drain thread=%s", threading.get_ident())
            return False
        time.sleep(0.05)
    logger.info("day100 pre-consume hold finished thread=%s", threading.get_ident())
    return True


def hold_seconds() -> float:
    raw = os.environ.get("DAY95_QA_HOLD_SECONDS", "")
    if raw.strip() in {"", "0", "0.0"}:
        return 0.0
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return 0.0
    if value < 0.2 or value > 20:
        return 0.0
    return value


def hold_model_node(state: dict[str, object]) -> dict[str, object]:
    """Run inside the real knowledge_qa node. This does not write business rows."""
    del state
    seconds = hold_seconds()
    if seconds <= 0:
        raise RuntimeError("受控等待未启用")
    from app.persistence import infra

    postgres = infra.postgres
    checkpoints = infra.checkpoints
    if postgres is None or postgres.pool is None or checkpoints is None or checkpoints.pool is None:
        raise RuntimeError("连接池未就绪")
    logger.info("day95 model node replaced thread=%s seconds=%s", threading.get_ident(), seconds)
    try:
        return _hold_and_answer(postgres, checkpoints, seconds)
    finally:
        logger.info("day95 qa node leaving thread=%s", threading.get_ident())


def _hold_and_answer(postgres: object, checkpoints: object, seconds: float) -> dict[str, object]:
    with postgres.pool.connection() as business:  # type: ignore[attr-defined]
        row = business.execute("select current_database()").fetchone()
        database = row[0] if not isinstance(row, dict) else next(iter(row.values()))
        if database == "enterprise":
            raise RuntimeError("拒绝连接生产库")
        with checkpoints.pool.connection() as checkpoint:  # type: ignore[attr-defined]
            checkpoint.execute("select 1")
            business_backend = _cell(business.execute("select pg_backend_pid()").fetchone())
            checkpoint_backend = _cell(checkpoint.execute("select pg_backend_pid()").fetchone())
            logger.info(
                "day95 qa node holding database=%s seconds=%s thread=%s business_backend=%s checkpoint_backend=%s",
                database,
                seconds,
                threading.get_ident(),
                business_backend,
                checkpoint_backend,
            )
            if os.environ.get("DAY96_HOLD_MODE") == "sleep":
                business.rollback()
                logger.info(
                    "day95 qa node transaction closed before wait status=%s thread=%s",
                    int(business.pgconn.transaction_status),
                    threading.get_ident(),
                )
                time.sleep(seconds)
            else:
                business.execute("select pg_sleep(%s)", (seconds,))
    logger.info("day95 qa node finished thread=%s", threading.get_ident())
    return {
        "answer": "受控测试节点已完成，未调用模型",
        "sources": [],
        "retrieval_count": 0,
        "rag_result": None,
        "effective_strategy": "vector",
        "degraded": False,
        "degradation_reason": None,
        "status": "answered",
        "error_code": None,
        "error_message": None,
    }
