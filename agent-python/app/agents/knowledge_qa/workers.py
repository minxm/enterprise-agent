"""Track Knowledge QA threads started with asyncio.to_thread.

A cancelled ASGI task does not stop the worker thread. Callers wait for the
thread and only then close pools. The wait has a timeout. A thread that is
still running is reported as running; it is not described as cancelled.
"""

from __future__ import annotations

import asyncio
import asyncio.constants
import logging
import os
import threading
import time

from app.core.config import settings
from app.core.runtime_budget import compute_runtime_budget

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_active: dict[int, object] = {}
_thread_idents: dict[int, int] = {}
_next_id = 0


def worker_join_timeout() -> float:
    """How long shutdown waits for tracked workers.

    Unset: the value computed from the enabled model timeouts, the SQL budget,
    the wait allowance and the cleanup time (core.runtime_budget). An explicit
    KNOWLEDGE_QA_WORKER_JOIN_SECONDS was already checked against that
    requirement when Settings was built, and an unusable one stopped startup.
    It is not clipped or replaced here. The wait does not include pool close,
    Uvicorn graceful shutdown or the platform stop grace.
    """
    raw = os.environ.get("KNOWLEDGE_QA_WORKER_JOIN_SECONDS")
    if raw is not None and raw.strip():
        return float(raw)
    return compute_runtime_budget(settings, settings.knowledge_qa_worker_join_seconds).effective_wait_seconds


def start_worker(control: object | None) -> int:
    global _next_id
    thread_id = threading.get_ident()
    with _lock:
        _next_id += 1
        ident = _next_id
        _active[ident] = control
        _thread_idents[ident] = thread_id
    logger.info("knowledge qa worker started id=%s thread=%s", ident, thread_id)
    return ident


def finish_worker(ident: int, outcome: str) -> None:
    with _lock:
        _active.pop(ident, None)
        _thread_idents.pop(ident, None)
    logger.info("knowledge qa worker finished id=%s outcome=%s", ident, outcome)


def cancel_active_queries(pool: object, application_name: str) -> list[int]:
    """Cancel this process's active statements. This does not stop the thread."""
    if pool is None or not application_name:
        return []
    cancelled: list[int] = []
    with pool.connection() as connection:  # type: ignore[attr-defined]
        database = _cell(connection.execute("select current_database()").fetchone())
        if database == "enterprise":
            logger.error("拒绝在生产库取消语句")
            return []
        rows = connection.execute(
            "select pid from pg_stat_activity "
            "where application_name = %s and pid <> pg_backend_pid() and state = 'active'",
            (application_name,),
        ).fetchall()
        for row in rows:
            pid = int(_cell(row))
            connection.execute("select pg_cancel_backend(%s)", (pid,))
            cancelled.append(pid)
    if cancelled:
        logger.error("已请求取消本进程活动语句 backends=%s。这不是工作线程已结束。", cancelled)
    else:
        logger.error("没有可取消的本进程活动语句")
    return cancelled


def _cell(row: object) -> object:
    if row is None:
        raise RuntimeError("数据库语句没有返回结果")
    if isinstance(row, dict):
        return next(iter(row.values()))
    return row[0]  # type: ignore[index]


def describe_active_threads() -> str:
    """Describe tracked threads without claiming they have stopped."""
    with _lock:
        idents = list(_thread_idents.values())
    alive = {thread.ident: thread for thread in threading.enumerate()}
    parts: list[str] = []
    for ident in idents:
        thread = alive.get(ident)
        if thread is None:
            parts.append(f"thread={ident} alive=false")
            continue
        parts.append(f"thread={ident} alive=true daemon={thread.daemon}")
    return ",".join(parts) if parts else "none"


def active_worker_count() -> int:
    with _lock:
        return len(_active)


def request_drain(reason: str) -> int:
    with _lock:
        controls = list(_active.values())
    drained = 0
    for control in controls:
        ask = getattr(control, "request_drain", None)
        if ask is None:
            continue
        ask(reason)
        drained += 1
    if drained:
        logger.info("knowledge qa drain requested reason=%s workers=%s", reason, drained)
    return drained


async def wait_for_workers() -> int:
    """Wait until tracked threads finish. Return how many are still running."""
    timeout = worker_join_timeout()
    drained = request_drain("shutdown")
    logger.info(
        "开始等待知识问答工作线程 timeout=%s drain=%s active=%s",
        timeout,
        drained,
        active_worker_count(),
    )
    deadline = time.monotonic() + timeout
    while active_worker_count():
        if time.monotonic() >= deadline:
            remaining = active_worker_count()
            join_timeout = getattr(asyncio.constants, "THREAD_JOIN_TIMEOUT", None)
            logger.error(
                "知识问答工作线程等待超时 active=%s timeout=%s threads=%s。退出策略=保持连接池打开。等待超时不是资源已释放。asyncio默认执行器join超时=%s秒，超时后shutdown(wait=False)；非守护线程仍可能在进程退出前访问数据库。",
                remaining,
                timeout,
                describe_active_threads(),
                join_timeout,
            )
            return remaining
        await asyncio.sleep(0.05)
    logger.info("知识问答工作线程已结束")
    return 0


async def wait_for_task(worker: asyncio.Task[None]) -> None:
    """Wait for one worker task even if this ASGI task was already cancelled."""
    current = asyncio.current_task()
    if current is not None:
        while getattr(current, "cancelling", lambda: 0)():
            current.uncancel()
    try:
        await asyncio.wait_for(worker, worker_join_timeout())
    except TimeoutError:
        logger.error(
            "知识问答工作线程在请求等待超时后仍未结束 timeout=%s",
            worker_join_timeout(),
        )
    except asyncio.CancelledError:
        logger.error("等待知识问答工作线程时任务再次被取消")
        raise
