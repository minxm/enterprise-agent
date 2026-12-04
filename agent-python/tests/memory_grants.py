"""Scripted memory-ticket redeemer for route tests. Production routes never use it."""

from __future__ import annotations

import secrets
from uuid import UUID

from app.clients.java_backend.client import JavaBackendError, MemoryGrant


class MemoryGrantBook:
    def __init__(self) -> None:
        self.pending: dict[str, MemoryGrant] = {}

    def issue(
        self,
        *,
        tenant_id: UUID,
        actor_id: UUID,
        action: str,
        scope: str | None = None,
        allow_tenant_read: bool = False,
        allow_tenant_write: bool = False,
        memory_id: UUID | None = None,
        expected_version: int | None = None,
    ) -> str:
        ticket = secrets.token_urlsafe(32)
        self.pending[ticket] = MemoryGrant(
            tenant_id=tenant_id,
            actor_id=actor_id,
            action=action,
            scope=scope,
            allow_tenant_read=allow_tenant_read,
            allow_tenant_write=allow_tenant_write,
            memory_id=memory_id,
            expected_version=expected_version,
        )
        return ticket

    def redeem_memory_ticket(self, ticket: str) -> MemoryGrant:
        grant = self.pending.pop(ticket, None)
        if grant is None:
            raise JavaBackendError("unauthorized", "未认证")
        return grant


class UnavailableMemoryGrants:
    def redeem_memory_ticket(self, ticket: str) -> MemoryGrant:
        raise JavaBackendError("unavailable", "身份授权暂时不可用")
