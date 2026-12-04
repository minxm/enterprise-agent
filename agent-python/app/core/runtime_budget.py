"""Time budget of one Knowledge QA request and the shutdown wait that must cover it.

A graph run is sequential inside one LangGraph node: one query embedding, an
optional rerank, one chat call. Each public model call has its own wall clock
(http_budget.CallBudget), and PostgreSQL work has its own SQL clock
(db_budget.RequestDbBudget). Neither clock bounds the whole run. This module
adds the missing one.

    graph_wall = embedding + rerank (only when enabled) + chat
                 + sql_budget + wait_allowance

wait_allowance covers time that is neither HTTP nor SQL: pool checkout, the
checkpoint saver lock, and Redis lease calls. The run deadline clamps pool
checkout and lock waits, and it is checked before every model call and every
statement. After it expires no new model request and no new statement starts.

    required_worker_wait = max(ticket_http, graph_wall + cleanup)

cleanup is the time left after the deadline for an in-flight call to return
and for the lease to be released (two Redis calls, each bounded by the client
socket timeouts with retries disabled, plus a renew that may still be in
flight). The ticket worker and the SSE worker of one request never overlap, so
the two are compared, not added. Different requests overlap, and every request
has its own deadline, so the wait is a per-request bound.

Pool and Redis close, Uvicorn graceful shutdown and the platform stop grace
come after workers reach zero and are not part of this wait.

The configuration is refused at startup when the graph wall exceeds the SSE
stream cap, or when an explicit worker wait is below the requirement. Nothing
is clipped or replaced with another value.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

MAX_GRAPH_WALL_SECONDS = 180.0
WAIT_ALLOWANCE_SECONDS = 10.0
CLEANUP_SECONDS = 15.0
MAX_WORKER_WAIT_SECONDS = 240.0
# Time after the worker wait that infra.close may need: two pools at about
# five seconds each, Redis, plus margin. Documented for deployment only.
INFRA_CLOSE_SECONDS = 15.0


@dataclass(frozen=True)
class RuntimeBudget:
    embedding_seconds: float
    rerank_seconds: float
    chat_seconds: float
    sql_seconds: float
    wait_allowance_seconds: float
    graph_wall_seconds: float
    ticket_seconds: float
    cleanup_seconds: float
    required_wait_seconds: float
    configured_wait_seconds: float | None

    @property
    def effective_wait_seconds(self) -> float:
        if self.configured_wait_seconds is not None:
            return self.configured_wait_seconds
        return math.ceil(self.required_wait_seconds)

    @property
    def graph_wall_ms(self) -> int:
        return int(round(self.graph_wall_seconds * 1000))

    @property
    def http_total_seconds(self) -> float:
        return self.embedding_seconds + self.rerank_seconds + self.chat_seconds

    def minimum_platform_stop_seconds(self, graceful_seconds: float) -> float:
        """Smallest stop grace that lets a worst-case request finish inside the app."""
        return graceful_seconds + self.effective_wait_seconds + INFRA_CLOSE_SECONDS

    def summary(self) -> str:
        configured = "derived" if self.configured_wait_seconds is None else "explicit"
        return (
            f"embedding={self.embedding_seconds:g}s rerank={self.rerank_seconds:g}s chat={self.chat_seconds:g}s "
            f"sql={self.sql_seconds:g}s allowance={self.wait_allowance_seconds:g}s "
            f"graph_wall={self.graph_wall_seconds:g}s ticket={self.ticket_seconds:g}s "
            f"cleanup={self.cleanup_seconds:g}s required_wait={self.required_wait_seconds:g}s "
            f"worker_wait={self.effective_wait_seconds:g}s ({configured}) "
            f"stream_cap={MAX_GRAPH_WALL_SECONDS:g}s infra_close={INFRA_CLOSE_SECONDS:g}s"
        )


def compute_runtime_budget(settings: object, configured_wait: float | None = None) -> RuntimeBudget:
    embedding = float(settings.embedding_timeout_seconds)  # type: ignore[attr-defined]
    chat = float(settings.chat_timeout_seconds)  # type: ignore[attr-defined]
    rerank = float(settings.reranker_timeout_seconds) if settings.reranker_enabled else 0.0  # type: ignore[attr-defined]
    sql = settings.postgres_request_budget_ms / 1000  # type: ignore[attr-defined]
    ticket = float(settings.java_timeout_seconds)  # type: ignore[attr-defined]
    wall = embedding + rerank + chat + sql + WAIT_ALLOWANCE_SECONDS
    required = max(ticket, wall + CLEANUP_SECONDS)
    return RuntimeBudget(
        embedding_seconds=embedding,
        rerank_seconds=rerank,
        chat_seconds=chat,
        sql_seconds=sql,
        wait_allowance_seconds=WAIT_ALLOWANCE_SECONDS,
        graph_wall_seconds=wall,
        ticket_seconds=ticket,
        cleanup_seconds=CLEANUP_SECONDS,
        required_wait_seconds=required,
        configured_wait_seconds=configured_wait,
    )


def validate_runtime_budget(settings: object, configured_wait: float | None) -> RuntimeBudget:
    """Return the budget or raise ValueError. Never adjusts a value."""
    if configured_wait is not None:
        if isinstance(configured_wait, bool) or not isinstance(configured_wait, (int, float)):
            raise ValueError("KNOWLEDGE_QA_WORKER_JOIN_SECONDS 必须是数字")
        if not math.isfinite(configured_wait) or configured_wait <= 0:
            raise ValueError("KNOWLEDGE_QA_WORKER_JOIN_SECONDS 必须大于 0")
    budget = compute_runtime_budget(settings, None if configured_wait is None else float(configured_wait))
    if budget.graph_wall_seconds > MAX_GRAPH_WALL_SECONDS:
        raise ValueError(
            "知识问答单次请求总时限 "
            f"{budget.graph_wall_seconds:g} 秒超过上限 {MAX_GRAPH_WALL_SECONDS:g} 秒。"
            f"总时限 = Embedding {budget.embedding_seconds:g} + Rerank {budget.rerank_seconds:g} + "
            f"Chat {budget.chat_seconds:g} + SQL {budget.sql_seconds:g} + 等待余量 {budget.wait_allowance_seconds:g}。"
            "请降低 EMBEDDING_TIMEOUT_SECONDS、CHAT_TIMEOUT_SECONDS、RERANKER_TIMEOUT_SECONDS 或 POSTGRES_REQUEST_BUDGET_MS。"
        )
    if configured_wait is not None:
        if configured_wait < budget.required_wait_seconds:
            raise ValueError(
                f"KNOWLEDGE_QA_WORKER_JOIN_SECONDS={configured_wait:g} 小于所需的停机等待 "
                f"{budget.required_wait_seconds:g} 秒（单次请求总时限 {budget.graph_wall_seconds:g} + 清理 "
                f"{budget.cleanup_seconds:g}）。请调大该值，或不设置以使用计算值。"
            )
        if configured_wait > MAX_WORKER_WAIT_SECONDS:
            raise ValueError(f"KNOWLEDGE_QA_WORKER_JOIN_SECONDS 不能大于 {MAX_WORKER_WAIT_SECONDS:g} 秒")
    return budget
