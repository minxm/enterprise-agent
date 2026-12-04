"""Trusted identity for memory reads and writes.

Production HTTP routes build this only from a memory ticket Java already
redeemed. Knowledge QA recall builds it from the redeemed QA grant and keeps
tenant write disabled. Tests may call for_trusted_caller directly. This
module does not read a browser body, a query string, a GUC, or a model
argument. Nothing in MemoryService turns a false grant into a true one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from uuid import UUID

from app.memory.errors import MemoryAccessError

_REQUEST_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_PROOF = re.compile(r"[A-Za-z0-9_-]{43,128}")


@dataclass(frozen=True)
class MemoryAccessContext:
    tenant_id: UUID
    actor_id: UUID
    allow_tenant_read: bool = False
    allow_tenant_write: bool = False
    request_id: str | None = None
    grant_id: UUID | None = None
    caller_proof: str | None = None
    action: str | None = None
    scope: str | None = None
    memory_id: UUID | None = None
    expected_version: int | None = None

    def __post_init__(self) -> None:
        if type(self.tenant_id) is not UUID or type(self.actor_id) is not UUID:
            raise MemoryAccessError("身份必须是 UUID")
        if type(self.allow_tenant_read) is not bool or type(self.allow_tenant_write) is not bool:
            raise MemoryAccessError("租户记忆授权必须是布尔值")
        if self.request_id is not None and (
            type(self.request_id) is not str or _REQUEST_ID.fullmatch(self.request_id) is None
        ):
            raise MemoryAccessError("request_id 不合法")
        if (self.grant_id is None) != (self.caller_proof is None):
            raise MemoryAccessError("授权材料不完整")
        if self.grant_id is not None and type(self.grant_id) is not UUID:
            raise MemoryAccessError("授权材料不完整")
        if self.caller_proof is not None and (
            type(self.caller_proof) is not str or _PROOF.fullmatch(self.caller_proof) is None
        ):
            raise MemoryAccessError("授权材料不完整")
        if self.grant_id is not None and (type(self.action) is not str or not self.action):
            raise MemoryAccessError("授权材料不完整")
        if self.memory_id is not None and type(self.memory_id) is not UUID:
            raise MemoryAccessError("授权材料不完整")
        if self.expected_version is not None and (
            type(self.expected_version) is not int or isinstance(self.expected_version, bool) or self.expected_version < 1
        ):
            raise MemoryAccessError("授权材料不完整")

    @classmethod
    def for_trusted_caller(
        cls,
        *,
        tenant_id: UUID,
        actor_id: UUID,
        allow_tenant_read: bool = False,
        allow_tenant_write: bool = False,
        request_id: str | None = None,
        grant_id: UUID | None = None,
        caller_proof: str | None = None,
        action: str | None = None,
        scope: str | None = None,
        memory_id: UUID | None = None,
        expected_version: int | None = None,
    ) -> MemoryAccessContext:
        """Build a context after the caller has already authenticated the actor."""
        return cls(
            tenant_id=tenant_id,
            actor_id=actor_id,
            allow_tenant_read=allow_tenant_read,
            allow_tenant_write=allow_tenant_write,
            request_id=request_id,
            grant_id=grant_id,
            caller_proof=caller_proof,
            action=action,
            scope=scope,
            memory_id=memory_id,
            expected_version=expected_version,
        )
