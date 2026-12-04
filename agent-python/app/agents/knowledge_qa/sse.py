"""Bridge a synchronous Knowledge QA run to an SSE response.

The graph runs on a worker thread. Cancelling the ASGI task requests a
cooperative LangGraph drain and then waits for that thread. The thread itself
is not cancelled. Client disconnect is observed from the ASGI receive channel
and is logged separately from ASGI task cancellation.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Iterator
from contextvars import copy_context

from langgraph.runtime import RunControl
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from app.agents.knowledge_qa.events import encode_sse
from app.agents.knowledge_qa.workers import finish_worker, start_worker, wait_for_task
from app.core.request_context import current_request_id
from app.core.runtime_budget import MAX_GRAPH_WALL_SECONDS

SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}
HEARTBEAT_SECONDS = 15.0
MAX_STREAM_SECONDS = MAX_GRAPH_WALL_SECONDS  # a run's wall deadline can never exceed the stream cap
_HEARTBEAT = b": heartbeat\n\n"
logger = logging.getLogger(__name__)


def build_sse_response(chunks: AsyncIterator[bytes] | Iterator[bytes]) -> StreamingResponse:
    return StreamingResponse(chunks, media_type="text/event-stream", headers=dict(SSE_HEADERS))


class KnowledgeQaSseResponse(StreamingResponse):
    def __init__(self, content: AsyncIterator[bytes], control: RunControl) -> None:
        super().__init__(content, media_type="text/event-stream", headers=dict(SSE_HEADERS))
        self._qa_control = control

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await super().__call__(scope, receive, send)
            return
        watcher = asyncio.create_task(self._watch_disconnect(receive))
        try:
            await self.stream_response(send)
        finally:
            watcher.cancel()
            try:
                await watcher
            except asyncio.CancelledError:
                pass

    async def _watch_disconnect(self, receive: Receive) -> None:
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                self._qa_control.request_drain("client_disconnect")
                logger.info("knowledge qa http disconnect")
                return


def open_knowledge_qa_sse(service: object, **kwargs: object) -> StreamingResponse:
    """Return an SSE response for a trusted in-process caller.

    kwargs are the same keyword arguments accepted by KnowledgeQAService.stream_events,
    except the service itself. Do not mount this on a public route.
    """
    supplied = kwargs.pop("control", None)
    control = supplied if isinstance(supplied, RunControl) else RunControl()
    return KnowledgeQaSseResponse(iter_sse_bytes(service, control=control, **kwargs), control)


async def iter_sse_bytes(
    service: object,
    *,
    heartbeat_seconds: float = HEARTBEAT_SECONDS,
    max_seconds: float = MAX_STREAM_SECONDS,
    control: RunControl | None = None,
    **kwargs: object,
) -> AsyncIterator[bytes]:
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[tuple[str, object]] = asyncio.Queue()
    if control is None:
        control = RunControl()
    started = time.monotonic()
    request_id = current_request_id() or ""
    context = copy_context()

    def produce() -> None:
        worker_id = start_worker(control)

        def run() -> None:
            try:
                events = service.stream_events(control=control, **kwargs)  # type: ignore[attr-defined]
                for name, data in events:
                    loop.call_soon_threadsafe(queue.put_nowait, ("event", (name, data)))
            except Exception as exc:
                loop.call_soon_threadsafe(queue.put_nowait, ("error", exc.__class__.__name__))
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, ("done", None))

        try:
            context.run(run)
        finally:
            finish_worker(worker_id, "finished")

    worker = asyncio.create_task(asyncio.to_thread(produce))
    cancelled = False
    try:
        while True:
            remaining = max_seconds - (time.monotonic() - started)
            if remaining <= 0:
                control.request_drain("timeout")
                timeout = heartbeat_seconds
            else:
                timeout = min(heartbeat_seconds, remaining)
            try:
                kind, payload = await asyncio.wait_for(queue.get(), timeout=timeout)
            except TimeoutError:
                yield _HEARTBEAT
                continue
            if kind == "done":
                break
            if kind == "error":
                name = payload if isinstance(payload, str) and payload.isidentifier() else "WorkflowError"
                yield encode_sse(
                    "run_failed",
                    {
                        "error_code": "run_failed",
                        "safe_error_message": name,
                        "request_id": request_id,
                    },
                )
                continue
            name, data = payload  # type: ignore[misc]
            yield encode_sse(str(name), data)  # type: ignore[arg-type]
    except asyncio.CancelledError:
        cancelled = True
        logger.info("knowledge qa asgi task cancelled requestId=%s", request_id)
        raise
    finally:
        if cancelled or not worker.done():
            reason = "asgi_cancelled" if cancelled else "stream_closed"
            control.request_drain(reason)
            logger.info("knowledge qa drain requested reason=%s requestId=%s", reason, request_id)
        await wait_for_task(worker)
