"""Grant mode must refuse a context that would otherwise use the old GUC path."""

from uuid import UUID

import pytest

from app.core.config import Settings
from app.memory.context import MemoryAccessContext
from app.memory.errors import MemoryAccessError
from app.memory.service import MemoryService

TENANT = UUID("00000000-0000-4000-8000-00000000e491")
ACTOR = UUID("00000000-0000-4000-8000-00000000a491")


class UnusedPool:
    def connection(self):
        raise AssertionError("grant mode opened a database connection")


def test_grant_mode_rejects_a_context_without_grant_material():
    service = MemoryService(UnusedPool(), authorization_mode="grant")
    context = MemoryAccessContext.for_trusted_caller(tenant_id=TENANT, actor_id=ACTOR)
    with pytest.raises(MemoryAccessError, match="授权材料不完整"):
        service.create(context, scope="user", memory_type="preference", content="day84")


def test_grant_mode_rejects_a_missing_proof_before_configuration():
    with pytest.raises(MemoryAccessError, match="授权材料不完整"):
        MemoryAccessContext.for_trusted_caller(
            tenant_id=TENANT,
            actor_id=ACTOR,
            grant_id=UUID("00000000-0000-4000-8000-0000000000c4"),
        )


def test_unknown_mode_is_rejected():
    with pytest.raises(ValueError, match="授权模式"):
        Settings(memory_authorization_mode="silent")


def test_grant_mode_requires_the_java_redeem_configuration():
    with pytest.raises(ValueError, match="Java 兑换配置"):
        Settings(memory_authorization_mode="grant", java_base_url="", agent_internal_token="")
