"""Read-only HTTP client for Java internal contract lookup.

The caller supplies a ticket Java already bound to a user. This client never
sends tenant_id or actor_id, and it has no write methods.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import logging
import threading

import httpx

from app.models.http_budget import get_within

logger = logging.getLogger(__name__)

_SAFE = {
    400: ("invalid", "合同编号不合法"),
    401: ("unauthorized", "合同查询未授权"),
    403: ("forbidden", "无权查询合同"),
    404: ("not_found", "合同不存在"),
}


class JavaBackendError(Exception):
    def __init__(self, code: str, safe_message: str) -> None:
        super().__init__(safe_message)
        self.code = code
        self.safe_message = safe_message


@dataclass(frozen=True)
class ContractVersionRecord:
    version_no: int
    version_label: str
    change_summary: str
    filename: str
    created_at: str | None


@dataclass(frozen=True)
class ContractRecord:
    contract_no: str
    title: str
    contract_type: str
    counterparty_name: str
    amount: str
    currency: str
    sign_date: str | None
    effective_date: str | None
    expiry_date: str | None
    status: str
    status_label: str
    description: str | None
    current_version: ContractVersionRecord | None


@dataclass(frozen=True)
class KnowledgeQaGrant:
    tenant_id: UUID
    actor_id: UUID
    conversation_id: UUID
    action: str
    allow_tenant_read: bool
    memory_grant_id: UUID | None = None
    memory_action: str | None = None
    memory_scope: str | None = None
    caller_proof: str | None = None
    request_id: str | None = None


@dataclass(frozen=True)
class MemoryGrant:
    tenant_id: UUID
    actor_id: UUID
    action: str
    scope: str | None
    allow_tenant_read: bool
    allow_tenant_write: bool
    memory_id: UUID | None
    expected_version: int | None
    grant_id: UUID | None = None
    caller_proof: str | None = None
    request_id: str | None = None


_PROOF = re.compile(r"[A-Za-z0-9_-]{43,128}")
_REQUEST = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_KNOWLEDGE_ACTIONS = frozenset({"knowledge_qa_stream", "knowledge_qa_history"})
_MEMORY_ACTIONS = frozenset({
    "memory_create_user",
    "memory_create_tenant",
    "memory_candidate_create_user",
    "memory_candidate_create_tenant",
    "memory_confirm_user",
    "memory_confirm_tenant",
    "memory_list_user",
    "memory_list_tenant",
    "memory_list_visible",
    "memory_get",
    "memory_update",
    "memory_archive",
    "memory_delete",
})


class _DetachedTransport(httpx.BaseTransport):
    """Forward requests without closing the caller's shared transport."""

    def __init__(self, inner: httpx.BaseTransport) -> None:
        self._inner = inner

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        return self._inner.handle_request(request)

    def close(self) -> None:
        return


