"""Grant-mode candidate authorization on the isolated Day105 database.

Authorization drafts 006, 007, 009 and 011-bind are not applied there.
Candidate create consumes a candidate-create grant bound to one generated
candidate id. Confirm consumes a separate confirm grant bound to that
candidate id and version. List, get and reject keep their existing actions.
"""

from __future__ import annotations

import secrets
from uuid import UUID, uuid4

import pytest
from grant_candidate_auth import apply_isolated_candidate_confirm_grant
from integration_env import load_integration_env
from psycopg import Connection
from psycopg_pool import ConnectionPool

from app.core.config import Settings
from app.memory.context import MemoryAccessContext
from app.memory.errors import MemoryAccessError, MemoryForbidden, MemoryNotFound
from app.memory.service import MemoryService
from app.persistence.migrate import apply_migrations
from app.persistence.postgres import build_conninfo, memory_transaction


@pytest.fixture(scope="module")
def grant_db():
    env = load_integration_env()
    if not env:
        pytest.skip("未设置 INTEGRATION_ENV_FILE，跳过真实 PostgreSQL 测试")
    if env.get("POSTGRES_DB") != "it_day105" or env.get("POSTGRES_PORT") != "55610":
        pytest.fail("候选 Grant 测试只连接隔离库 it_day105 的 55610 端口")
    settings = Settings(
        postgres_host=env["POSTGRES_HOST"],
        postgres_port=int(env["POSTGRES_PORT"]),
        postgres_db=env["POSTGRES_DB"],
        agent_app_user="agent_app",
        agent_app_password=env["AGENT_APP_PASSWORD"],
        agent_migrator_user="agent_migrator",
        agent_migrator_password=env["AGENT_MIGRATOR_PASSWORD"],
    )
    apply_migrations(settings)
    admin = _conninfo(env, env["POSTGRES_ADMIN_USER"], env["POSTGRES_ADMIN_PASSWORD"])
    apply_isolated_candidate_confirm_grant(admin, env["POSTGRES_DB"], int(env["POSTGRES_PORT"]))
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
    database = type(
        "GrantDatabase",
        (),
        {
            "env": env,
            "settings": settings,
            "pool": pool,
            "admin": admin,
            "authorizer": _conninfo(env, "agent_authorizer", env["AGENT_AUTHORIZER_PASSWORD"]),
        },
    )()
    try:
        yield database
    finally:
        pool.close()


def test_grant_mode_rejects_candidate_access_without_grant_material(grant_db):
    tenant, actor = uuid4(), uuid4()
    grant = MemoryService(grant_db.pool, authorization_mode="grant")
    pending = _seed(grant_db, tenant, actor, "以后优先使用表格")
    bare = MemoryAccessContext.for_trusted_caller(tenant_id=tenant, actor_id=actor)
    with pytest.raises(MemoryAccessError, match="授权材料不完整"):
        grant.list_candidates(bare, scope="user")
    with pytest.raises(MemoryAccessError, match="授权材料不完整"):
        grant.get_candidate(bare, pending.id)
    with pytest.raises(MemoryAccessError, match="授权材料不完整"):
        grant.reject_candidate(bare, candidate_id=pending.id, expected_version=pending.version)
    with pytest.raises(MemoryAccessError, match="授权材料不完整"):
        grant.confirm_candidate(bare, candidate_id=pending.id, expected_version=pending.version)
    with pytest.raises(MemoryAccessError, match="授权材料不完整"):
        grant.store_candidates(
            bare,
            scope="user",
            proposals=(("preference", "新的表格偏好"),),
            source_conversation_id=uuid4(),
        )
    _purge(grant_db, tenant)


