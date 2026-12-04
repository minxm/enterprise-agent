"""Lifecycle of auth.transaction_context on the Day107 throwaway database.

Cleanup runs as agent_auth_context_owner. agent_app, agent_authorizer,
agent_migrator and business_app cannot execute it. The database is it_day107.
This module does not open day83_auth_shadow, it_day105, production PostgreSQL,
or any Redis.
"""

from __future__ import annotations

import json
import secrets
import threading
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from integration_env import load_integration_env
from psycopg import Connection
from psycopg_pool import ConnectionPool

from app.core.config import Settings
from app.memory.context import MemoryAccessContext
from app.memory.service import MemoryService
from app.persistence.authorization_transaction import release_authorization_failure
from app.persistence.migrate import apply_migrations
from app.persistence.postgres import build_conninfo

EVIDENCE: dict[str, object] = {}
TENANT = UUID("11111111-1111-4111-8111-111111111107")
ACTOR = UUID("22222222-2222-4222-8222-222222222107")


@pytest.fixture(scope="module")
def db():
    env = load_integration_env()
    if not env:
        pytest.skip("未设置 INTEGRATION_ENV_FILE，跳过真实 PostgreSQL 测试")
    if env.get("POSTGRES_DB") != "it_day107" or env.get("POSTGRES_PORT") != "55620":
        pytest.fail("Day107 测试只连接隔离库 it_day107 的 55620 端口")
    if env.get("REDIS_PASSWORD") or env.get("REDIS_PORT") in {"6379", "56390"}:
        pytest.fail("Day107 清理测试不连接 Redis")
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
    admin_info = build_conninfo(env["POSTGRES_HOST"], 55620, "it_day107", env["POSTGRES_ADMIN_USER"], env["POSTGRES_ADMIN_PASSWORD"])
    with Connection.connect(admin_info, autocommit=True) as probe:
        identity = probe.execute("select current_database(), system_identifier::text from pg_control_system()").fetchone()
        ready = probe.execute("select pg_get_functiondef('auth.cleanup_finished_contexts()'::regprocedure)").fetchone()[0]
        if "LIMIT 500" not in ready or "statement_timeout" not in ready:
            pytest.fail("隔离库上的清理函数不是 Day107 版本")
        EVIDENCE["database"] = identity[0]
        EVIDENCE["system_identifier"] = identity[1]
        EVIDENCE["client_port"] = probe.info.port
    pool = ConnectionPool(
        build_conninfo(env["POSTGRES_HOST"], 55620, "it_day107", "agent_app", env["AGENT_APP_PASSWORD"]),
        min_size=2,
        max_size=2,
        timeout=15,
        open=True,
        reset=release_authorization_failure,
        kwargs={"application_name": "day107-cleanup", "options": "-c search_path=agent -c statement_timeout=10000"},
    )
    try:
        yield {
            "env": env,
            "admin": admin_info,
            "app": build_conninfo(env["POSTGRES_HOST"], 55620, "it_day107", "agent_app", env["AGENT_APP_PASSWORD"]),
            "authorizer": build_conninfo(env["POSTGRES_HOST"], 55620, "it_day107", "agent_authorizer", env["AGENT_AUTHORIZER_PASSWORD"]),
            "business": build_conninfo(env["POSTGRES_HOST"], 55620, "it_day107", "business_app", env["BUSINESS_APP_PASSWORD"]),
            "migrator": build_conninfo(env["POSTGRES_HOST"], 55620, "it_day107", "agent_migrator", env["AGENT_MIGRATOR_PASSWORD"]),
            "pool": pool,
        }
    finally:
        pool.close()
        path = Path(__file__).resolve().parent / "_integration" / "day107_evidence.json"
        path.write_text(json.dumps(EVIDENCE, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def test_login_roles_cannot_execute_cleanup(db):
    for key in ("app", "authorizer", "business", "migrator"):
        with Connection.connect(db[key], autocommit=True) as connection:
            with pytest.raises(psycopg.Error) as caught:
                connection.execute("select auth.cleanup_finished_contexts()")
        assert caught.value.sqlstate == "42501"
    EVIDENCE["denied_sqlstate"] = "42501"


def test_active_context_is_kept_and_finished_contexts_are_removed(db):
    issued = _issue(db)
    held = threading.Event()
    release = threading.Event()
    box: dict[str, object] = {}

    def hold() -> None:
        with Connection.connect(db["app"], autocommit=False) as connection:
            connection.execute("select auth.consume_grant(%s, %s)", (issued["grant_id"], issued["proof"]))
            box["during"] = connection.execute("select count(*) from auth.current_context()").fetchone()[0]
            box["xact"] = connection.execute("select pg_current_xact_id()::text").fetchone()[0]
            held.set()
            release.wait(20)
            box["after_cleanup"] = connection.execute("select count(*) from auth.current_context()").fetchone()[0]
            connection.commit()

    worker = threading.Thread(target=hold)
    worker.start()
    assert held.wait(15)
    removed_while_open = _cleanup(db)
    visible_to_others = _count_xact(db, str(box["xact"]))
    release.set()
    worker.join(15)
    assert box["during"] == 1
    assert box["after_cleanup"] == 1
    assert visible_to_others == 0
    assert _grant_status(db, issued["grant_id"]) == "consumed"
    removed_after_commit = _cleanup(db)
    assert removed_after_commit >= 1
    assert _count_xact(db, str(box["xact"])) == 0
    assert _grant_status(db, issued["grant_id"]) == "consumed"
    again = _cleanup(db)
    assert again == 0
    EVIDENCE["active"] = {
        "removed_while_open": removed_while_open,
        "removed_after_commit": removed_after_commit,
        "repeat": again,
        "status": "consumed",
    }


def test_rolled_back_context_leaves_nothing_to_clean(db):
    issued = _issue(db)
    with Connection.connect(db["app"], autocommit=False) as connection:
        connection.execute("select auth.consume_grant(%s, %s)", (issued["grant_id"], issued["proof"]))
        assert connection.execute("select count(*) from auth.current_context()").fetchone()[0] == 1
        connection.rollback()
    assert _grant_status(db, issued["grant_id"]) == "issued"
    assert _context_count(db, issued["grant_id"]) == 0
    assert _cleanup(db) == 0
    assert _grant_status(db, issued["grant_id"]) == "issued"
    EVIDENCE["rollback"] = {"status": "issued", "contexts": 0}


def test_batch_is_limited_and_a_concurrent_grant_survives(db):
    before_grants = _status_counts(db)
    _insert_finished_rows(db, 600)
    concurrent = _issue(db)
    held = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with Connection.connect(db["app"], autocommit=False) as connection:
            connection.execute("select auth.consume_grant(%s, %s)", (concurrent["grant_id"], concurrent["proof"]))
            held.set()
            assert release.wait(20)
            connection.commit()

    worker = threading.Thread(target=hold)
    worker.start()
    assert held.wait(15)
    first = _cleanup(db)
    release.set()
    worker.join(15)
    second = _cleanup(db)
    third = _cleanup(db)
    assert (first, second, third) == (500, 101, 0)
    assert _grant_status(db, concurrent["grant_id"]) == "consumed"
    after_grants = _status_counts(db)
    assert after_grants.get("consumed", 0) == before_grants.get("consumed", 0) + 1
    assert after_grants.get("issued", 0) == before_grants.get("issued", 0)
    EVIDENCE["batch"] = {"first": first, "second": second, "third": third, "concurrent_status": "consumed"}


def test_cleanup_preserves_memory_and_a_reused_pool_has_no_old_context(db):
    tenant, actor = uuid4(), uuid4()
    issued_create = _issue(db, tenant=tenant, actor=actor, action="memory_create_user", scope="user", read=False, write=False)
    service = MemoryService(db["pool"], authorization_mode="grant")
    created = service.create(
        _access(tenant, actor, issued_create, action="memory_create_user", scope="user"),
        scope="user",
        memory_type="preference",
        content="清理不得改动这条记忆",
    )
    before = _memory_counts(db, tenant)
    issued = _issue(db, tenant=tenant, actor=actor, action="memory_list_user", scope="user", read=False, write=False)
    with db["pool"].connection() as connection:
        connection.execute("select auth.consume_grant(%s, %s)", (issued["grant_id"], issued["proof"]))
        xact = connection.execute("select pg_current_xact_id()::text").fetchone()[0]
        connection.commit()
    assert _cleanup(db) >= 1
    with db["pool"].connection() as connection:
        connection.execute("begin")
        visible = connection.execute("select count(*) from auth.current_context()").fetchone()[0]
        connection.rollback()
    leftover = _count_xact(db, xact)
    after = _memory_counts(db, tenant)
    assert visible == 0
    assert leftover == 0
    assert after == before
    assert created.content == "清理不得改动这条记忆"
    assert _grant_status(db, issued["grant_id"]) == "consumed"
    assert _grant_status(db, issued_create["grant_id"]) == "consumed"
    EVIDENCE["memory"] = {"before": before, "after": after, "pool_context": visible}


def _cleanup(db) -> int:
    with Connection.connect(db["admin"], autocommit=True) as admin:
        admin.execute("set role agent_auth_context_owner")
        count = int(admin.execute("select auth.cleanup_finished_contexts()").fetchone()[0])
        admin.execute("reset role")
    return count


def _issue(db, *, tenant=TENANT, actor=ACTOR, action="memory_list_visible", scope=None, read=True, write=False):
    proof = secrets.token_urlsafe(48)
    request_id = "d107" + secrets.token_hex(8)
    with Connection.connect(db["authorizer"], autocommit=True) as connection:
        expires_at = connection.execute("select clock_timestamp() + interval '2 minutes'").fetchone()[0]
        row = connection.execute(
            """
            select grant_id::text, outcome
            from auth.issue_memory_grant(
                %s, %s, %s, %s, %s, 'memory', %s, %s, %s, %s, %s, %s, %s, %s, %s
            )
            """,
            (uuid4(), request_id, tenant, actor, action, None, scope, read, write, None, None, None, expires_at, proof),
        ).fetchone()
    assert row[1] == "issued"
    return {"grant_id": row[0], "proof": proof, "request_id": request_id}


def _grant_status(db, grant_id: str) -> str:
    with Connection.connect(db["admin"], autocommit=True) as admin:
        return admin.execute(
            "select status from auth.authorization_request where grant_id = %s", (grant_id,)
        ).fetchone()[0]


def _context_count(db, grant_id: str) -> int:
    with Connection.connect(db["admin"], autocommit=True) as admin:
        return int(admin.execute(
            "select count(*) from auth.transaction_context where grant_id = %s", (grant_id,)
        ).fetchone()[0])


def _count_xact(db, xact: str) -> int:
    with Connection.connect(db["admin"], autocommit=True) as admin:
        return int(admin.execute(
            "select count(*) from auth.transaction_context where xact_id = %s::xid8", (xact,)
        ).fetchone()[0])


def _status_counts(db) -> dict[str, int]:
    with Connection.connect(db["admin"], autocommit=True) as admin:
        rows = admin.execute("select status, count(*) from auth.authorization_request group by status").fetchall()
    return {status: int(count) for status, count in rows}


def _memory_counts(db, tenant) -> tuple[int, int]:
    with Connection.connect(db["admin"], autocommit=True) as admin:
        row = admin.execute(
            """
            select
                (select count(*) from agent.memory_item where tenant_id = %s),
                (select count(*) from agent.memory_audit where tenant_id = %s)
            """,
            (tenant, tenant),
        ).fetchone()
    return int(row[0]), int(row[1])


def _insert_finished_rows(db, count: int) -> None:
    with Connection.connect(db["admin"], autocommit=True) as admin:
        finished = [
            admin.execute("select pg_current_xact_id()::text").fetchone()[0]
            for _ in range(count)
        ]
        oldest = admin.execute("select pg_snapshot_xmin(pg_current_snapshot())::text").fetchone()[0]
        if any(int(xact) >= int(oldest) for xact in finished):
            raise AssertionError("构造的历史事务号仍被快照视为活跃")
        admin.execute("set role agent_auth_context_owner")
        admin.execute(
            """
            insert into auth.transaction_context (
                xact_id, grant_id, tenant_id, actor_id, action, resource_type,
                allow_tenant_read, allow_tenant_write, consumed_at
            )
            select xact::xid8, gen_random_uuid(), %s, %s, 'memory_list_visible', 'memory',
                   true, false, clock_timestamp()
            from unnest(%s::text[]) as finished(xact)
            """,
            (TENANT, ACTOR, finished),
        )
        admin.execute("reset role")


def _access(tenant, actor, issued, *, action, scope):
    return MemoryAccessContext.for_trusted_caller(
        tenant_id=tenant,
        actor_id=actor,
        allow_tenant_read=False,
        allow_tenant_write=False,
        request_id=issued["request_id"],
        grant_id=UUID(issued["grant_id"]),
        caller_proof=issued["proof"],
        action=action,
        scope=scope,
    )
