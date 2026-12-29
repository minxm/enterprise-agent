from uuid import UUID, uuid4

from integration_env import load_integration_env
import pytest
from psycopg import Connection, OperationalError
from psycopg_pool import ConnectionPool

from app.core.config import Settings
from app.memory.context import MemoryAccessContext
from app.memory.errors import MemoryNotFound, MemoryValidationError
from app.memory.service import MemoryService
from app.persistence.migrate import apply_migrations
from app.persistence.postgres import build_conninfo


def test_pending_candidate_is_not_recalled_until_confirmed(memory_db):
    tenant_id, actor_id = uuid4(), uuid4()
    other_id = uuid4()
    service = MemoryService(memory_db.pool)
    owner = _context(tenant_id, actor_id)
    other = _context(tenant_id, other_id)
    conversation_id = uuid4()
    try:
        pending = service.store_candidates(
            owner,
            scope="user",
            proposals=(("preference", "以后优先使用表格"),),
            source_conversation_id=conversation_id,
        )
        assert len(pending) == 1
        assert service.recall(owner) == ()
        assert service.list_candidates(other) == ()
        with pytest.raises(MemoryNotFound):
            service.get_candidate(other, pending[0].id)

        confirmed = service.confirm_candidate(
            owner,
            candidate_id=pending[0].id,
            expected_version=pending[0].version,
            content="以后优先使用表格，并附上来源",
        )
        recalled = service.recall(owner)
        closed = service.get_candidate(owner, pending[0].id)

        assert confirmed.source == "user_explicit"
        assert confirmed.content == "以后优先使用表格，并附上来源"
        assert [item.content for item in recalled] == [confirmed.content]
        assert closed.status == "confirmed"
        assert closed.content == ""
        assert service.list_candidates(owner) == ()
    finally:
        _purge(memory_db, tenant_id)


def test_rejected_candidate_is_not_written_or_recalled(memory_db):
    tenant_id, actor_id = uuid4(), uuid4()
    service = MemoryService(memory_db.pool)
    owner = _context(tenant_id, actor_id)
    try:
        pending = service.store_candidates(
            owner,
            scope="user",
            proposals=(("format", "纪要使用条目"),),
            source_conversation_id=uuid4(),
        )
        rejected = service.reject_candidate(
            owner,
            candidate_id=pending[0].id,
            expected_version=pending[0].version,
        )

        assert rejected.status == "rejected"
        assert rejected.content == ""
        assert service.list(owner, scope="user") == ()
        assert service.recall(owner) == ()
    finally:
        _purge(memory_db, tenant_id)


def test_tenant_candidate_stays_inside_the_tenant(memory_db):
    tenant_a, tenant_b, actor = uuid4(), uuid4(), uuid4()
    service = MemoryService(memory_db.pool)
    writer = _context(tenant_a, actor, allow_tenant_read=True, allow_tenant_write=True)
    outsider = _context(tenant_b, actor, allow_tenant_read=True, allow_tenant_write=True)
    try:
        pending = service.store_candidates(
            writer,
            scope="tenant",
            proposals=(("organization_practice", "审核意见先列风险"),),
            source_conversation_id=uuid4(),
        )
        assert service.list_candidates(outsider, scope="tenant") == ()
        with pytest.raises(MemoryNotFound):
            service.get_candidate(outsider, pending[0].id)
        service.confirm_candidate(
            writer,
            candidate_id=pending[0].id,
            expected_version=pending[0].version,
        )
        assert service.recall(outsider) == ()
        assert [item.content for item in service.recall(writer)] == ["审核意见先列风险"]
    finally:
        _purge(memory_db, tenant_a)
        _purge(memory_db, tenant_b)