def test_grant_list_get_and_reject_stay_with_the_owner(grant_db):
    tenant, actor, other = uuid4(), uuid4(), uuid4()
    grant = MemoryService(grant_db.pool, authorization_mode="grant")
    pending = _seed(grant_db, tenant, actor, "纪要使用条目")
    listed = grant.list_candidates(_grant_ctx(grant_db, tenant, actor, action="memory_list_user", scope="user"), scope="user")
    fetched = grant.get_candidate(
        _grant_ctx(grant_db, tenant, actor, action="memory_get", memory_id=pending.id),
        pending.id,
    )
    with pytest.raises(MemoryNotFound):
        grant.get_candidate(
            _grant_ctx(grant_db, tenant, other, action="memory_get", memory_id=pending.id),
            pending.id,
        )
    rejected = grant.reject_candidate(
        _grant_ctx(
            grant_db,
            tenant,
            actor,
            action="memory_update",
            memory_id=pending.id,
            expected_version=pending.version,
        ),
        candidate_id=pending.id,
        expected_version=pending.version,
    )
    assert [item.content for item in listed] == ["纪要使用条目"]
    assert fetched.id == pending.id
    assert rejected.status == "rejected"
    assert rejected.content == ""
    assert MemoryService(grant_db.pool).list(MemoryAccessContext.for_trusted_caller(tenant_id=tenant, actor_id=actor)) == ()
    _purge(grant_db, tenant)


def test_grant_candidate_does_not_cross_tenants(grant_db):
    tenant_a, tenant_b, actor = uuid4(), uuid4(), uuid4()
    grant = MemoryService(grant_db.pool, authorization_mode="grant")
    pending = _seed(grant_db, tenant_a, actor, "审核意见先列风险", scope="tenant")
    listed = grant.list_candidates(
        _grant_ctx(
            grant_db,
            tenant_b,
            actor,
            action="memory_list_tenant",
            scope="tenant",
            read=True,
        ),
        scope="tenant",
    )
    with pytest.raises(MemoryNotFound):
        grant.get_candidate(
            _grant_ctx(
                grant_db,
                tenant_b,
                actor,
                action="memory_get",
                memory_id=pending.id,
                read=True,
            ),
            pending.id,
        )
    with pytest.raises(MemoryNotFound):
        grant.confirm_candidate(
            _grant_ctx(
                grant_db,
                tenant_b,
                actor,
                action="memory_confirm_tenant",
                scope="tenant",
                memory_id=pending.id,
                expected_version=pending.version,
                write=True,
            ),
            candidate_id=pending.id,
            expected_version=pending.version,
        )
    assert listed == ()
    _purge(grant_db, tenant_a)
    _purge(grant_db, tenant_b)


def test_grant_create_confirm_save_and_recall(grant_db):
    tenant, actor = uuid4(), uuid4()
    grant = MemoryService(grant_db.pool, authorization_mode="grant")
    created = grant.store_candidates(
        _grant_ctx(grant_db, tenant, actor, action="memory_candidate_create_user", scope="user"),
        scope="user",
        proposals=(("preference", "以后优先使用表格"), ("format", "纪要使用条目")),
        source_conversation_id=uuid4(),
    )
    assert len(created) == 1
    pending = created[0]
    assert pending.content == "以后优先使用表格"
    assert pending.status == "pending"
    assert grant.recall(_grant_ctx(grant_db, tenant, actor, action="memory_list_user", scope="user")) == ()
    confirmed = grant.confirm_candidate(
        _grant_ctx(
            grant_db,
            tenant,
            actor,
            action="memory_confirm_user",
            scope="user",
            memory_id=pending.id,
            expected_version=pending.version,
        ),
        candidate_id=pending.id,
        expected_version=pending.version,
    )
    assert confirmed.id == pending.id
    assert confirmed.content == "以后优先使用表格"
    assert confirmed.source == "user_explicit"
    recalled = grant.recall(_grant_ctx(grant_db, tenant, actor, action="memory_list_user", scope="user"))
    assert [item.content for item in recalled] == ["以后优先使用表格"]
    listed = grant.list_candidates(
        _grant_ctx(grant_db, tenant, actor, action="memory_list_user", scope="user"),
        scope="user",
    )
    assert listed == ()
    _purge(grant_db, tenant)


