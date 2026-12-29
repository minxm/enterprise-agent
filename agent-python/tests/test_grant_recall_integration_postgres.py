"""Grant consume and Memory Recall on one PostgreSQL transaction.

Issuance uses ``auth.issue_memory_grant`` as ``agent_authorizer``, the same
function and role ``AuthorizationGrantWriter`` calls, and commits before
recall. Python then runs ``MemoryService.recall`` in grant mode:
``memory_transaction`` sets the transaction-local GUCs, ``auth.consume_grant``
runs, and the recall SELECT uses that same connection. Memory row visibility
still comes from the agent-schema GUC policies in ``migrations/005_memory.sql``.
Authorization drafts 006, 007 and 009 are not applied.

The Day99 lost-response path needs the Java, Python and Redis processes. It is
not reimplemented here.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from integration_env import load_integration_env
from psycopg import Connection
from psycopg_pool import ConnectionPool

from app.core.config import Settings
from app.memory.context import MemoryAccessContext
from app.memory.errors import MemoryAccessError, MemoryForbidden
from app.memory.service import MemoryService
from app.persistence.authorization_transaction import (
    FailClosedConnection,
    authorization_failure,
    release_authorization_failure,
)
from app.persistence.migrate import apply_migrations
from app.persistence.postgres import build_conninfo

EVIDENCE: dict[str, object] = {
    "day99_shadow": {
        "executed": False,
        "configured_wait_seconds": 20,
        "required_wait_seconds": 39,
        "reason": (
            "run_day99_grant_loss.py 固定 KNOWLEDGE_QA_WORKER_JOIN_SECONDS=20，"
            "在 Embedding 2s、Chat 2s、SQL 预算 10s 下所需等待是 39s，启动会被拒绝。"
            "脚本会连接 day83_auth_shadow，因此本次不启动它，也不用纯数据库测试冒充该场景。"
        ),
    }
}
_EVENTS: list[dict[str, object]] = []
_EVENTS_LOCK = threading.Lock()
_KNOWN_IDENTIFIERS = {
    "7706444388902686758",
    "7712685834394865702",
    "7713836660027031590",
}
_MAIN_OPTIONS = (
    "-c search_path=agent -c statement_timeout=10000 -c lock_timeout=3000 "
    "-c idle_in_transaction_session_timeout=10000"
)
_FAULT_OPTIONS = (
    "-c search_path=agent -c statement_timeout=2500 -c lock_timeout=8000 "
    "-c idle_in_transaction_session_timeout=15000"
)


class RecordingConnection(FailClosedConnection):
    """Record pid and xact around the real consume and recall statements."""

    def execute(self, query, params=None, **kwargs):
        if getattr(self, "_tracing", False):
            if params is None:
                return super().execute(query, **kwargs)
            return super().execute(query, params, **kwargs)
        kind = _statement_kind(query)
        meta = None
        if kind is not None:
            self._tracing = True
            try:
                meta = super().execute(
                    "select pg_backend_pid(), pg_current_xact_id()::text, pg_current_xact_id()::xid::text"
                ).fetchone()
            finally:
                self._tracing = False
        try:
            if params is None:
                result = super().execute(query, **kwargs)
            else:
                result = super().execute(query, params, **kwargs)
        except psycopg.Error as exc:
            if kind is not None and meta is not None:
                _remember(kind, meta, "failed", exc.sqlstate, params)
            raise
        if kind is not None and meta is not None:
            _remember(kind, meta, "ok", None, params)
        return result


def _statement_kind(query: object) -> str | None:
    text = query.decode("utf-8", "replace") if isinstance(query, bytes) else str(query)
    folded = " ".join(text.lower().split())
    if "auth.consume_grant" in folded:
        return "consume"
    if folded.startswith("select") and "from agent.memory_item" in folded:
        return "recall"
    return None


def _remember(kind: str, meta: tuple[object, ...], status: str, sqlstate: str | None, params: object) -> None:
    grant_id = None
    if kind == "consume" and isinstance(params, tuple) and params:
        grant_id = str(params[0])
    with _EVENTS_LOCK:
        _EVENTS.append(
            {
                "kind": kind,
                "status": status,
                "sqlstate": sqlstate,
                "pid": int(meta[0]),
                "xact": str(meta[1]),
                "xid": str(meta[2]),
                "grant_id": grant_id,
            }
        )


def _since(start: int) -> list[dict[str, object]]:
    with _EVENTS_LOCK:
        return list(_EVENTS[start:])


@pytest.fixture(scope="module")
def grant_db():
    env = load_integration_env()
    if not env:
        pytest.skip("未设置 INTEGRATION_ENV_FILE，跳过真实 PostgreSQL 测试")
    if env.get("POSTGRES_HOST") not in {"127.0.0.1", "localhost"}:
        pytest.fail("Day105 只连接回环地址")
    if env.get("POSTGRES_DB") != "it_day105" or env.get("POSTGRES_PORT") != "55610":
        pytest.fail("Day105 测试只连接隔离库 it_day105 的 55610 端口")
    if not env.get("AGENT_AUTHORIZER_PASSWORD"):
        pytest.fail("隔离环境没有 agent_authorizer 口令")
    settings = _settings(env)
    try:
        apply_migrations(settings)
    except psycopg.OperationalError as exc:
        pytest.fail(f"隔离库连接失败: {exc.__class__.__name__}")
    admin = _conninfo(env, env["POSTGRES_ADMIN_USER"], env["POSTGRES_ADMIN_PASSWORD"])
    from grant_candidate_auth import apply_isolated_candidate_confirm_grant

    apply_isolated_candidate_confirm_grant(admin, env["POSTGRES_DB"], int(env["POSTGRES_PORT"]))
    with Connection.connect(admin, autocommit=True, application_name="day105-grant-admin") as probe:
        ready = probe.execute("select to_regprocedure('auth.consume_grant(uuid,text)') is not null").fetchone()
        if not ready or ready[0] is not True:
            pytest.fail("隔离库没有 auth.consume_grant。先运行 run_day105_grant_integration_env.py up，不能手写替代表")
    pool = _pool(env, name="day105-grant-it", options=_MAIN_OPTIONS, max_size=2)
    fault_pool = _pool(env, name="day105-grant-fault", options=_FAULT_OPTIONS, max_size=1)
    database = SimpleDatabase(env, settings, admin, pool, fault_pool)
    try:
        yield database
    finally:
        idle = 0
        try:
            with Connection.connect(admin, autocommit=True, application_name="day105-grant-admin") as probe:
                idle = int(
                    probe.execute(
                        """
                        select count(*) from pg_stat_activity
                        where datname = current_database()
                          and application_name like 'day105%'
                          and state = 'idle in transaction'
                        """
                    ).fetchone()[0]
                )
        finally:
            EVIDENCE["idle_in_transaction_backends"] = idle
            fault_pool.close()
            pool.close()
            path = Path(__file__).resolve().parent / "_integration" / "day105_evidence.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(EVIDENCE, ensure_ascii=False, indent=2), encoding="utf-8")
        assert idle == 0


class SimpleDatabase:
    def __init__(self, env, settings, admin_conninfo, pool, fault_pool) -> None:
        self.env = env
        self.settings = settings
        self.admin_conninfo = admin_conninfo
        self.authorizer_conninfo = _conninfo(env, "agent_authorizer", env["AGENT_AUTHORIZER_PASSWORD"])
        self.pool = pool
        self.fault_pool = fault_pool


def test_auth_schema_is_phase1_and_memory_rls_stays_on_guc(grant_db):
    with _admin(grant_db) as admin:
        row = admin.execute(
            """
            select current_database(),
                   (select system_identifier::text from pg_control_system()),
                   (select pg_get_userbyid(nspowner) from pg_namespace where nspname = 'auth'),
                   (select rolname from pg_proc p
                        join pg_namespace n on n.oid = p.pronamespace
                        join pg_roles r on r.oid = p.proowner
                    where n.nspname = 'auth' and p.proname = 'consume_grant'),
                   (select p.prosecdef from pg_proc p
                        join pg_namespace n on n.oid = p.pronamespace
                    where n.nspname = 'auth' and p.proname = 'consume_grant'),
                   current_user
            """
        ).fetchone()
        policies = admin.execute(
            """
            select policy.polname,
                   coalesce(pg_get_expr(policy.polqual, policy.polrelid), '')
            from pg_policy policy
            join pg_class relation on relation.oid = policy.polrelid
            join pg_namespace namespace on namespace.oid = relation.relnamespace
            where namespace.nspname = 'agent' and relation.relname = 'memory_item'
            """
        ).fetchall()
        auth_policies = admin.execute(
            """
            select count(*)
            from pg_policy policy
            join pg_class relation on relation.oid = policy.polrelid
            join pg_namespace namespace on namespace.oid = relation.relnamespace
            where namespace.nspname = 'agent'
              and relation.relname in ('memory_item', 'memory_audit')
              and (
                    coalesce(pg_get_expr(policy.polqual, policy.polrelid), '')
                    || coalesce(pg_get_expr(policy.polwithcheck, policy.polrelid), '')
                  ) ilike '%auth.current_context%'
            """
        ).fetchone()
        candidate_context = admin.execute(
            """
            select count(*)
            from pg_policy policy
            join pg_class relation on relation.oid = policy.polrelid
            join pg_namespace namespace on namespace.oid = relation.relnamespace
            where namespace.nspname = 'agent'
              and relation.relname = 'memory_candidate'
              and policy.polname = 'memory_candidate_context_select'
            """
        ).fetchone()
    assert row[0] == "it_day105"
    assert row[1] not in _KNOWN_IDENTIFIERS
    assert row[2] == "agent_auth_owner"
    assert row[3] == "agent_auth_context_owner"
    assert row[4] is True
    assert row[5] == grant_db.env["POSTGRES_ADMIN_USER"]
    expressions = " ".join(expression for _, expression in policies)
    names = {name for name, _ in policies}
    assert {
        "memory_item_user",
        "memory_item_tenant_read",
        "memory_item_tenant_insert",
        "memory_item_tenant_update",
        "memory_item_maintainer",
    } <= names
    assert "app.tenant_id" in expressions
    assert "auth.current_context" not in expressions
    assert auth_policies[0] == 0
    assert candidate_context[0] == 1
    EVIDENCE["schema"] = {
        "database": row[0],
        "system_identifier": row[1],
        "auth_owner": row[2],
        "consume_owner": row[3],
        "consume_security_definer": True,
        "client_port": 55610,
        "memory_policies_reference_auth_context": 0,
        "applied_auth_scripts": ["001", "002", "003", "004", "005", "010", "013"],
        "not_applied_auth_scripts": ["006", "007", "009", "011"],
    }


def test_consume_and_recall_commit_on_one_transaction(grant_db):
    tenant, actor = uuid4(), uuid4()
    content = "验收时优先使用表格"
    service = MemoryService(grant_db.pool, authorization_mode="grant")
    with _authorizer(grant_db) as authorizer, _admin(grant_db) as admin:
        _seed_user_memory(service, authorizer, tenant, actor, content)
        issued = _issue(authorizer, tenant, actor, action="memory_list_user", scope="user", read=False, write=False)
        before_rows = _tenant_rows(admin, tenant)
        start = len(_EVENTS)
        snippets = service.recall(_recall_context(tenant, actor, issued))
        events = _since(start)
        state = _grant_state(admin, issued["grant_id"])
    consume = _one(events, "consume", "ok")
    recall = _one(events, "recall", "ok")
    assert consume["pid"] == recall["pid"]
    assert consume["xact"] == recall["xact"]
    assert consume["xid"] == recall["xid"]
    assert state["status"] == "consumed"
    assert state["grant_rows"] == 0
    assert state["contexts"] == 1
    assert state["xact_id"] == consume["xact"]
    assert [item.content for item in snippets] == [content]
    assert before_rows == (1, 1)
    assert _tenant_rows_of(grant_db, tenant) == (1, 1)
    _assert_reusable(grant_db.pool)
    EVIDENCE["commit"] = {
        "pid": consume["pid"],
        "xact": consume["xact"],
        "xid": consume["xid"],
        "recall_pid": recall["pid"],
        "recall_xact": recall["xact"],
        "stored_context_xact": state["xact_id"],
        "same_connection": True,
        "same_xact": True,
        "grant_status": state["status"],
        "grant_rows": state["grant_rows"],
        "context_rows": state["contexts"],
        "memory_rows": 1,
        "audit_rows": 1,
    }


def test_recall_sql_failure_rolls_the_grant_back(grant_db):
    tenant, actor = uuid4(), uuid4()
    content = "回滚后仍保留这条表格偏好"
    service = MemoryService(grant_db.fault_pool, authorization_mode="grant")
    with _authorizer(grant_db) as authorizer, _admin(grant_db) as admin:
        created = _seed_user_memory(service, authorizer, tenant, actor, content)
        issued = _issue(authorizer, tenant, actor, action="memory_list_user", scope="user", read=False, write=False)
        before = _grant_state(admin, issued["grant_id"])
        before_rows = _tenant_rows(admin, tenant)
        ready, release, errors = _hold_memory_lock(grant_db.admin_conninfo)
        found: list[dict[str, object]] = []
        stop = threading.Event()
        watcher = threading.Thread(target=_watch_blocked_recall, args=(grant_db.admin_conninfo, found, stop))
        start = len(_EVENTS)
        try:
            assert ready.wait(10), errors
            watcher.start()
            with pytest.raises(psycopg.Error) as raised:
                service.recall(_recall_context(tenant, actor, issued))
        finally:
            stop.set()
            release.set()
            if watcher.is_alive() or watcher.ident is not None:
                watcher.join(5)
        events = _since(start)
        after = _grant_state(admin, issued["grant_id"])
        body = admin.execute(
            "select content, status, version from agent.memory_item where id = %s",
            (created.id,),
        ).fetchone()
    consume = _one(events, "consume", "ok")
    recall = _one(events, "recall", "failed")
    with _admin(grant_db) as admin:
        leftover = admin.execute(
            "select count(*) from auth.transaction_context where xact_id = %s::xid8",
            (consume["xact"],),
        ).fetchone()
    assert raised.value.sqlstate in {"57014", "55P03"}
    assert recall["sqlstate"] == raised.value.sqlstate
    assert consume["pid"] == recall["pid"]
    assert consume["xact"] == recall["xact"]
    assert found, "没有观察到正在等待锁的 recall 语句"
    assert int(found[0]["pid"]) == consume["pid"]
    assert int(str(found[0]["xid"])) == int(consume["xid"])
    assert before == {"status": "issued", "grant_rows": 1, "contexts": 0, "xact_id": None}
    assert after == before
    assert int(leftover[0]) == 0
    assert before_rows == (1, 1)
    assert _tenant_rows_of(grant_db, tenant) == before_rows
    assert body == (content, "active", 1)
    replacement = _issue_with(grant_db, tenant, actor, action="memory_list_user", scope="user", read=False, write=False)
    again = service.recall(_recall_context(tenant, actor, replacement))
    assert [item.content for item in again] == [content]
    _assert_reusable(grant_db.fault_pool)
    EVIDENCE["rollback"] = {
        "pid": consume["pid"],
        "xact": consume["xact"],
        "xid": consume["xid"],
        "recall_sqlstate": recall["sqlstate"],
        "blocked_pid": found[0]["pid"],
        "blocked_xid": found[0]["xid"],
        "blocked_wait": found[0]["wait"],
        "grant_status_after": after["status"],
        "grant_rows_after": after["grant_rows"],
        "context_rows_after": after["contexts"],
        "context_rows_for_xact": 0,
        "memory_rows": before_rows[0],
        "audit_rows": before_rows[1],
        "next_request_recalled": True,
    }


def test_missing_grant_changes_nothing(grant_db):
    tenant, actor = uuid4(), uuid4()
    missing = {
        "grant_id": uuid4(),
        "proof": _proof(),
        "request_id": _request_id(),
    }
    service = MemoryService(grant_db.pool, authorization_mode="grant")
    with _admin(grant_db) as admin:
        before = _grant_state(admin, missing["grant_id"])
        _assert_denied(service, _recall_context(tenant, actor, missing), admin, missing["grant_id"], before)
        assert _tenant_rows(admin, tenant) == (0, 0)
    _assert_reusable(grant_db.pool)


def test_consumed_grant_cannot_be_consumed_again(grant_db):
    tenant, actor = uuid4(), uuid4()
    service = MemoryService(grant_db.pool, authorization_mode="grant")
    with _authorizer(grant_db) as authorizer, _admin(grant_db) as admin:
        _seed_user_memory(service, authorizer, tenant, actor, "已消费的召回只成功一次")
        issued = _issue(authorizer, tenant, actor, action="memory_list_user", scope="user", read=False, write=False)
        found = service.recall(_recall_context(tenant, actor, issued))
        committed = _grant_state(admin, issued["grant_id"])
        rows = _tenant_rows(admin, tenant)
        _assert_denied(service, _recall_context(tenant, actor, issued), admin, issued["grant_id"], committed)
        assert _tenant_rows(admin, tenant) == rows
    assert len(found) == 1
    assert committed["status"] == "consumed"
    assert committed["grant_rows"] == 0
    assert committed["contexts"] == 1
    _assert_reusable(grant_db.pool)


def test_revoked_grant_is_rejected(grant_db):
    tenant, actor = uuid4(), uuid4()
    service = MemoryService(grant_db.pool, authorization_mode="grant")
    with _authorizer(grant_db) as authorizer, _admin(grant_db) as admin:
        issued = _issue(authorizer, tenant, actor, action="memory_list_user", scope="user", read=False, write=False)
        revoked = authorizer.execute("select auth.revoke_unconsumed_grant(%s)", (issued["grant_id"],)).fetchone()
        state = _grant_state(admin, issued["grant_id"])
        assert revoked[0] is True
        assert state == {"status": "revoked", "grant_rows": 0, "contexts": 0, "xact_id": None}
        _assert_denied(service, _recall_context(tenant, actor, issued), admin, issued["grant_id"], state)
        assert _tenant_rows(admin, tenant) == (0, 0)
    _assert_reusable(grant_db.pool)


def test_expired_grant_is_rejected(grant_db):
    tenant, actor = uuid4(), uuid4()
    service = MemoryService(grant_db.pool, authorization_mode="grant")
    with _authorizer(grant_db) as authorizer, _admin(grant_db) as admin:
        issued = _issue(
            authorizer, tenant, actor, action="memory_list_user", scope="user", read=False, write=False, lifetime="2 seconds"
        )
        time.sleep(3.5)
        state = _grant_state(admin, issued["grant_id"])
        assert state == {"status": "issued", "grant_rows": 1, "contexts": 0, "xact_id": None}
        _assert_denied(service, _recall_context(tenant, actor, issued), admin, issued["grant_id"], state)
        assert _tenant_rows(admin, tenant) == (0, 0)
    _assert_reusable(grant_db.pool)


def test_wrong_caller_proof_is_rejected(grant_db):
    tenant, actor = uuid4(), uuid4()
    service = MemoryService(grant_db.pool, authorization_mode="grant")
    with _authorizer(grant_db) as authorizer, _admin(grant_db) as admin:
        issued = _issue(authorizer, tenant, actor, action="memory_list_user", scope="user", read=False, write=False)
        state = _grant_state(admin, issued["grant_id"])
        forged = dict(issued)
        forged["proof"] = _proof()
        _assert_denied(service, _recall_context(tenant, actor, forged), admin, issued["grant_id"], state)
        assert _tenant_rows(admin, tenant) == (0, 0)
    _assert_reusable(grant_db.pool)


def test_wrong_tenant_does_not_consume_or_cross_read(grant_db):
    tenant_a, tenant_b = uuid4(), uuid4()
    actor_a, actor_b = uuid4(), uuid4()
    service = MemoryService(grant_db.pool, authorization_mode="grant")
    with _authorizer(grant_db) as authorizer, _admin(grant_db) as admin:
        _seed_user_memory(service, authorizer, tenant_a, actor_a, "甲租户的表格偏好")
        _seed_user_memory(service, authorizer, tenant_b, actor_b, "乙租户的清单偏好")
        grant_a = _issue(authorizer, tenant_a, actor_a, action="memory_list_user", scope="user", read=False, write=False)
        grant_b = _issue(authorizer, tenant_b, actor_b, action="memory_list_user", scope="user", read=False, write=False)
        start = len(_EVENTS)
        with pytest.raises(MemoryAccessError, match="授权上下文与票据不一致"):
            service.recall(_recall_context(tenant_b, actor_b, grant_a))
        events = _since(start)
        assert _one(events, "consume", "ok")["grant_id"] == str(grant_a["grant_id"])
        assert not any(item["kind"] == "recall" for item in events)
        assert _grant_state(admin, grant_a["grant_id"])["status"] == "issued"
        assert _grant_state(admin, grant_a["grant_id"])["grant_rows"] == 1
        assert _grant_state(admin, grant_a["grant_id"])["contexts"] == 0
        assert _grant_state(admin, grant_b["grant_id"])["status"] == "issued"
        visible_a = service.recall(_recall_context(tenant_a, actor_a, grant_a))
        visible_b = service.recall(_recall_context(tenant_b, actor_b, grant_b))
        assert [item.content for item in visible_a] == ["甲租户的表格偏好"]
        assert [item.content for item in visible_b] == ["乙租户的清单偏好"]
        assert _tenant_rows(admin, tenant_a) == (1, 1)
        assert _tenant_rows(admin, tenant_b) == (1, 1)
        assert _grant_state(admin, grant_b["grant_id"])["status"] == "consumed"
    _assert_reusable(grant_db.pool)
    EVIDENCE["tenants"] = {"cross_consume_rolled_back": True, "cross_read": False}


def test_concurrent_recall_has_one_winner(grant_db):
    tenant, actor = uuid4(), uuid4()
    service = MemoryService(grant_db.pool, authorization_mode="grant")
    with _authorizer(grant_db) as authorizer, _admin(grant_db) as admin:
        _seed_user_memory(service, authorizer, tenant, actor, "并发召回只消费一次")
        issued = _issue(authorizer, tenant, actor, action="memory_list_user", scope="user", read=False, write=False)
        rows_before = _tenant_rows(admin, tenant)
        start = len(_EVENTS)
        outcomes = _race(lambda: service.recall(_recall_context(tenant, actor, issued)))
        events = _since(start)
        state = _grant_state(admin, issued["grant_id"])
        winner_context = admin.execute(
            "select count(*) from auth.transaction_context where xact_id = %s::xid8",
            (next(item["xact"] for item in events if item["status"] == "ok" and item["kind"] == "consume"),),
        ).fetchone()
        loser_context = admin.execute(
            "select count(*) from auth.transaction_context where xact_id = %s::xid8",
            (next(item["xact"] for item in events if item["status"] == "failed" and item["kind"] == "consume"),),
        ).fetchone()
    ok = [item for item in events if item["kind"] == "consume" and item["status"] == "ok"]
    denied = [item for item in events if item["kind"] == "consume" and item["status"] == "failed"]
    recalled = [item for item in events if item["kind"] == "recall" and item["status"] == "ok"]
    assert outcomes.count("ok") == 1
    assert outcomes.count("denied") == 1
    assert len(ok) == 1 and len(denied) == 1 and len(recalled) == 1
    assert denied[0]["sqlstate"] == "28000"
    assert ok[0]["pid"] != denied[0]["pid"]
    assert ok[0]["xact"] != denied[0]["xact"]
    assert recalled[0]["pid"] == ok[0]["pid"]
    assert recalled[0]["xact"] == ok[0]["xact"]
    assert state["status"] == "consumed"
    assert state["contexts"] == 1
    assert state["xact_id"] == ok[0]["xact"]
    assert int(winner_context[0]) == 1
    assert int(loser_context[0]) == 0
    assert _tenant_rows_of(grant_db, tenant) == rows_before == (1, 1)
    _assert_reusable(grant_db.pool)
    EVIDENCE["concurrent_recall"] = {
        "winner_pid": ok[0]["pid"],
        "loser_pid": denied[0]["pid"],
        "winner_xact": ok[0]["xact"],
        "loser_xact": denied[0]["xact"],
        "loser_sqlstate": denied[0]["sqlstate"],
        "successes": 1,
        "context_rows": 1,
        "memory_rows": 1,
        "audit_rows": 1,
    }


def test_concurrent_create_does_not_write_twice(grant_db):
    with _admin(grant_db) as admin:
        source = admin.execute(
            """
            select p.prosrc
            from pg_proc p
            join pg_namespace n on n.oid = p.pronamespace
            where n.nspname = 'auth' and p.proname = 'consume_grant'
            """
        ).fetchone()[0]
    if "gen_random_uuid" not in source:
        pytest.skip("it_day105 仍是 004 的 consume_grant，未应用 011；Grant 创建缺少绑定 ID 时会失败关闭")
    tenant, actor = uuid4(), uuid4()
    service = MemoryService(grant_db.pool, authorization_mode="grant")
    with _authorizer(grant_db) as authorizer, _admin(grant_db) as admin:
        issued = _issue(authorizer, tenant, actor, action="memory_create_user", scope="user", read=False, write=False)
        context = _create_context(tenant, actor, issued)
        start = len(_EVENTS)
        outcomes = _race(
            lambda: service.create(context, scope="user", memory_type="preference", content="并发创建只留下一条")
        )
        events = _since(start)
        state = _grant_state(admin, issued["grant_id"])
        rows = _tenant_rows(admin, tenant)
    ok = [item for item in events if item["kind"] == "consume" and item["status"] == "ok"]
    denied = [item for item in events if item["kind"] == "consume" and item["status"] == "failed"]
    assert outcomes.count("ok") == 1
    assert outcomes.count("denied") == 1
    assert len(ok) == 1 and len(denied) == 1
    assert denied[0]["sqlstate"] == "28000"
    assert ok[0]["pid"] != denied[0]["pid"]
    assert ok[0]["xact"] != denied[0]["xact"]
    assert state["status"] == "consumed"
    assert state["grant_rows"] == 0
    assert state["contexts"] == 1
    assert rows == (1, 1)
    _assert_reusable(grant_db.pool)
    EVIDENCE["concurrent_create"] = {
        "successes": 1,
        "memory_rows": rows[0],
        "audit_rows": rows[1],
        "loser_sqlstate": denied[0]["sqlstate"],
        "distinct_pids": ok[0]["pid"] != denied[0]["pid"],
        "distinct_xacts": ok[0]["xact"] != denied[0]["xact"],
    }


def _assert_denied(service, context, admin, grant_id, expected) -> None:
    start = len(_EVENTS)
    with pytest.raises(MemoryForbidden):
        service.recall(context)
    failed = [item for item in _since(start) if item["kind"] == "consume" and item["status"] == "failed"]
    assert len(failed) == 1
    assert failed[0]["sqlstate"] == "28000"
    assert _grant_state(admin, grant_id) == expected
    assert not any(item["kind"] == "recall" for item in _since(start))


def _race(operation) -> list[str]:
    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    guard = threading.Lock()

    def run() -> None:
        barrier.wait(10)
        try:
            operation()
            label = "ok"
        except MemoryForbidden:
            label = "denied"
        except Exception as exc:
            label = f"other:{exc.__class__.__name__}"
        with guard:
            outcomes.append(label)

    threads = [threading.Thread(target=run), threading.Thread(target=run)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert not any(thread.is_alive() for thread in threads)
    return outcomes


def _hold_memory_lock(conninfo: str):
    ready = threading.Event()
    release = threading.Event()
    errors: list[str] = []

    def hold() -> None:
        try:
            with Connection.connect(conninfo, autocommit=False, application_name="day105-grant-lock") as connection:
                connection.execute("lock table agent.memory_item in access exclusive mode")
                ready.set()
                release.wait(20)
                connection.rollback()
        except Exception as exc:
            errors.append(exc.__class__.__name__)
            ready.set()

    threading.Thread(target=hold).start()
    return ready, release, errors


def _watch_blocked_recall(conninfo: str, found: list[dict[str, object]], stop: threading.Event) -> None:
    with Connection.connect(conninfo, autocommit=True, application_name="day105-grant-watch") as connection:
        while not stop.is_set():
            row = connection.execute(
                """
                select pid, backend_xid::text, wait_event_type, left(query, 160)
                from pg_stat_activity
                where application_name = %s
                  and state = 'active'
                  and query ilike %s
                """,
                ("day105-grant-fault", "%memory_item%"),
            ).fetchone()
            if row is not None and row[1] is not None:
                found.append({"pid": int(row[0]), "xid": row[1], "wait": row[2], "query": row[3]})
                return
            time.sleep(0.02)


def _one(events: list[dict[str, object]], kind: str, status: str) -> dict[str, object]:
    matched = [item for item in events if item["kind"] == kind and item["status"] == status]
    assert len(matched) == 1
    return matched[0]


def _seed_user_memory(service, authorizer, tenant, actor, content):
    # This isolated database stops at authorization 005/010 and still uses GUC
    # policies. 011 is not applied there, so a Grant create now fails closed.
    # Seeding stays on the legacy path; the tests below still consume list grants.
    del authorizer
    legacy = MemoryService(service._pool)
    return legacy.create(
        MemoryAccessContext.for_trusted_caller(tenant_id=tenant, actor_id=actor),
        scope="user",
        memory_type="preference",
        content=content,
    )


def _issue(connection, tenant, actor, *, action, scope, read, write, lifetime="2 minutes"):
    expires_at = connection.execute("select clock_timestamp() + %s::interval", (lifetime,)).fetchone()[0]
    proof = _proof()
    request_id = _request_id()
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
            None,
            None,
            expires_at,
            proof,
        ),
    ).fetchone()
    assert row[1] == "issued"
    return {"grant_id": UUID(row[0]), "outcome": row[1], "proof": proof, "request_id": request_id}


def _issue_with(grant_db, tenant, actor, **kwargs):
    with _authorizer(grant_db) as authorizer:
        return _issue(authorizer, tenant, actor, **kwargs)


def _recall_context(tenant, actor, issued):
    return MemoryAccessContext.for_trusted_caller(
        tenant_id=tenant,
        actor_id=actor,
        allow_tenant_read=False,
        allow_tenant_write=False,
        request_id=issued["request_id"],
        grant_id=issued["grant_id"],
        caller_proof=issued["proof"],
        action="memory_list_user",
        scope="user",
    )


def _create_context(tenant, actor, issued):
    return MemoryAccessContext.for_trusted_caller(
        tenant_id=tenant,
        actor_id=actor,
        allow_tenant_read=False,
        allow_tenant_write=False,
        request_id=issued["request_id"],
        grant_id=issued["grant_id"],
        caller_proof=issued["proof"],
        action="memory_create_user",
        scope="user",
    )


def _grant_state(admin, grant_id) -> dict[str, object]:
    row = admin.execute(
        """
        select
            (select status from auth.authorization_request where grant_id = %s),
            (select count(*) from auth.authorization_grant where grant_id = %s),
            (select count(*) from auth.transaction_context where grant_id = %s),
            (select xact_id::text from auth.transaction_context where grant_id = %s)
        """,
        (grant_id, grant_id, grant_id, grant_id),
    ).fetchone()
    return {"status": row[0], "grant_rows": int(row[1]), "contexts": int(row[2]), "xact_id": row[3]}


def _tenant_rows(admin, tenant) -> tuple[int, int]:
    row = admin.execute(
        """
        select
            (select count(*) from agent.memory_item where tenant_id = %s),
            (select count(*) from agent.memory_audit where tenant_id = %s)
        """,
        (tenant, tenant),
    ).fetchone()
    return int(row[0]), int(row[1])


def _tenant_rows_of(grant_db, tenant) -> tuple[int, int]:
    with _admin(grant_db) as admin:
        return _tenant_rows(admin, tenant)


def _assert_reusable(pool: ConnectionPool) -> None:
    with pool.connection() as connection:
        assert authorization_failure(connection) is None
        guc = connection.execute(
            """
            select current_setting('app.tenant_id', true),
                   current_setting('app.actor_id', true),
                   current_setting('app.tenant_memory_read', true),
                   current_setting('app.tenant_memory_write', true)
            """
        ).fetchone()
        assert all(value in (None, "") for value in guc)
        visible = connection.execute("select count(*) from auth.current_context()").fetchone()
        assert int(visible[0]) == 0
        assert connection.execute("select 1").fetchone()[0] == 1


def _proof() -> str:
    return secrets.token_urlsafe(48)


def _request_id() -> str:
    return "d105" + secrets.token_hex(8)


def _pool(env: dict[str, str], *, name: str, options: str, max_size: int) -> ConnectionPool:
    return ConnectionPool(
        _conninfo(env, "agent_app", env["AGENT_APP_PASSWORD"]),
        connection_class=RecordingConnection,
        reset=release_authorization_failure,
        min_size=max_size,
        max_size=max_size,
        timeout=15,
        open=True,
        kwargs={"application_name": name, "options": options},
    )


def _settings(env: dict[str, str]) -> Settings:
    return Settings(
        postgres_host=env["POSTGRES_HOST"],
        postgres_port=int(env["POSTGRES_PORT"]),
        postgres_db=env["POSTGRES_DB"],
        agent_app_user="agent_app",
        agent_app_password=env["AGENT_APP_PASSWORD"],
        agent_migrator_user="agent_migrator",
        agent_migrator_password=env["AGENT_MIGRATOR_PASSWORD"],
    )


def _conninfo(env: dict[str, str], user: str, password: str) -> str:
    return build_conninfo(env["POSTGRES_HOST"], int(env["POSTGRES_PORT"]), env["POSTGRES_DB"], user, password)


def _admin(grant_db):
    return Connection.connect(grant_db.admin_conninfo, autocommit=True, application_name="day105-grant-admin")


def _authorizer(grant_db):
    return Connection.connect(
        grant_db.authorizer_conninfo, autocommit=True, application_name="day105-grant-authorizer"
    )