def test_duplicate_candidate_and_confirmed_memory_are_not_stored_twice(memory_db):
    tenant_id, actor_id = uuid4(), uuid4()
    service = MemoryService(memory_db.pool)
    owner = _context(tenant_id, actor_id)
    try:
        first = service.store_candidates(
            owner,
            scope="user",
            proposals=(("preference", "以后优先使用表格"),),
            source_conversation_id=uuid4(),
        )
        second = service.store_candidates(
            owner,
            scope="user",
            proposals=(("preference", "以后优先使用表格"),),
            source_conversation_id=uuid4(),
        )
        assert len(first) == 1
        assert second == ()
        confirmed = service.confirm_candidate(
            owner,
            candidate_id=first[0].id,
            expected_version=first[0].version,
        )
        again = service.store_candidates(
            owner,
            scope="user",
            proposals=(("preference", "以后优先使用表格"),),
            source_conversation_id=uuid4(),
        )
        pending = service.store_candidates(
            owner,
            scope="user",
            proposals=(("format", "纪要使用条目"),),
            source_conversation_id=uuid4(),
        )
        with pytest.raises(MemoryValidationError, match="相同记忆已经保存"):
            service.confirm_candidate(
                owner,
                candidate_id=pending[0].id,
                expected_version=pending[0].version,
                content=confirmed.content,
            )
        assert again == ()
        assert [item.content for item in service.list(owner, scope="user")] == [confirmed.content]
        assert [item.content for item in service.list_candidates(owner)] == ["纪要使用条目"]
    finally:
        _purge(memory_db, tenant_id)


def test_other_user_cannot_confirm_or_reject_a_personal_candidate(memory_db):
    tenant_id, actor_id, other_id = uuid4(), uuid4(), uuid4()
    service = MemoryService(memory_db.pool)
    owner = _context(tenant_id, actor_id)
    other = _context(tenant_id, other_id)
    try:
        pending = service.store_candidates(
            owner,
            scope="user",
            proposals=(("work_scope", "只处理本人合同"),),
            source_conversation_id=uuid4(),
        )
        with pytest.raises(MemoryNotFound):
            service.confirm_candidate(
                other,
                candidate_id=pending[0].id,
                expected_version=pending[0].version,
            )
        with pytest.raises(MemoryNotFound):
            service.reject_candidate(
                other,
                candidate_id=pending[0].id,
                expected_version=pending[0].version,
            )
        assert service.list(owner, scope="user") == ()
        assert service.list_candidates(owner)[0].status == "pending"
    finally:
        _purge(memory_db, tenant_id)


@pytest.fixture(scope="module")
def memory_db():
    env = load_integration_env()
    if not env.get("AGENT_APP_PASSWORD") or not env.get("AGENT_MIGRATOR_PASSWORD") or not env.get("POSTGRES_DB"):
        pytest.skip("未提供隔离集成环境，跳过真实数据库测试")
    settings = Settings(
        postgres_host=env.get("POSTGRES_HOST", "127.0.0.1"),
        postgres_port=int(env.get("POSTGRES_PORT", "5432")),
        postgres_db=env["POSTGRES_DB"],
        agent_app_user="agent_app",
        agent_app_password=env["AGENT_APP_PASSWORD"],
        agent_migrator_user="agent_migrator",
        agent_migrator_password=env["AGENT_MIGRATOR_PASSWORD"],
    )
    try:
        apply_migrations(settings)
    except OperationalError as exc:
        pytest.skip(f"PostgreSQL 不可用，跳过真实数据库测试: {exc.__class__.__name__}")
    pool = ConnectionPool(
        build_conninfo(
            settings.postgres_host,
            settings.postgres_port,
            settings.postgres_db,
            settings.agent_app_user,
            settings.agent_app_password,
        ),
        min_size=1,
        max_size=2,
        timeout=10,
        kwargs={"options": "-c search_path=agent"},
        open=True,
    )
    try:
        yield type("MemoryDatabase", (), {"pool": pool, "env": env, "settings": settings})()
    finally:
        pool.close()


def _context(
    tenant_id: UUID,
    actor_id: UUID,
    *,
    allow_tenant_read: bool = False,
    allow_tenant_write: bool = False,
) -> MemoryAccessContext:
    return MemoryAccessContext.for_trusted_caller(
        tenant_id=tenant_id,
        actor_id=actor_id,
        allow_tenant_read=allow_tenant_read,
        allow_tenant_write=allow_tenant_write,
        request_id="memory-v2",
    )


def _purge(memory_db, tenant_id: UUID) -> None:
    settings = memory_db.settings
    connection = Connection.connect(
        build_conninfo(
            settings.postgres_host,
            settings.postgres_port,
            settings.postgres_db,
            settings.agent_migrator_user,
            settings.agent_migrator_password,
        ),
        options="-c search_path=agent",
    )
    try:
        connection.execute("delete from agent.memory_audit where tenant_id = %s", (tenant_id,))
        connection.execute("delete from agent.memory_candidate where tenant_id = %s", (tenant_id,))
        connection.execute("delete from agent.memory_item where tenant_id = %s", (tenant_id,))
        connection.commit()
    finally:
        connection.close()