def test_create_grant_cannot_read_or_confirm_other_candidates(grant_db):
    tenant, actor = uuid4(), uuid4()
    grant = MemoryService(grant_db.pool, authorization_mode="grant")
    existing = _seed(grant_db, tenant, actor, "已有候选")
    created = grant.store_candidates(
        _grant_ctx(grant_db, tenant, actor, action="memory_candidate_create_user", scope="user"),
        scope="user",
        proposals=(("preference", "新的表格偏好"),),
        source_conversation_id=uuid4(),
    )
    assert created[0].id != existing.id
    with pytest.raises(MemoryNotFound):
        grant.get_candidate(
            _grant_ctx(grant_db, tenant, actor, action="memory_candidate_create_user", scope="user"),
            existing.id,
        )
    with pytest.raises(MemoryNotFound):
        grant.confirm_candidate(
            _grant_ctx(grant_db, tenant, actor, action="memory_candidate_create_user", scope="user"),
            candidate_id=existing.id,
            expected_version=existing.version,
        )
    with pytest.raises(MemoryNotFound):
        grant.store_candidates(
            _grant_ctx(grant_db, tenant, actor, action="memory_create_user", scope="user"),
            scope="user",
            proposals=(("preference", "正式创建不能写候选"),),
            source_conversation_id=uuid4(),
        )
    remaining = grant.list_candidates(
        _grant_ctx(grant_db, tenant, actor, action="memory_list_user", scope="user"),
        scope="user",
    )
    assert {item.id for item in remaining} == {existing.id, created[0].id}
    _purge(grant_db, tenant)


def test_confirm_rejects_the_wrong_candidate_id(grant_db):
    tenant, actor = uuid4(), uuid4()
    grant = MemoryService(grant_db.pool, authorization_mode="grant")
    pending = _seed(grant_db, tenant, actor, "只确认绑定候选")
    with pytest.raises(MemoryNotFound):
        grant.confirm_candidate(
            _grant_ctx(
                grant_db,
                tenant,
                actor,
                action="memory_confirm_user",
                scope="user",
                memory_id=uuid4(),
                expected_version=pending.version,
            ),
            candidate_id=pending.id,
            expected_version=pending.version,
        )
    listed = grant.list_candidates(
        _grant_ctx(grant_db, tenant, actor, action="memory_list_user", scope="user"),
        scope="user",
    )
    assert [item.id for item in listed] == [pending.id]
    assert MemoryService(grant_db.pool).list(MemoryAccessContext.for_trusted_caller(tenant_id=tenant, actor_id=actor)) == ()
    _purge(grant_db, tenant)


def test_confirm_grant_cannot_be_consumed_twice(grant_db):
    tenant, actor = uuid4(), uuid4()
    grant = MemoryService(grant_db.pool, authorization_mode="grant")
    pending = _seed(grant_db, tenant, actor, "确认授权只消费一次")
    issued = _issue(
        grant_db,
        tenant,
        actor,
        action="memory_confirm_user",
        scope="user",
        read=False,
        write=False,
        memory_id=pending.id,
        expected_version=pending.version,
    )
    context = MemoryAccessContext.for_trusted_caller(
        tenant_id=tenant,
        actor_id=actor,
        request_id=issued["request_id"],
        grant_id=issued["grant_id"],
        caller_proof=issued["proof"],
        action="memory_confirm_user",
        scope="user",
        memory_id=pending.id,
        expected_version=pending.version,
    )
    confirmed = grant.confirm_candidate(context, candidate_id=pending.id, expected_version=pending.version)
    assert confirmed.id == pending.id
    with pytest.raises(MemoryForbidden, match="授权已拒绝"):
        grant.confirm_candidate(context, candidate_id=pending.id, expected_version=pending.version)
    _purge(grant_db, tenant)


def test_confirm_does_not_cross_users(grant_db):
    tenant, owner, other = uuid4(), uuid4(), uuid4()
    grant = MemoryService(grant_db.pool, authorization_mode="grant")
    pending = _seed(grant_db, tenant, owner, "本人偏好")
    with pytest.raises(MemoryNotFound):
        grant.confirm_candidate(
            _grant_ctx(
                grant_db,
                tenant,
                other,
                action="memory_confirm_user",
                scope="user",
                memory_id=pending.id,
                expected_version=pending.version,
            ),
            candidate_id=pending.id,
            expected_version=pending.version,
        )
    listed = grant.list_candidates(
        _grant_ctx(grant_db, tenant, owner, action="memory_list_user", scope="user"),
        scope="user",
    )
    assert [item.id for item in listed] == [pending.id]
    _purge(grant_db, tenant)


