"""Wall-clock budget for one model HTTP call, including retries.

httpx 0.28.1 stores Timeout on the request. httpcore 1.0.9 applies that same
read and write value to every socket operation (httpcore/_sync/http11.py
_receive_response_headers and _receive_response_body; _backends/sync.py
SyncStream.read calls settimeout before each recv). A peer that writes one
byte before each read timeout never trips it, so a configured timeout is not
a total request limit. Retries then multiply that time.

post_json closes the httpx client when the attempt budget elapses.
closesocket unblocks the calling thread. The watcher is joined before
post_json returns, so it is not leftover HTTP work and it is not another
model call.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import urlsplit

import httpx

from app.persistence.db_budget import clamp_model_seconds, current_request_budget

logger = logging.getLogger(__name__)

_MIN_SLICE = 0.001


class CallBudget:
    """One public model call. Attempts and backoff share this clock."""

    def __init__(self, seconds: float, what: str = "model") -> None:
        # Inside a Knowledge QA request the call also may not outlive the
        # request deadline. Retries share this clock, so none can start after it.
        self.seconds = clamp_model_seconds(float(seconds), what)
        self.started = time.monotonic()

    def remaining(self) -> float:
        return self.seconds - (time.monotonic() - self.started)

    def exhausted(self, client: httpx.Client) -> bool:
        return self.remaining() < _MIN_SLICE or bool(getattr(client, "is_closed", False))

    def pause(self, attempt: int, cap: float) -> float:
        planned = min(cap, 0.2 * (2**attempt))
        return min(planned, max(0.0, self.remaining()))


@contextmanager
def call_client(shared: httpx.Client | None, timeout_seconds: float) -> Iterator[httpx.Client]:
    """Yield the client for one public model call.

    The wall-clock watcher closes the client it is given. A process-wide client
    would abort every other request using it, and every later call, so an owned
    client is created per call and closed when the call ends. A caller-supplied
    client (tests) is used as passed.
    """
    if shared is not None:
        yield shared
        return
    client = httpx.Client(timeout=httpx.Timeout(timeout_seconds))
    try:
        yield client
    finally:
        client.close()


def post_json(
    client: httpx.Client,
    url: str,
    *,
    headers: dict[str, str],
    payload: dict[str, object],
    budget_seconds: float,
) -> httpx.Response:
    """POST one JSON body. Return only after the socket call and the watcher have finished."""
    return send_within(
        client,
        "POST",
        url,
        headers=headers,
        json_body=payload,
        budget_seconds=budget_seconds,
        kind="model",
    )


def get_within(
    client: httpx.Client,
    url: str,
    *,
    headers: dict[str, str],
    budget_seconds: float,
) -> httpx.Response:
    """GET one URL. The caller must pass a client that no other request is using."""
    return send_within(client, "GET", url, headers=headers, budget_seconds=budget_seconds, kind="ticket")


def send_within(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    budget_seconds: float,
    json_body: dict[str, object] | None = None,
    kind: str = "model",
) -> httpx.Response:
    """Send one request. Close only this client when the wall clock expires.

    The watcher joins before this function returns. A shared client must not be
    passed here: closing it would abort other in-flight requests.
    """
    if kind == "model":
        budget_seconds = clamp_model_seconds(budget_seconds, "model_http")
    if budget_seconds < _MIN_SLICE:
        raise httpx.TimeoutException("HTTP 总时限已到")
    caller = threading.get_ident()
    path = urlsplit(url).path or "/"
    done = threading.Event()
    closed = {"value": False}
    started = time.monotonic()
    if kind == "model":
        active = current_request_budget()
        logger.info(
            "模型 HTTP 调用开始 path=%s budget=%.3f thread=%s run_wall_left_ms=%s",
            path,
            budget_seconds,
            caller,
            "-" if active is None else active.wall_remaining_ms(),
        )

    def watch() -> None:
        if done.wait(budget_seconds):
            return
        close = getattr(client, "close", None)
        if close is None:
            return
        try:
            close()
        except Exception:
            return
        closed["value"] = True
        if kind == "ticket":
            logger.error(
                "票据兑换 HTTP 总时限到达 path=%s budget=%.3f caller_thread=%s watcher_thread=%s。已关闭本次请求的客户端。超时不能说明票据未被消费。不重试。这不是 ASGI 任务取消。",
                path,
                budget_seconds,
                caller,
                threading.get_ident(),
            )
            return
        logger.error(
            "模型 HTTP 总时限到达 path=%s budget=%.3f caller_thread=%s watcher_thread=%s。已关闭客户端套接字。这不是工作线程结束，也不是 ASGI 任务取消。",
            path,
            budget_seconds,
            caller,
            threading.get_ident(),
        )

    watcher = threading.Thread(target=watch, name=f"{kind}-http-budget")
    watcher.start()
    try:
        return client.request(
            method,
            url,
            headers=headers,
            json=json_body,
            timeout=httpx.Timeout(budget_seconds),
        )
    finally:
        done.set()
        watcher.join()
        if kind == "ticket":
            logger.info(
                "票据兑换 HTTP 调用结束 path=%s elapsed=%.3f thread=%s closed=%s",
                path,
                time.monotonic() - started,
                caller,
                closed["value"],
            )
        else:
            active = current_request_budget()
            logger.info(
                "模型 HTTP 调用结束 path=%s elapsed=%.3f thread=%s closed=%s run_wall_left_ms=%s",
                path,
                time.monotonic() - started,
                caller,
                closed["value"],
                "-" if active is None else active.wall_remaining_ms(),
            )
