"""Internal memory API for the Java gateway.

The browser never calls this router. Java sends the shared internal token
and a one-time memory ticket. Identity and tenant permissions come only from
the redeemed ticket. Bodies and query strings cannot supply them.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.clients.java_backend.client import JavaBackendError, MemoryGrant
from app.core.internal_auth import require_gateway
from app.core.request_context import current_request_id
from app.memory.context import MemoryAccessContext
from app.memory.errors import (
    MemoryAccessError,
    MemoryForbidden,
    MemoryNotFound,
    MemoryValidationError,
    MemoryVersionConflict,
)
from app.memory.extract import (
    EXTRACT_SYSTEM_PROMPT,
    conversation_excerpt,
    extract_user_prompt,
    parse_candidates,
)
from app.memory.service import MemoryCandidate, MemoryRecord, MemoryService
from app.persistence.authorization_transaction import (
    CONSUME_DENIAL_SQLSTATE,
    UNAVAILABLE_SQLSTATES,
    AuthorizationTransactionFailed,
)

router = APIRouter()
logger = logging.getLogger(__name__)
_SCOPES = {"user", "tenant"}
_TYPES = {"preference", "format", "work_scope", "organization_practice"}
_STATUSES = {"active", "archived", "expired", "deleted"}
_LIST_QUERY = {"scope", "memory_type", "status", "include_expired"}
_GET_QUERY: set[str] = set()
_TICKET_PATTERN = r"^[A-Za-z0-9_-]{20,128}$"


class CreateMemoryBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: Literal["user", "tenant"]
    memory_type: Literal["preference", "format", "work_scope", "organization_practice"]
    content: str = Field(min_length=1, max_length=1000)
    expires_at: datetime | None = None
    source_conversation_id: UUID | None = None


class UpdateMemoryBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    content: str = Field(min_length=1, max_length=1000)
    expires_at: datetime | None = None

    @field_validator("expected_version", mode="before")
    @classmethod
    def only_int(cls, value: object) -> int:
        if type(value) is not int:
            raise ValueError("记忆版本不合法")
        return value


class VersionMemoryBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)

    @field_validator("expected_version", mode="before")
    @classmethod
    def only_int(cls, value: object) -> int:
        if type(value) is not int:
            raise ValueError("记忆版本不合法")
        return value


class ConversationTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class ExtractMemoryBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: Literal["user", "tenant"]
    conversation_id: UUID
    messages: list[ConversationTurn] = Field(min_length=1, max_length=20)


class ConfirmCandidateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    content: str | None = Field(default=None, min_length=1, max_length=1000)

    @field_validator("expected_version", mode="before")
    @classmethod
    def only_int(cls, value: object) -> int:
        if type(value) is not int:
            raise ValueError("记忆版本不合法")
        return value


def get_memory_service(request: Request) -> MemoryService:
    service = getattr(request.app.state, "memory", None)
    if not isinstance(service, MemoryService):
        raise HTTPException(status_code=503, detail="记忆服务尚未就绪")
    return service


def _ticket(memory_ticket: str | None) -> str:
    if memory_ticket is None or memory_ticket == "":
        raise HTTPException(status_code=401, detail="未认证")
    return memory_ticket


_pause_once = False
_pause_lock = threading.Lock()


def _pause_after_redeem() -> None:
    """Test-only gate between ticket redemption and grant consumption.

    Unset or zero keeps the production path. A positive value sleeps in this
    process so an external test can terminate it. It does not raise.
    """
    global _pause_once
    raw = os.environ.get("MEMORY_PAUSE_AFTER_REDEEM_SECONDS", "").strip()
    if not raw:
        return
    try:
        seconds = float(raw)
    except ValueError:
        return
    if not 0 < seconds <= 30:
        return
    with _pause_lock:
        if _pause_once:
            return
        _pause_once = True
    marker = os.environ.get("MEMORY_REDEEM_MARKER", "").strip()
    if marker:
        Path(marker).write_text(
            datetime.now().astimezone().isoformat(timespec="milliseconds"),
            encoding="utf-8",
        )
    time.sleep(seconds)


def _grant(request: Request, ticket: str) -> MemoryGrant:
    client = getattr(request.app.state, "memory_grants", None)
    if client is None:
        raise HTTPException(status_code=503, detail="身份授权尚未就绪")
    try:
        return client.redeem_memory_ticket(ticket)
    except JavaBackendError as exc:
        if exc.code == "unauthorized":
            raise HTTPException(status_code=401, detail="未认证") from None
        raise HTTPException(status_code=503, detail="身份授权暂时不可用") from None


def _context(grant: MemoryGrant) -> MemoryAccessContext:
    return MemoryAccessContext.for_trusted_caller(
        tenant_id=grant.tenant_id,
        actor_id=grant.actor_id,
        allow_tenant_read=grant.allow_tenant_read,
        allow_tenant_write=grant.allow_tenant_write,
        request_id=grant.request_id or current_request_id(),
        grant_id=grant.grant_id,
        caller_proof=grant.caller_proof,
        action=grant.action,
        scope=grant.scope,
        memory_id=grant.memory_id,
        expected_version=grant.expected_version,
    )


def _matches(
    grant: MemoryGrant,
    action: str,
    *,
    memory_id: UUID | None = None,
    expected_version: int | None = None,
    scope: str | None = None,
) -> None:
    if grant.action != action:
        raise HTTPException(status_code=401, detail="未认证")
    if memory_id is not None and grant.memory_id != memory_id:
        raise HTTPException(status_code=401, detail="未认证")
    if expected_version is not None and grant.expected_version != expected_version:
        raise HTTPException(status_code=401, detail="未认证")
    if scope is not None and grant.scope != scope:
        raise HTTPException(status_code=401, detail="未认证")


def _public_candidate(record: MemoryCandidate) -> dict[str, object]:
    return {
        "id": str(record.id),
        "scope": record.scope,
        "memory_type": record.memory_type,
        "content": record.content,
        "source": record.source,
        "source_conversation_id": None
        if record.source_conversation_id is None
        else str(record.source_conversation_id),
        "status": record.status,
        "created_at": record.created_at.isoformat(),
        "updated_at": record.updated_at.isoformat(),
        "version": record.version,
    }


def _public(record: MemoryRecord) -> dict[str, object]:
    return {
        "id": str(record.id),
        "scope": record.scope,
        "memory_type": record.memory_type,
        "content": record.content,
        "source": record.source,
        "source_conversation_id": None
        if record.source_conversation_id is None
        else str(record.source_conversation_id),
        "status": record.status,
        "created_at": record.created_at.isoformat(),
        "updated_at": record.updated_at.isoformat(),
        "expires_at": None if record.expires_at is None else record.expires_at.isoformat(),
        "deleted_at": None if record.deleted_at is None else record.deleted_at.isoformat(),
        "version": record.version,
    }


def _call(action):
    try:
        return action()
    except MemoryNotFound:
        raise HTTPException(status_code=404, detail="记忆不存在") from None
    except MemoryForbidden:
        raise HTTPException(status_code=403, detail="无权访问租户记忆") from None
    except MemoryVersionConflict:
        raise HTTPException(status_code=409, detail="记忆版本冲突") from None
    except (MemoryValidationError, MemoryAccessError):
        raise HTTPException(status_code=422, detail="请求参数不合法") from None
    except AuthorizationTransactionFailed as exc:
        if exc.sqlstate == CONSUME_DENIAL_SQLSTATE:
            logger.warning("memory grant consume denied sqlstate=%s", CONSUME_DENIAL_SQLSTATE)
            raise HTTPException(status_code=403, detail="无权访问租户记忆") from None
        if exc.sqlstate in UNAVAILABLE_SQLSTATES:
            logger.warning("memory database unavailable sqlstate=%s", exc.sqlstate)
            raise HTTPException(status_code=503, detail="数据库暂时不可用") from None
        logger.warning(
            "memory request failed error=%s sqlstate=%s",
            exc.__class__.__name__,
            exc.sqlstate,
        )
        raise HTTPException(status_code=500, detail="服务内部错误") from None
    except HTTPException:
        raise
    except psycopg.Error as exc:
        if exc.sqlstate in UNAVAILABLE_SQLSTATES:
            logger.warning("memory database unavailable sqlstate=%s", exc.sqlstate)
            raise HTTPException(status_code=503, detail="数据库暂时不可用") from None
        logger.warning(
            "memory request failed error=%s sqlstate=%s",
            exc.__class__.__name__,
            exc.sqlstate,
        )
        raise HTTPException(status_code=500, detail="服务内部错误") from None
    except Exception as exc:
        logger.warning("memory request failed error=%s", exc.__class__.__name__)
        raise HTTPException(status_code=500, detail="服务内部错误") from None


def _reject_unknown(request: Request, allowed: set[str]) -> None:
    unknown = set(request.query_params) - allowed
    if unknown:
        raise HTTPException(status_code=422, detail="请求参数不合法")


def _strict_bool(value: str) -> bool:
    if value == "true":
        return True
    if value == "false":
        return False
    raise HTTPException(status_code=422, detail="请求参数不合法")


def _header(
    memory_ticket: str | None = Header(default=None, alias="X-Memory-Ticket", pattern=_TICKET_PATTERN),
) -> str | None:
    return memory_ticket


@router.post("/memories", dependencies=[Depends(require_gateway)])
def create_memory(
    body: CreateMemoryBody,
    request: Request,
    memory_ticket: str | None = Depends(_header),
    service: MemoryService = Depends(get_memory_service),
):
    grant = _grant(request, _ticket(memory_ticket))
    _pause_after_redeem()
    if body.scope == "user":
        _matches(grant, "memory_create_user", scope="user")
    else:
        _matches(grant, "memory_create_tenant", scope="tenant")
        if not grant.allow_tenant_write:
            raise HTTPException(status_code=403, detail="无权访问租户记忆")
    context = _context(grant)
    record = _call(lambda: service.create(
        context,
        scope=body.scope,
        memory_type=body.memory_type,
        content=body.content,
        expires_at=body.expires_at,
        source_conversation_id=body.source_conversation_id,
    ))
    return _public(record)


@router.get("/memories", dependencies=[Depends(require_gateway)])
def list_memories(
    request: Request,
    memory_ticket: str | None = Depends(_header),
    scope: str | None = Query(default=None),
    memory_type: str | None = Query(default=None),
    status: str | None = Query(default=None),
    include_expired: str = Query(default="false"),
    service: MemoryService = Depends(get_memory_service),
):
    _reject_unknown(request, _LIST_QUERY)
    if scope is not None and scope not in _SCOPES:
        raise HTTPException(status_code=422, detail="请求参数不合法")
    if memory_type is not None and memory_type not in _TYPES:
        raise HTTPException(status_code=422, detail="请求参数不合法")
    if status is not None and status not in _STATUSES:
        raise HTTPException(status_code=422, detail="请求参数不合法")
    include = _strict_bool(include_expired)
    grant = _grant(request, _ticket(memory_ticket))
    if scope == "tenant":
        _matches(grant, "memory_list_tenant", scope="tenant")
    elif scope == "user":
        _matches(grant, "memory_list_user", scope="user")
    else:
        _matches(grant, "memory_list_visible")
    context = _context(grant)
    records = _call(lambda: service.list(
        context,
        scope=scope,
        memory_type=memory_type,
        status=status,
        include_expired=include,
    ))
    return {"items": [_public(record) for record in records]}


@router.get("/memories/{memory_id}", dependencies=[Depends(require_gateway)])
def get_memory(
    memory_id: UUID,
    request: Request,
    memory_ticket: str | None = Depends(_header),
    service: MemoryService = Depends(get_memory_service),
):
    _reject_unknown(request, _GET_QUERY)
    grant = _grant(request, _ticket(memory_ticket))
    _matches(grant, "memory_get", memory_id=memory_id)
    context = _context(grant)
    record = _call(lambda: service.get(context, memory_id))
    if record.scope == "tenant" and not grant.allow_tenant_read:
        raise HTTPException(status_code=404, detail="记忆不存在")
    return _public(record)


@router.put("/memories/{memory_id}", dependencies=[Depends(require_gateway)])
def update_memory(
    memory_id: UUID,
    body: UpdateMemoryBody,
    request: Request,
    memory_ticket: str | None = Depends(_header),
    service: MemoryService = Depends(get_memory_service),
):
    grant = _grant(request, _ticket(memory_ticket))
    _matches(grant, "memory_update", memory_id=memory_id, expected_version=body.expected_version)
    context = _context(grant)
    record = _call(lambda: service.update(
        context,
        memory_id=memory_id,
        expected_version=body.expected_version,
        content=body.content,
        expires_at=body.expires_at,
    ))
    return _public(record)


@router.post("/memories/{memory_id}/archive", dependencies=[Depends(require_gateway)])
def archive_memory(
    memory_id: UUID,
    body: VersionMemoryBody,
    request: Request,
    memory_ticket: str | None = Depends(_header),
    service: MemoryService = Depends(get_memory_service),
):
    grant = _grant(request, _ticket(memory_ticket))
    _matches(grant, "memory_archive", memory_id=memory_id, expected_version=body.expected_version)
    context = _context(grant)
    record = _call(lambda: service.archive(
        context,
        memory_id=memory_id,
        expected_version=body.expected_version,
    ))
    return _public(record)


@router.delete("/memories/{memory_id}", dependencies=[Depends(require_gateway)])
def delete_memory(
    memory_id: UUID,
    body: VersionMemoryBody,
    request: Request,
    memory_ticket: str | None = Depends(_header),
    service: MemoryService = Depends(get_memory_service),
):
    grant = _grant(request, _ticket(memory_ticket))
    _matches(grant, "memory_delete", memory_id=memory_id, expected_version=body.expected_version)
    context = _context(grant)
    record = _call(lambda: service.delete(
        context,
        memory_id=memory_id,
        expected_version=body.expected_version,
    ))
    return _public(record)


@router.get("/memory-candidates", dependencies=[Depends(require_gateway)])
def list_memory_candidates(
    request: Request,
    memory_ticket: str | None = Depends(_header),
    scope: str | None = Query(default=None),
    service: MemoryService = Depends(get_memory_service),
):
    _reject_unknown(request, {"scope"})
    if scope is not None and scope not in _SCOPES:
        raise HTTPException(status_code=422, detail="请求参数不合法")
    grant = _grant(request, _ticket(memory_ticket))
    if scope == "tenant":
        _matches(grant, "memory_list_tenant", scope="tenant")
    elif scope == "user":
        _matches(grant, "memory_list_user", scope="user")
    else:
        _matches(grant, "memory_list_visible")
    context = _context(grant)
    records = _call(lambda: service.list_candidates(context, scope=scope))
    return {"items": [_public_candidate(record) for record in records]}


@router.get("/memory-candidates/{candidate_id}", dependencies=[Depends(require_gateway)])
def get_memory_candidate(
    candidate_id: UUID,
    request: Request,
    memory_ticket: str | None = Depends(_header),
    service: MemoryService = Depends(get_memory_service),
):
    _reject_unknown(request, set())
    grant = _grant(request, _ticket(memory_ticket))
    _matches(grant, "memory_get", memory_id=candidate_id)
    context = _context(grant)
    record = _call(lambda: service.get_candidate(context, candidate_id))
    if record.scope == "tenant" and not grant.allow_tenant_read:
        raise HTTPException(status_code=404, detail="记忆不存在")
    return _public_candidate(record)


@router.post("/memory-candidates/extract", dependencies=[Depends(require_gateway)])
def extract_memory_candidates(
    body: ExtractMemoryBody,
    request: Request,
    memory_ticket: str | None = Depends(_header),
    service: MemoryService = Depends(get_memory_service),
):
    grant = _grant(request, _ticket(memory_ticket))
    if body.scope == "user":
        _matches(grant, "memory_candidate_create_user", scope="user")
    else:
        _matches(grant, "memory_candidate_create_tenant", scope="tenant")
        if not grant.allow_tenant_write:
            raise HTTPException(status_code=403, detail="无权访问租户记忆")
    chat = getattr(request.app.state, "memory_chat", None)
    complete = getattr(chat, "complete", None)
    if not callable(complete):
        raise HTTPException(status_code=503, detail="记忆提取暂时不可用")
    try:
        excerpt = conversation_excerpt([item.model_dump() for item in body.messages])
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="请求参数不合法") from exc
    try:
        raw = complete(system=EXTRACT_SYSTEM_PROMPT, user=extract_user_prompt(body.scope, excerpt))
    except Exception as exc:
        logger.warning("memory extract skipped error=%s", exc.__class__.__name__)
        raise HTTPException(status_code=503, detail="记忆提取暂时不可用") from None
    proposals = parse_candidates(raw)
    context = _context(grant)
    records = _call(lambda: service.store_candidates(
        context,
        scope=body.scope,
        proposals=proposals,
        source_conversation_id=body.conversation_id,
    ))
    logger.info("memory candidates proposed count=%s", len(records))
    return {"items": [_public_candidate(record) for record in records]}


@router.post("/memory-candidates/{candidate_id}/confirm", dependencies=[Depends(require_gateway)])
def confirm_memory_candidate(
    candidate_id: UUID,
    body: ConfirmCandidateBody,
    request: Request,
    memory_ticket: str | None = Depends(_header),
    service: MemoryService = Depends(get_memory_service),
):
    grant = _grant(request, _ticket(memory_ticket))
    if grant.action == "memory_confirm_user":
        _matches(
            grant,
            "memory_confirm_user",
            memory_id=candidate_id,
            expected_version=body.expected_version,
            scope="user",
        )
    elif grant.action == "memory_confirm_tenant":
        _matches(
            grant,
            "memory_confirm_tenant",
            memory_id=candidate_id,
            expected_version=body.expected_version,
            scope="tenant",
        )
        if not grant.allow_tenant_write:
            raise HTTPException(status_code=403, detail="无权访问租户记忆")
    else:
        raise HTTPException(status_code=401, detail="未认证")
    context = _context(grant)
    record = _call(lambda: service.confirm_candidate(
        context,
        candidate_id=candidate_id,
        expected_version=body.expected_version,
        content=body.content,
    ))
    return _public(record)


@router.post("/memory-candidates/{candidate_id}/reject", dependencies=[Depends(require_gateway)])
def reject_memory_candidate(
    candidate_id: UUID,
    body: VersionMemoryBody,
    request: Request,
    memory_ticket: str | None = Depends(_header),
    service: MemoryService = Depends(get_memory_service),
):
    grant = _grant(request, _ticket(memory_ticket))
    _matches(grant, "memory_update", memory_id=candidate_id, expected_version=body.expected_version)
    context = _context(grant)
    record = _call(lambda: service.reject_candidate(
        context,
        candidate_id=candidate_id,
        expected_version=body.expected_version,
    ))
    return _public_candidate(record)