def test_forged_guc_cannot_widen_a_consumed_candidate_grant(grant_db):
    tenant, owner, other = uuid4(), uuid4(), uuid4()
    pending = _seed(grant_db, tenant, owner, "本人偏好")
    _seed(grant_db, tenant, other, "别人的偏好")
    issued = _issue(grant_db, tenant, owner, action="memory_list_user", scope="user", read=False, write=False)
    with memory_transaction(
        grant_db.pool,
        tenant_id=str(tenant),
        actor_id=str(owner),
        allow_tenant_read=False,
        allow_tenant_write=False,
    ) as connection:
        connection.execute("select auth.consume_grant(%s, %s)", (issued["grant_id"], issued["proof"]))
        connection.execute("select set_config('app.actor_id', %s, true)", (str(other),))
        connection.execute("select set_config('app.tenant_memory_read', 'on', true)")
        connection.execute("select set_config('app.tenant_memory_write', 'on', true)")
        rows = connection.execute(
            "select content from agent.memory_candidate where status = 'pending' order by content"
        ).fetchall()
    assert [row[0] for row in rows] == ["本人偏好"]
    assert pending.content == "本人偏好"
    _purge(grant_db, tenant)


def _seed(grant_db, tenant: UUID, actor: UUID, content: str, *, scope: str = "user"):
    legacy = MemoryService(grant_db.pool)
    ctx = MemoryAccessContext.for_trusted_caller(
        tenant_id=tenant,
        actor_id=actor,
        allow_tenant_read=scope == "tenant",
        allow_tenant_write=scope == "tenant",
    )
    stored = legacy.store_candidates(
        ctx,
        scope=scope,
        proposals=(("preference" if scope == "user" else "organization_practice", content),),
        source_conversation_id=uuid4(),
    )
    return stored[0]


def _grant_ctx(
    grant_db,
    tenant: UUID,
    actor: UUID,
    *,
    action: str,
    scope: str | None = None,
    memory_id: UUID | None = None,
    expected_version: int | None = None,
    read: bool = False,
    write: bool = False,
) -> MemoryAccessContext:
    issued = _issue(
        grant_db,
        tenant,
        actor,
        action=action,
        scope=scope,
        read=read,
        write=write,
        memory_id=memory_id,
        expected_version=expected_version,
    )
    return MemoryAccessContext.for_trusted_caller(
        tenant_id=tenant,
        actor_id=actor,
        allow_tenant_read=read,
        allow_tenant_write=write,
        request_id=issued["request_id"],
        grant_id=issued["grant_id"],
        caller_proof=issued["proof"],
        action=action,
        scope=scope,
        memory_id=memory_id,
        expected_version=expected_version,
    )


def _issue(
    grant_db,
    tenant: UUID,
    actor: UUID,
    *,
    action: str,
    scope: str | None,
    read: bool,
    write: bool,
    memory_id: UUID | None = None,
    expected_version: int | None = None,
) -> dict[str, object]:
    proof = secrets.token_urlsafe(48)
    request_id = "d105c" + secrets.token_hex(8)
    with Connection.connect(grant_db.authorizer, autocommit=True) as connection:
        expires_at = connection.execute("select clock_timestamp() + interval '2 minutes'").fetchone()[0]
        row = connection.execute(
            """
            select grant_id::text, outcome
            from auth.issue_memory_grant(
                %s, %s, %s, %s, %s, 'memory', %s, %s, %s, %s, %s, %s, %s, %s, %s
            )
            """,
            (
                uuid4(),
                request_id,
                tenant,
                actor,
                action,
                None,
                scope,
                read,
                write,
                None,
                memory_id,
                expected_version,
                expires_at,
                proof,
            ),
        ).fetchone()
    assert row[1] == "issued"
    return {"grant_id": UUID(row[0]), "proof": proof, "request_id": request_id}


def _purge(grant_db, tenant: UUID) -> None:
    settings = grant_db.settings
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
        connection.execute("delete from agent.memory_audit where tenant_id = %s", (tenant,))
        connection.execute("delete from agent.memory_candidate where tenant_id = %s", (tenant,))
        connection.execute("delete from agent.memory_item where tenant_id = %s", (tenant,))
        connection.commit()
    finally:
        connection.close()


def _conninfo(env: dict[str, str], user: str, password: str) -> str:
    return build_conninfo(env["POSTGRES_HOST"], int(env["POSTGRES_PORT"]), env["POSTGRES_DB"], user, password)
