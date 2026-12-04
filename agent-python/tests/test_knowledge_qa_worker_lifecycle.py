"""Cancellation waits for the Knowledge QA worker thread.

The worker is a normal thread. Cancelling the ASGI task must not be reported
as the thread having stopped, and pool close must see the thread finish first.
"""

from __future__ import annotations

import asyncio
import threading
import time
from uuid import UUID

from app.agents.knowledge_qa.service import KnowledgeQAService
from app.agents.knowledge_qa.sse import iter_sse_bytes
from app.agents.knowledge_qa.workers import active_worker_count, finish_worker, start_worker, wait_for_workers
from app.knowledge.rag import RAGAnswer
from app.persistence import InfraResources


class _BlockingRAG:
    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self._default_top_k = 5
        self._default_strategy = "vector"

    def ask(self, tenant_id: object, question: object, *, top_k: object = 5, strategy: object = None) -> RAGAnswer:
        del tenant_id, question, top_k, strategy
        self.started.set()
        assert self.release.wait(5)
        return RAGAnswer(
            answer="等待之后的回答",
            sources=(),
            model="scripted",
            retrieval_count=0,
            retrieval_strategy="vector",
            effective_strategy="vector",
            degraded=False,
            degradation_reason=None,
        )


def test_cancelled_asgi_task_waits_until_the_worker_thread_finishes() -> None:
    rag = _BlockingRAG()
    service = KnowledgeQAService(rag)
    observed = {"running_after_cancel": False, "cancelled": False}

    async def drive() -> None:
        agen = iter_sse_bytes(
            service,
            tenant_id=UUID("00000000-0000-4000-8000-00000000e095"),
            question="付款由谁审批？",
            heartbeat_seconds=0.05,
            max_seconds=5,
        )
        async for _chunk in agen:
            pass

    async def main() -> None:
        task = asyncio.create_task(drive())
        assert await asyncio.to_thread(rag.started.wait, 5)
        task.cancel()
        await asyncio.sleep(0.15)
        observed["running_after_cancel"] = not task.done() and active_worker_count() == 1
        rag.release.set()
        try:
            await task
        except asyncio.CancelledError:
            observed["cancelled"] = True

    try:
        asyncio.run(main())
    finally:
        service.close()

    assert observed["running_after_cancel"] is True
    assert observed.get("cancelled") is True
    assert active_worker_count() == 0
    assert rag.started.is_set()


def test_wait_timeout_keeps_the_pool_open_until_the_thread_returns(monkeypatch) -> None:
    monkeypatch.setenv("KNOWLEDGE_QA_WORKER_JOIN_SECONDS", "0.3")
    release = threading.Event()

    def work() -> None:
        ident = start_worker(None)
        try:
            assert release.wait(2)
        finally:
            finish_worker(ident, "finished")

    thread = threading.Thread(target=work)
    thread.start()
    deadline = time.monotonic() + 2
    while active_worker_count() == 0 and time.monotonic() < deadline:
        time.sleep(0.01)

    async def run() -> int:
        remaining = await wait_for_workers()
        resources = InfraResources()
        await resources.close()
        await resources.close()
        return remaining

    try:
        remaining = asyncio.run(run())
        assert remaining == 1
        assert active_worker_count() == 1
    finally:
        release.set()
        thread.join(2)
    assert active_worker_count() == 0
    asyncio.run(InfraResources().close())


def test_pool_close_is_refused_while_a_worker_is_tracked() -> None:
    ident = start_worker(None)

    async def run() -> None:
        resources = InfraResources()
        await resources.close()
        assert active_worker_count() == 1
        finish_worker(ident, "finished")
        await resources.close()

    asyncio.run(run())
    assert active_worker_count() == 0