class JavaBackendClient:
    def __init__(self, base_url: str, token: str, *, timeout: float = 5.0, transport: httpx.BaseTransport | None = None) -> None:
        self._token = token
        self._base_url = base_url.rstrip("/")
        self._budget = float(timeout)
        self._transport = transport
        self._client = httpx.Client(base_url=self._base_url, timeout=timeout, transport=transport)

    def close(self) -> None:
        self._client.close()

    def _redeem_client(self) -> httpx.Client:
        transport = None if self._transport is None else _DetachedTransport(self._transport)
        return httpx.Client(base_url=self._base_url, timeout=httpx.Timeout(self._budget), transport=transport)

    def get_contract_by_number(self, contract_no: str, ticket: str) -> ContractRecord:
        try:
            response = self._client.get(
                "/internal/v1/contracts",
                params={"contractNo": contract_no},
                headers={
                    "X-Agent-Token": self._token,
                    "X-Actor-Ticket": ticket,
                    "Accept": "application/json",
                },
            )
        except httpx.HTTPError as exc:
            raise JavaBackendError("unavailable", "合同服务暂时不可用") from exc
        if response.status_code != 200:
            code, message = _SAFE.get(response.status_code, ("unavailable", "合同服务暂时不可用"))
            raise JavaBackendError(code, message)
        try:
            payload = response.json()
        except ValueError as exc:
            raise JavaBackendError("invalid_response", "合同数据无法解析") from exc
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise JavaBackendError("invalid_response", "合同数据无法解析")
        return _record(data)

    def redeem_knowledge_qa_ticket(self, ticket: str) -> KnowledgeQaGrant:
        """Redeem one ticket. One attempt, on a client no other request shares.

        A lost response does not reveal whether Java already consumed the
        ticket. This method does not retry and does not claim the ticket is
        still unused.
        """
        if not isinstance(ticket, str) or not ticket:
            raise JavaBackendError("unauthorized", "未认证")
        client = self._redeem_client()
        try:
            try:
                response = get_within(
                    client,
                    "/internal/v1/knowledge-qa/tickets/redeem",
                    headers={
                        "X-Agent-Token": self._token,
                        "X-Knowledge-Qa-Ticket": ticket,
                        "Accept": "application/json",
                    },
                    budget_seconds=self._budget,
                )
            except httpx.HTTPError as exc:
                logger.error(
                    "票据兑换结果不明确 thread=%s error=%s。不重试，不进入知识问答。超时或断连不能说明票据未被消费。",
                    threading.get_ident(),
                    exc.__class__.__name__,
                )
                raise JavaBackendError("unavailable", "身份授权暂时不可用") from exc
        finally:
            client.close()
        if response.status_code == 401:
            raise JavaBackendError("unauthorized", "未认证")
        if response.status_code != 200:
            raise JavaBackendError("unavailable", "身份授权暂时不可用")
        try:
            payload = response.json()
        except ValueError as exc:
            raise JavaBackendError("unavailable", "身份授权暂时不可用") from exc
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise JavaBackendError("unavailable", "身份授权暂时不可用")
        return _grant(data)

    def redeem_memory_ticket(self, ticket: str) -> MemoryGrant:
        """Redeem a one-time memory grant. The ticket is not logged."""
        if not isinstance(ticket, str) or not ticket:
            raise JavaBackendError("unauthorized", "未认证")
        try:
            response = self._client.get(
                "/internal/v1/memory/tickets/redeem",
                headers={
                    "X-Agent-Token": self._token,
                    "X-Memory-Ticket": ticket,
                    "Accept": "application/json",
                },
            )
        except httpx.HTTPError as exc:
            raise JavaBackendError("unavailable", "身份授权暂时不可用") from exc
        if response.status_code == 401:
            raise JavaBackendError("unauthorized", "未认证")
        if response.status_code != 200:
            raise JavaBackendError("unavailable", "身份授权暂时不可用")
        try:
            payload = response.json()
        except ValueError as exc:
            raise JavaBackendError("unavailable", "身份授权暂时不可用") from exc
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise JavaBackendError("unavailable", "身份授权暂时不可用")
        return _memory_grant(data)


