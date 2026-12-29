"""Run the contract review graph until it interrupts, then resume it later.

The HTTP call returns when the graph reaches the approval interrupt. It does
not wait for a person. Resume loads the decision from Java and ignores any
approved flag a caller might try to send.
"""

from __future__ import annotations

import logging
import secrets
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Protocol
from uuid import UUID

from langgraph.types import Command

from app.agents.contract_review.builder import build_contract_review_graph
from app.agents.contract_review.memory_recall import bind_review_memories, reset_review_memories
from app.agents.contract_review.model_review import bind_model_run, reset_model_run
from app.agents.contract_review.multi_agent import bind_collaboration, reset_collaboration
from app.agents.contract_review.snapshot import bind_snapshot, reset_snapshot
from app.agents.contract_review.text import ContractTextReader, bind_reader, reset_reader
from app.core.config import settings
from app.core.request_context import current_request_id
from app.memory.context import MemoryAccessContext
from app.memory.errors import MemoryAccessError, MemoryForbidden
from app.persistence.db_budget import (
    current_request_budget,
    forget_budget,
    open_request_budget,
    remember_budget,
)
from app.persistence.fence_context import (
    EXECUTION_TOKEN_KEY,
    fence_scope,
    register_execution,
    tenant_scope,
    unregister_execution,
)

logger = logging.getLogger(__name__)


class ReviewFlowError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class ApprovalDirectory(Protocol):
    def fetch(self, approval_id: str, ticket: str) -> dict[str, Any]:
        """Return the Java approval record. Raise ReviewFlowError when Java refuses."""


