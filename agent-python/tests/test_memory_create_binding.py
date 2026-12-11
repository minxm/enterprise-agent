"""Grant create uses the id returned by auth.current_context().

The database statements are scripted. These tests prove the Python transaction
uses that id and fails closed. They do not apply 011 and do not open
day119_accept or day119_memory_grant_accept, so PostgreSQL RLS is not executed
here.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import psycopg
import pytest

from app.memory.context import MemoryAccessContext
from app.memory.errors import MemoryAccessError, MemoryForbidden
from app.memory.service import MemoryService

TENANT = UUID("00000000-0000-4000-8000-00000000e113")
ACTOR = UUID("00000000-0000-4000-8000-00000000a113")
GRANT = UUID("00000000-0000-4000-8000-000000000113")
BOUND = UUID("00000000-0000-4000-8000-00000000c113")
OTHER_ROW = UUID("00000000-0000-4000-8000-00000000d113")
PROOF = "b" * 43
ROOT = Path(__file__).resolve().parents[2]
AUTH = ROOT / "database" / "postgres" / "migrations" / "authorization"


class ScriptedConnection:
    def __init__(self, context_rows: list[tuple[object, ...]], *, returning_id: UUID | None = None, consume_error: Exception | None = None) -> None:
        self.context_rows = list(context_rows)
        self.returning_id = returning_id
        self.consume_error = consume_error
        self.statements: list[str] = []
        self.params: list[object] = []
        self.committed = False
        self.rolled_back = False
        self._guc: tuple[object, ...] | None = None

    def cursor(self):
        return _Cursor(self)

    def execute(self, query, params=None):
        text = " ".join(str(query).split())
        self.statements.append(text)
        self.params.append(params)
        if self.consume_error is not None and "consume_grant" in text:
            raise self.consume_error
        if "current_context" in text:
            if not self.context_rows:
                return _Result(None)
            return _Result(self.context_rows.pop(0))
        if text.startswith("insert into agent.memory_item"):
            explicit_id = text.startswith("insert into agent.memory_item ( id,")
            return _Result(_memory_row(self.returning_id or params[0], params, explicit_id=explicit_id))
        if text.startswith("select id, tenant_id") and " where id = " in text:
            visible = (params[0], TENANT, ACTOR, "user", "preference", "保留", "user_explicit", None, Decimal("1.00"), ACTOR)
            return _Result(_memory_row(params[0], visible, explicit_id=True))
        if text.startswith("update agent.memory_item"):
            current = _memory_row(params[-2], (params[-2], TENANT, ACTOR, "user", "preference", params[0], "user_explicit", None, Decimal("1.00"), ACTOR), explicit_id=True)
            return _Result(current[:16] + (2,) + current[17:])
        return _Result(None)

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True


class _Cursor:
    def __init__(self, connection: ScriptedConnection) -> None:
        self.connection = connection

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        return False

    def execute(self, query, params=None):
        self.connection.statements.append(" ".join(str(query).split()))
        self.connection.params.append(params)
        if "set_config" in str(query):
            self.connection._guc = tuple(params)

    def fetchone(self):
        return self.connection._guc


class _Result:
    def __init__(self, row) -> None:
        self.row = row

    def fetchone(self):
        return self.row

    def fetchall(self):
        return [] if self.row is None else [self.row]


class ScriptedPool:
    def __init__(self, connection: ScriptedConnection) -> None:
        self.connection_obj = connection
        self.checkouts = 0

    def connection(self):
        self.checkouts += 1
        return _Checkout(self.connection_obj)


class _Checkout:
    def __init__(self, connection: ScriptedConnection) -> None:
        self.connection = connection

    def __enter__(self):
        return self.connection

    def __exit__(self, exc_type, exc, traceback) -> bool:
        if exc_type is None:
            self.connection.commit()
        else:
            self.connection.rollback()
        return False


def _memory_row(row_id, params, *, explicit_id: bool) -> tuple[object, ...]:
    now = datetime(2026, 12, 8, tzinfo=timezone.utc)
    if explicit_id:
        tenant, user, scope, memory_type, content, source = params[1], params[2], params[3], params[4], params[5], params[6]
        created_by = params[9]
    else:
        tenant, user, scope, memory_type, content, source = params[0], params[1], params[2], params[3], params[4], params[5]
        created_by = params[8]
    return (
        row_id,
        tenant,
        user,
        scope,
        memory_type,
        content,
        source,
        None,
        Decimal("1.00"),
        "active",
        now,
        now,
        None,
        None,
        created_by,
        None,
        1,
        "ab" * 32,
    )


def _context_row(action: str, *, scope: str | None, read: bool, write: bool, memory_id, version) -> tuple[object, ...]:
    return (TENANT, ACTOR, action, scope, read, write, memory_id, version)


def _service(connection: ScriptedConnection, mode: str = "grant") -> MemoryService:
    return MemoryService(ScriptedPool(connection), authorization_mode=mode)  # type: ignore[arg-type]


def _create_context(action: str = "memory_create_user", *, write: bool = False, memory_id: UUID | None = None) -> MemoryAccessContext:
    scope = "tenant" if action == "memory_create_tenant" else "user"
    return MemoryAccessContext.for_trusted_caller(
        tenant_id=TENANT,
        actor_id=ACTOR,
        allow_tenant_read=False,
        allow_tenant_write=write,
        request_id="phase4-create",
        grant_id=GRANT,
        caller_proof=PROOF,
        action=action,
        scope=scope,
        memory_id=memory_id,
    )


def test_grant_user_create_inserts_the_context_id_in_the_same_transaction():
    connection = ScriptedConnection([_context_row("memory_create_user", scope="user", read=False, write=False, memory_id=BOUND, version=None)])
    pool = ScriptedPool(connection)
    created = MemoryService(pool, authorization_mode="grant").create(  # type: ignore[arg-type]
        _create_context(),
        scope="user",
        memory_type="preference",
        content="phase4-grant-user",
    )
    insert = next(item for item in connection.statements if item.startswith("insert into agent.memory_item"))
    insert_params = next(params for statement, params in zip(connection.statements, connection.params) if statement.startswith("insert into agent.memory_item"))
    audit_params = next(params for statement, params in zip(connection.statements, connection.params) if statement.startswith("insert into agent.memory_audit"))
    assert created.id == BOUND
    assert insert_params[0] == BOUND
    assert insert_params[2] == ACTOR
    assert "id, tenant_id" in insert
    assert connection.statements.index(next(item for item in connection.statements if "consume_grant" in item)) < connection.statements.index(insert)
    assert audit_params[0] == BOUND
    assert audit_params[3] == "create"
    assert pool.checkouts == 1
    stages = []
    for statement in connection.statements:
        if "consume_grant" in statement:
            stages.append("consume")
        elif "current_context" in statement:
            stages.append("context")
        elif statement.startswith("insert into agent.memory_item"):
            stages.append("insert")
        elif statement.startswith("insert into agent.memory_audit"):
            stages.append("audit")
    assert stages == ["consume", "context", "insert", "audit"]
    assert connection.committed is True
    assert connection.rolled_back is False


def test_grant_tenant_create_keeps_null_user_and_actor_as_created_by():
    connection = ScriptedConnection([
        _context_row("memory_create_tenant", scope="tenant", read=False, write=True, memory_id=BOUND, version=None)
    ])
    created = _service(connection).create(
        _create_context("memory_create_tenant", write=True),
        scope="tenant",
        memory_type="organization_practice",
        content="phase4-grant-tenant",
    )
    params = next(params for statement, params in zip(connection.statements, connection.params) if statement.startswith("insert into agent.memory_item"))
    assert created.id == BOUND
    assert created.user_id is None
    assert created.scope == "tenant"
    assert created.created_by == ACTOR
    assert params[0] == BOUND
    assert params[2] is None
    assert params[3] == "tenant"
    assert params[9] == ACTOR


def test_each_create_consume_uses_its_own_context_id():
    first = UUID("00000000-0000-4000-8000-00000000e201")
    second = UUID("00000000-0000-4000-8000-00000000e202")
    connection = ScriptedConnection([
        _context_row("memory_create_user", scope="user", read=False, write=False, memory_id=first, version=None),
        _context_row("memory_create_user", scope="user", read=False, write=False, memory_id=second, version=None),
    ])
    service = _service(connection)
    assert service.create(_create_context(), scope="user", memory_type="preference", content="第一条").id == first
    assert service.create(_create_context(), scope="user", memory_type="preference", content="第二条").id == second
    inserted = [params[0] for statement, params in zip(connection.statements, connection.params) if statement.startswith("insert into agent.memory_item")]
    assert inserted == [first, second]


def test_missing_context_id_rolls_back_before_insert():
    connection = ScriptedConnection([
        _context_row("memory_create_user", scope="user", read=False, write=False, memory_id=None, version=None)
    ])
    with pytest.raises(MemoryAccessError, match="授权材料不完整"):
        _service(connection).create(_create_context(), scope="user", memory_type="preference", content="缺少编号")
    assert not any(item.startswith("insert into agent.memory_item") for item in connection.statements)
    assert connection.rolled_back is True
    assert connection.committed is False


def test_a_memory_id_already_on_the_create_grant_is_rejected():
    connection = ScriptedConnection([
        _context_row("memory_create_user", scope="user", read=False, write=False, memory_id=BOUND, version=None)
    ])
    with pytest.raises(MemoryAccessError, match="授权上下文与票据不一致"):
        _service(connection).create(
            _create_context(memory_id=BOUND),
            scope="user",
            memory_type="preference",
            content="票据自带编号",
        )
    assert not any(item.startswith("insert into agent.memory_item") for item in connection.statements)
    assert connection.rolled_back is True


def test_returning_a_different_id_rolls_back_without_audit():
    connection = ScriptedConnection(
        [_context_row("memory_create_user", scope="user", read=False, write=False, memory_id=BOUND, version=None)],
        returning_id=OTHER_ROW,
    )
    with pytest.raises(MemoryAccessError, match="授权上下文与票据不一致"):
        _service(connection).create(_create_context(), scope="user", memory_type="preference", content="返回编号不同")
    assert any(item.startswith("insert into agent.memory_item") for item in connection.statements)
    assert not any(item.startswith("insert into agent.memory_audit") for item in connection.statements)
    assert connection.rolled_back is True
    assert connection.committed is False


def test_repeated_consume_denial_does_not_insert_or_fall_back():
    connection = ScriptedConnection([], consume_error=psycopg.errors.InvalidAuthorizationSpecification("grant not consumable"))
    with pytest.raises(MemoryForbidden, match="授权已拒绝"):
        _service(connection).create(_create_context(), scope="user", memory_type="preference", content="重复消费")
    assert connection.consume_error.sqlstate == "28000"
    joined = "\n".join(connection.statements)
    assert "consume_grant" in joined
    assert "memory_item" not in joined
    assert "memory-ticket:v1:" not in joined
    assert connection.rolled_back is True


def test_tenant_create_without_write_fails_before_consume():
    connection = ScriptedConnection([])
    with pytest.raises(MemoryForbidden, match="无权写入租户记忆"):
        _service(connection).create(
            _create_context("memory_create_tenant", write=False),
            scope="tenant",
            memory_type="organization_practice",
            content="没有租户写权限",
        )
    assert connection.statements == []
    assert connection.committed is False


def test_grant_create_without_grant_material_does_not_open_a_connection():
    class ClosedPool:
        def connection(self):
            raise AssertionError("缺少 Grant 时不应连接数据库")

    service = MemoryService(ClosedPool(), authorization_mode="grant")  # type: ignore[arg-type]
    with pytest.raises(MemoryAccessError, match="授权材料不完整"):
        service.create(
            MemoryAccessContext.for_trusted_caller(tenant_id=TENANT, actor_id=ACTOR),
            scope="user",
            memory_type="preference",
            content="无授权",
        )


def test_legacy_create_still_omits_the_id_and_does_not_consume():
    database_id = UUID("00000000-0000-4000-8000-00000000f113")
    connection = ScriptedConnection([], returning_id=database_id)
    created = _service(connection, "legacy").create(
        MemoryAccessContext.for_trusted_caller(tenant_id=TENANT, actor_id=ACTOR),
        scope="user",
        memory_type="preference",
        content="legacy-user",
    )
    insert = next(item for item in connection.statements if item.startswith("insert into agent.memory_item"))
    params = next(params for statement, params in zip(connection.statements, connection.params) if statement.startswith("insert into agent.memory_item"))
    assert created.id == database_id
    assert "consume_grant" not in "\n".join(connection.statements)
    assert insert.startswith("insert into agent.memory_item ( tenant_id, user_id")
    assert params[0] == TENANT
    assert connection.committed is True


def test_list_grant_does_not_adopt_a_create_id():
    connection = ScriptedConnection([
        _context_row("memory_list_user", scope="user", read=False, write=False, memory_id=None, version=None)
    ])
    rows = _service(connection).list(
        MemoryAccessContext.for_trusted_caller(
            tenant_id=TENANT,
            actor_id=ACTOR,
            request_id="phase4-list",
            grant_id=GRANT,
            caller_proof=PROOF,
            action="memory_list_user",
            scope="user",
        ),
        scope="user",
    )
    assert rows == ()
    assert any(item.startswith("select id, tenant_id") for item in connection.statements)
    assert not any(item.startswith("insert into agent.memory_item") for item in connection.statements)


def test_update_grant_still_requires_the_existing_memory_id():
    memory_id = UUID("00000000-0000-4000-8000-00000000ab13")
    connection = ScriptedConnection([
        _context_row("memory_update", scope=None, read=False, write=False, memory_id=memory_id, version=1)
    ])
    updated = _service(connection).update(
        MemoryAccessContext.for_trusted_caller(
            tenant_id=TENANT,
            actor_id=ACTOR,
            request_id="phase4-update",
            grant_id=GRANT,
            caller_proof=PROOF,
            action="memory_update",
            memory_id=memory_id,
            expected_version=1,
        ),
        memory_id=memory_id,
        expected_version=1,
        content="更新后的内容",
        expires_at=None,
    )
    assert updated.id == memory_id
    assert updated.version == 2
    assert any(item.startswith("update agent.memory_item") for item in connection.statements)


def test_binding_migration_matches_004_and_006_and_does_not_edit_006():
    original = (AUTH / "006_add_memory_context_policies.sql").read_text(encoding="utf-8")
    forward = (AUTH / "011_bind_memory_create_row.sql").read_text(encoding="utf-8")
    rollback = (AUTH / "rollback_memory_create_binding.sql").read_text(encoding="utf-8")
    function_004 = (AUTH / "004_create_authorization_functions.sql").read_text(encoding="utf-8")
    assert "AND ctx.memory_id IS NULL" in original
    assert "CREATE POLICY memory_item_context_insert" in original
    assert "011" not in original
    assert "current_database() IS DISTINCT FROM 'day119_memory_grant_accept'" in forward
    assert "formal-authorization-draft" in forward
    assert "v_memory := pg_catalog.gen_random_uuid();" in forward
    assert forward.index("auth.memory_claim_allowed") < forward.index("v_memory := pg_catalog.gen_random_uuid();")
    assert forward.index("v_memory := pg_catalog.gen_random_uuid();") < forward.index("auth.mark_request_consumed")
    assert "UPDATE auth.authorization_grant" not in forward
    assert "memory_item.id = ctx.memory_id" in forward
    assert "memory_item_context_select_create" in forward
    assert "TO agent_app" in forward
    assert "memory_list_user" not in forward.split("CREATE POLICY memory_item_context_select_create", 1)[1]
    assert "DROP POLICY memory_item_context_select_create" in rollback
    assert "AND ctx.memory_id IS NULL" in rollback
    assert "DELETE FROM agent.memory_item" not in rollback
    assert "DELETE FROM agent.memory_audit" not in rollback
    assert "DELETE FROM auth.authorization_request" not in rollback
    restored = rollback.split("CREATE OR REPLACE FUNCTION auth.consume_grant", 1)[1].split("$consume$;", 1)[0]
    original_function = function_004.split("CREATE FUNCTION auth.consume_grant", 1)[1].split("$consume$;", 1)[0]
    assert "gen_random_uuid" not in restored
    assert " ".join(restored.split()) == " ".join(original_function.split())
    assert "PERFORM auth.mark_request_consumed" in restored
    assert "PERFORM auth.mark_request_consumed" in original_function
    service = (ROOT / "agent-python" / "app" / "memory" / "service.py").read_text(encoding="utf-8")
    assert service.count("returning {_COLUMNS}") == 5
    assert "returning id, content_sha256" in service