def _grant(data: dict[str, Any]) -> KnowledgeQaGrant:
    try:
        action = data["action"]
        allow = data["allowTenantRead"]
        if action not in _KNOWLEDGE_ACTIONS or type(allow) is not bool:
            raise ValueError("claim")
        recall = _recall_material(data, allow)
        return KnowledgeQaGrant(
            tenant_id=UUID(str(data["tenantId"])),
            actor_id=UUID(str(data["actorId"])),
            conversation_id=UUID(str(data["conversationId"])),
            action=action,
            allow_tenant_read=allow,
            memory_grant_id=recall[0],
            memory_action=recall[1],
            memory_scope=recall[2],
            caller_proof=recall[3],
            request_id=recall[4],
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise JavaBackendError("unauthorized", "未认证") from exc


def _recall_material(
    data: dict[str, Any], allow_tenant_read: bool
) -> tuple[UUID | None, str | None, str | None, str | None, str | None]:
    grant_raw = data.get("grantId")
    if grant_raw is None:
        return (None, None, None, None, None)
    action = data.get("memoryAction")
    scope = data.get("scope")
    proof = data.get("callerProof")
    request_id = data.get("requestId")
    if action == "memory_list_user":
        expected_scope: str | None = "user"
        if allow_tenant_read:
            raise ValueError("recall")
    elif action == "memory_list_visible":
        expected_scope = None
        if not allow_tenant_read:
            raise ValueError("recall")
    else:
        raise ValueError("recall")
    if scope != expected_scope or not isinstance(proof, str) or _PROOF.fullmatch(proof) is None:
        raise ValueError("recall")
    if not isinstance(request_id, str) or _REQUEST.fullmatch(request_id) is None:
        raise ValueError("recall")
    return (UUID(str(grant_raw)), action, scope, proof, request_id)


def _memory_grant(data: dict[str, Any]) -> MemoryGrant:
    try:
        action = data["action"]
        read = data["allowTenantRead"]
        write = data["allowTenantWrite"]
        if action not in _MEMORY_ACTIONS or type(read) is not bool or type(write) is not bool:
            raise ValueError("claim")
        scope = data.get("scope")
        if scope is not None and scope not in {"user", "tenant"}:
            raise ValueError("scope")
        memory_raw = data.get("memoryId")
        memory_id = None if memory_raw is None else UUID(str(memory_raw))
        version = data.get("expectedVersion")
        if version is not None and (type(version) is not int or isinstance(version, bool) or version < 1):
            raise ValueError("version")
        grant_id, caller_proof, request_id = _authorization_material(data)
        grant = MemoryGrant(
            tenant_id=UUID(str(data["tenantId"])),
            actor_id=UUID(str(data["actorId"])),
            action=action,
            scope=scope,
            allow_tenant_read=read,
            allow_tenant_write=write,
            memory_id=memory_id,
            expected_version=version,
            grant_id=grant_id,
            caller_proof=caller_proof,
            request_id=request_id,
        )
        if not _memory_grant_consistent(grant):
            raise ValueError("shape")
        return grant
    except (KeyError, TypeError, ValueError) as exc:
        raise JavaBackendError("unauthorized", "未认证") from exc


def _authorization_material(data: dict[str, Any]) -> tuple[UUID | None, str | None, str | None]:
    grant_raw = data.get("grantId")
    proof_raw = data.get("callerProof")
    request_raw = data.get("requestId")
    grant_id = None if grant_raw is None else UUID(str(grant_raw))
    proof = None if proof_raw is None else str(proof_raw)
    request_id = None if request_raw is None else str(request_raw)
    if (grant_id is None) != (proof is None):
        raise ValueError("authorization")
    if proof is not None and _PROOF.fullmatch(proof) is None:
        raise ValueError("proof")
    if request_id is not None and _REQUEST.fullmatch(request_id) is None:
        raise ValueError("request")
    return grant_id, proof, request_id


def _memory_grant_consistent(grant: MemoryGrant) -> bool:
    no_memory = grant.memory_id is None
    no_version = grant.expected_version is None
    if grant.action in {"memory_create_user", "memory_candidate_create_user", "memory_list_user"}:
        return (
            grant.scope == "user"
            and not grant.allow_tenant_read
            and not grant.allow_tenant_write
            and no_memory
            and no_version
        )
    if grant.action in {"memory_create_tenant", "memory_candidate_create_tenant"}:
        return grant.scope == "tenant" and grant.allow_tenant_write and no_memory and no_version
    if grant.action == "memory_confirm_user":
        return (
            grant.scope == "user"
            and not grant.allow_tenant_read
            and not grant.allow_tenant_write
            and grant.memory_id is not None
            and grant.expected_version is not None
        )
    if grant.action == "memory_confirm_tenant":
        return (
            grant.scope == "tenant"
            and grant.allow_tenant_write
            and grant.memory_id is not None
            and grant.expected_version is not None
        )
    if grant.action == "memory_list_tenant":
        return (
            grant.scope == "tenant"
            and grant.allow_tenant_read
            and not grant.allow_tenant_write
            and no_memory
            and no_version
        )
    if grant.action == "memory_list_visible":
        return (
            grant.scope is None
            and grant.allow_tenant_read
            and not grant.allow_tenant_write
            and no_memory
            and no_version
        )
    if grant.action == "memory_get":
        return grant.scope is None and grant.memory_id is not None and no_version
    if grant.action in {"memory_update", "memory_archive", "memory_delete"}:
        return grant.scope is None and grant.memory_id is not None and grant.expected_version is not None
    return False


def _record(data: dict[str, Any]) -> ContractRecord:
    try:
        version = _version(data.get("currentVersion"))
        return ContractRecord(
            contract_no=_text(data, "contractNo"),
            title=_text(data, "title"),
            contract_type=_text(data, "contractType"),
            counterparty_name=_text(data, "counterpartyName"),
            amount=_text(data, "amount"),
            currency=_text(data, "currency"),
            sign_date=_optional(data, "signDate"),
            effective_date=_optional(data, "effectiveDate"),
            expiry_date=_optional(data, "expiryDate"),
            status=_text(data, "status"),
            status_label=_text(data, "statusLabel"),
            description=_optional(data, "description"),
            current_version=version,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise JavaBackendError("invalid_response", "合同数据无法解析") from exc


def _version(value: object) -> ContractVersionRecord | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise TypeError("currentVersion")
    version_no = value.get("versionNo")
    if isinstance(version_no, bool) or not isinstance(version_no, int):
        raise TypeError("versionNo")
    created = value.get("createdAt")
    return ContractVersionRecord(
        version_no=version_no,
        version_label=_text(value, "versionLabel"),
        change_summary=_text(value, "changeSummary"),
        filename=_text(value, "filename"),
        created_at=created if isinstance(created, str) and created else None,
    )


def _text(data: dict[str, Any], key: str) -> str:
    value = data[key]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(key)
    return value


def _optional(data: dict[str, Any], key: str) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(key)
    return value