class ContractReviewService:
    def __init__(
        self,
        directory: ApprovalDirectory,
        checkpointer: object,
        reader: ContractTextReader | None = None,
        fences: Any = None,
        *,
        chat: object | None = None,
        model_enabled: bool = False,
        batch_chars: int | None = None,
        retriever: object | None = None,
        multi_agent_budget_seconds: float | None = None,
        memory: object | None = None,
        memory_authorization_mode: str = "legacy",
    ) -> None:
        self._retriever = retriever
        self._multi_budget = float(
            settings.contract_review_multi_agent_budget_seconds
            if multi_agent_budget_seconds is None else multi_agent_budget_seconds
        )
        self._directory = directory
        self._reader = reader
        self._fences = fences
        self._chat = chat
        self._model_enabled = model_enabled is True
        chosen = settings.contract_review_batch_chars if batch_chars is None else batch_chars
        if type(chosen) is not int or not 20 <= chosen <= 12_000:
            raise ValueError("CONTRACT_REVIEW_BATCH_CHARS 必须在 20 到 12000 之间")
        self._batch_chars = chosen
        self._graph = build_contract_review_graph(checkpointer)
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}
        self._memory = memory
        self._memory_authorization_mode = (
            memory_authorization_mode if memory_authorization_mode in {"legacy", "grant"} else "legacy"
        )

    def close(self) -> None:
        close = getattr(self._directory, "close", None)
        if callable(close):
            close()

    def stream_start(
        self,
        approval_id: str,
        ticket: str,
        *,
        allow_tenant_read: bool = False,
        recall_grant: dict[str, Any] | None = None,
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        task = self._load(approval_id, ticket)
        if task["status"] != "pending":
            raise ReviewFlowError(409, "审批任务不在待处理状态")
        checkpoint_thread = checkpoint_thread_id(task["tenant_id"], task["thread_id"])
        with self._lock(task["thread_id"]):
            with self._read(task, checkpoint_thread) as config:
                existing = self._graph.get_state(config)
            values = dict(existing.values or {})
            if values:
                if values.get("tenant_id") != task["tenant_id"] or values.get("approval_id") != task["approval_id"]:
                    raise ReviewFlowError(403, "租户与流程不匹配")
                if existing.interrupts:
                    yield from _waiting(approval_id, values)
                    return
                raise ReviewFlowError(409, "审批流程已经结束")
            if task.get("file_id") and self._reader is None:
                raise ReviewFlowError(409, "合同原文未绑定")
            token = bind_snapshot(task)
            reader_token = bind_reader(self._reader)
            mode_token = self._bind_model()
            collaboration_token = bind_collaboration(self._retriever, self._multi_budget)
            memory_token = bind_review_memories(
                self._recall_review(task, allow_tenant_read is True, recall_grant)
            )
            try:
                with self._write(task, checkpoint_thread) as config:
                    self._graph.invoke(_initial(task), config)
                with self._read(task, checkpoint_thread) as config:
                    saved = self._graph.get_state(config)
            finally:
                reset_review_memories(memory_token)
                reset_collaboration(collaboration_token)
                reset_model_run(mode_token)
                reset_reader(reader_token)
                reset_snapshot(token)
            if not saved.interrupts:
                raise ReviewFlowError(409, "审批流程没有进入等待")
            yield from _waiting(approval_id, dict(saved.values or {}))

    def stream_resume(self, approval_id: str, ticket: str) -> Iterator[tuple[str, dict[str, Any]]]:
        task = self._load(approval_id, ticket)
        checkpoint_thread = checkpoint_thread_id(task["tenant_id"], task["thread_id"])
        with self._lock(task["thread_id"]):
            with self._read(task, checkpoint_thread) as config:
                saved = self._graph.get_state(config)
            values = dict(saved.values or {})
            if not values:
                raise ReviewFlowError(404, "审批流程不存在")
            if values.get("tenant_id") != task["tenant_id"] or values.get("thread_id") != task["thread_id"]:
                raise ReviewFlowError(403, "租户与流程不匹配")
            if values.get("approval_id") != task["approval_id"]:
                raise ReviewFlowError(409, "审批任务与流程不匹配")
            if not saved.interrupts:
                yield from _terminal(task, values)
                return
            if task["status"] not in {"approved", "rejected"}:
                raise ReviewFlowError(409, "审批尚未完成")
            token = bind_snapshot(task)
            reader_token = bind_reader(self._reader)
            mode_token = self._bind_model()
            memory_token = bind_review_memories(())
            try:
                with self._write(task, checkpoint_thread) as config:
                    # The resume value is only a wake-up. The node reads Java's record.
                    result = self._graph.invoke(Command(resume={"source": "approval_task"}), config)
            finally:
                reset_review_memories(memory_token)
                reset_model_run(mode_token)
                reset_reader(reader_token)
                reset_snapshot(token)
            if not isinstance(result, dict) or result.get("branch") not in {"approved", "rejected"}:
                raise ReviewFlowError(409, "审批流程未能按决定继续")
            yield from _terminal(task, result)

    def _load(self, approval_id: str, ticket: str) -> dict[str, Any]:
        task = self._directory.fetch(approval_id, ticket)
        if not isinstance(task, dict):
            raise ReviewFlowError(502, "审批任务读取失败")
        required = ("approval_id", "tenant_id", "contract_id", "thread_id", "status")
        if any(not isinstance(task.get(key), str) or not task[key] for key in required):
            raise ReviewFlowError(502, "审批任务读取失败")
        if task["approval_id"] != approval_id:
            raise ReviewFlowError(409, "审批任务与流程不匹配")
        if task["status"] not in {"pending", "approved", "rejected", "cancelled"}:
            raise ReviewFlowError(502, "审批任务读取失败")
        for key in ("file_id", "version_id"):
            value = task.get(key)
            if value is not None and (not isinstance(value, str) or not value):
                raise ReviewFlowError(502, "审批任务读取失败")
        if task.get("review_mode") not in (None, "single", "multi_agent"):
            raise ReviewFlowError(502, "审批任务读取失败")
        return task

    def _recall_review(
        self,
        task: dict[str, Any],
        allow_tenant_read: bool,
        recall_grant: dict[str, Any] | None,
    ) -> tuple[str, ...]:
        """Recall confirmed memories for this start. Failures skip memory and continue."""
        if self._memory is None:
            return ()
        try:
            tenant = UUID(str(task["tenant_id"]))
            actor = UUID(str(task["requested_by"]))
        except (KeyError, ValueError, TypeError):
            return ()
        if self._memory_authorization_mode == "grant":
            grant = recall_grant if isinstance(recall_grant, dict) else None
            expected_action = "memory_list_visible" if allow_tenant_read else "memory_list_user"
            expected_scope = None if allow_tenant_read else "user"
            if (
                grant is None
                or grant.get("action") != expected_action
                or grant.get("scope") != expected_scope
                or grant.get("grant_id") is None
                or not grant.get("caller_proof")
            ):
                logger.info("memory recall skipped count=0")
                return ()
            try:
                access = MemoryAccessContext.for_trusted_caller(
                    tenant_id=tenant,
                    actor_id=actor,
                    allow_tenant_read=allow_tenant_read,
                    allow_tenant_write=False,
                    request_id=grant.get("request_id") if isinstance(grant.get("request_id"), str) else current_request_id(),
                    grant_id=grant.get("grant_id"),
                    caller_proof=grant.get("caller_proof"),
                    action=grant.get("action"),
                    scope=grant.get("scope"),
                )
                snippets = self._memory.recall(access)  # type: ignore[attr-defined]
            except (MemoryForbidden, MemoryAccessError, Exception) as exc:
                logger.warning("memory recall skipped error=%s", exc.__class__.__name__)
                return ()
        else:
            try:
                access = MemoryAccessContext.for_trusted_caller(
                    tenant_id=tenant,
                    actor_id=actor,
                    allow_tenant_read=allow_tenant_read,
                    allow_tenant_write=False,
                    request_id=current_request_id(),
                )
                snippets = self._memory.recall(access)  # type: ignore[attr-defined]
            except Exception as exc:
                logger.warning("memory recall skipped error=%s", exc.__class__.__name__)
                return ()
        lines: list[str] = []
        for item in snippets or ():
            content = getattr(item, "content", None)
            if type(content) is str and content.strip():
                lines.append(content.strip())
        logger.info("memory recall ready count=%s", len(lines))
        return tuple(lines)

    def _bind_model(self):
        mode = "model" if self._model_enabled else "keyword"
        return bind_model_run(mode, self._chat, self._batch_chars)

    def _lock(self, thread_id: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(thread_id, threading.Lock())

    @contextmanager
    def _read(self, task: dict[str, Any], checkpoint_thread: str) -> Iterator[dict[str, object]]:
        if self._fences is None:
            yield _config(checkpoint_thread)
            return
        with tenant_scope(UUID(str(task["tenant_id"]))):
            yield _config(checkpoint_thread)

    @contextmanager
    def _write(self, task: dict[str, Any], checkpoint_thread: str) -> Iterator[dict[str, object]]:
        if self._fences is None:
            yield _config(checkpoint_thread)
            return
        tenant = UUID(str(task["tenant_id"]))
        with open_request_budget(
            "contract-review",
            budget_ms=settings.postgres_request_budget_ms,
            statement_cap_ms=settings.postgres_statement_timeout_ms,
        ):
            fence = self._fences.next_fence(tenant, checkpoint_thread)
            execution = secrets.token_urlsafe(32)
            register_execution(execution, tenant, checkpoint_thread, fence)
            active = current_request_budget()
            if active is not None:
                remember_budget(execution, active)
            try:
                with tenant_scope(tenant), fence_scope(tenant, checkpoint_thread, fence):
                    yield _config(checkpoint_thread, execution)
            finally:
                forget_budget(execution)
                unregister_execution(execution)


def checkpoint_thread_id(tenant_id: str, thread_id: str) -> str:
    """Map one approval thread onto the checkpoint fence key.

    The business thread id stays a UUID. The existing fence table only accepts
    kq:{tenant}:{id}, which is how Knowledge QA already names a thread.
    """
    tenant = UUID(str(tenant_id))
    thread = UUID(str(thread_id))
    return f"kq:{tenant}:{thread}"


def _config(thread_id: str, execution: str | None = None) -> dict[str, object]:
    configurable: dict[str, object] = {"thread_id": thread_id}
    if execution is not None:
        configurable[EXECUTION_TOKEN_KEY] = execution
    return {"configurable": configurable}


def _initial(task: dict[str, Any]) -> dict[str, object]:
    return {
        "approval_id": task["approval_id"],
        "tenant_id": task["tenant_id"],
        "contract_id": task["contract_id"],
        "thread_id": task["thread_id"],
        "applied": 0,
        "status": "reviewing",
    }


def _waiting(approval_id: str, values: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    yield "run_started", {"approval_id": approval_id, "status": "pending"}
    review = values.get("review")
    if isinstance(review, dict):
        yield "review_ready", review
    yield "approval_required", {"approval_id": approval_id, "status": "pending"}


def _terminal(task: dict[str, Any], values: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    outcome = values.get("outcome")
    branch = values.get("branch")
    applied = values.get("applied")
    if not isinstance(outcome, str) or not isinstance(branch, str) or type(applied) is not int:
        raise ReviewFlowError(409, "审批流程结果不完整")
    yield "run_resumed", {"approval_id": task["approval_id"], "status": task["status"]}
    yield "approval_completed", {
        "approval_id": task["approval_id"],
        "decision": task.get("decision"),
        "status": task["status"],
    }
    yield "run_completed", {"approval_id": task["approval_id"], "outcome": outcome, "branch": branch, "applied": applied}
