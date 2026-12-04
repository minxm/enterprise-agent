"""Grant consume denial is HTTP 403. Other database failures stay 500.

The exceptions are real psycopg classes with their SQLSTATE. The pool is
scripted so the test can see that a denied consume never reaches memory or
audit SQL, and that the fail-closed marker still blocks later work.
"""

from __future__ import annotations

from uuid import UUID

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.errors import install_exception_handlers
from app.memory.context import MemoryAccessContext
from app.memory.errors import MemoryForbidden
from app.memory.service import MemoryService
from app.persistence.authorization_transaction import (
    CONSUME_DENIAL_SQLSTATE,
    AuthorizationTransactionFailed,
    FailClosedConnection,
    authorization_failure,
    release_authorization_failure,
)
from app.persistence.authorization_transaction import _note_consume_failure
from tests.memory_grants import MemoryGrantBook
from tests.test_internal_memory import TOKEN, _create, _headers, router

TENANT = UUID("00000000-0000-4000-8000-00000000e087")
ACTOR = UUID("00000000-0000-4000-8000-00000000a087")
GRANT = UUID("00000000-0000-4000-8000-000000000087")
PROOF = "a" * 43
SECRET = "password=day87-secret"


class ScriptedConnection:
    def __init__(self, error: Exception | None) -> None:
        self.error = error
        self.statements: list[str] = []
        self.committed = False
        self.rolled_back = False
        self.marker_at_return: str | None = None
        self._guc: tuple[object, ...] | None = None

    def cursor(self):
        return _Cursor(self)

    def execute(self, query, params=None):
        text = str(query)
        if "statement_timeout" in text:
            return None
        self.statements.append(text)
        if self.error is not None and "consume_grant" in text:
            if isinstance(self.error, psycopg.Error):
                _note_consume_failure(self, text, self.error)
            raise self.error
        raise AssertionError("business SQL ran after the scripted failure")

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
        self.connection.statements.append(str(query))
        if params is not None:
            self.connection._guc = tuple(params)

    def fetchone(self):
        return self.connection._guc


class ScriptedPool:
    def __init__(self, error: Exception | None) -> None:
        self.connection_obj = ScriptedConnection(error)

    def connection(self):
        return _Checkout(self.connection_obj)


class _Checkout:
    def __init__(self, connection: ScriptedConnection) -> None:
        self.connection = connection

    def __enter__(self):
        return self.connection

    def __exit__(self, exc_type, exc, traceback) -> bool:
        self.connection.marker_at_return = authorization_failure(self.connection)
        if exc_type is None:
            self.connection.commit()
        else:
            self.connection.rollback()
        release_authorization_failure(self.connection)
        return False


class BoomMemory(MemoryService):
    def __init__(self, error: Exception) -> None:
        super().__init__(pool=None, authorization_mode="legacy")  # type: ignore[arg-type]
        self.error = error
        self.calls = 0

    def create(self, ctx, *, scope, memory_type, content, expires_at=None, source_conversation_id=None):
        self.calls += 1
        raise self.error


def _service(error: Exception) -> tuple[MemoryService, ScriptedConnection]:
    pool = ScriptedPool(error)
    return MemoryService(pool, authorization_mode="grant"), pool.connection_obj  # type: ignore[arg-type]


def _context() -> MemoryAccessContext:
    return MemoryAccessContext.for_trusted_caller(
        tenant_id=TENANT,
        actor_id=ACTOR,
        grant_id=GRANT,
        caller_proof=PROOF,
        action="memory_create_user",
        scope="user",
    )


def _app(service: MemoryService) -> FastAPI:
    app = FastAPI()
    install_exception_handlers(app)
    app.include_router(router, prefix="/internal/v1")
    app.state.memory = service
    book = MemoryGrantBook()
    ticket = book.issue(tenant_id=TENANT, actor_id=ACTOR, action="memory_create_user", scope="user")
    grant = book.pending[ticket]
    book.pending[ticket] = type(grant)(
        tenant_id=grant.tenant_id,
        actor_id=grant.actor_id,
        action=grant.action,
        scope=grant.scope,
        allow_tenant_read=grant.allow_tenant_read,
        allow_tenant_write=grant.allow_tenant_write,
        memory_id=grant.memory_id,
        expected_version=grant.expected_version,
        grant_id=GRANT,
        caller_proof=PROOF,
        request_id="day87-request",
    )
    app.state.memory_grants = book
    app.state.ticket = ticket
    return app


def _denied(sqlstate_error: Exception) -> TestClient:
    service, _connection = _service(sqlstate_error)
    return TestClient(_app(service))


def test_revoked_consume_denial_is_403_and_writes_nothing(monkeypatch, caplog):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    error = psycopg.errors.InvalidAuthorizationSpecification(f"grant not consumable {SECRET}")
    assert error.sqlstate == "28000"
    service, connection = _service(error)
    app = _app(service)
    with TestClient(app) as client:
        response = client.post("/internal/v1/memories", headers=_headers(app.state.ticket), json=_create())
    assert response.status_code == 403
    assert response.json()["message"] == "请求无法完成"
    assert SECRET not in response.text
    assert "consume_grant" not in response.text
    assert "28000" not in response.text
    assert PROOF not in response.text
    assert connection.rolled_back is True
    assert connection.committed is False
    assert connection.marker_at_return == CONSUME_DENIAL_SQLSTATE
    assert authorization_failure(connection) is None
    joined = "\n".join(connection.statements)
    assert "consume_grant" in joined
    assert "memory_item" not in joined
    assert "memory_audit" not in joined
    assert SECRET not in caplog.text
    assert PROOF not in caplog.text


def test_terminated_consume_uses_the_same_denial_state(monkeypatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    error = psycopg.errors.InvalidAuthorizationSpecification("grant not consumable")
    service, connection = _service(error)
    with pytest.raises(MemoryForbidden, match="授权已拒绝"):
        service.create(_context(), scope="user", memory_type="preference", content="day87")
    assert connection.rolled_back is True
    assert "memory_audit" not in "\n".join(connection.statements)


def test_identified_connection_loss_is_503_and_writes_nothing(monkeypatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    for error in (
        psycopg.errors.ConnectionFailure(f"connection failure {SECRET}"),
        psycopg.errors.AdminShutdown(f"terminating connection {SECRET}"),
        psycopg.errors.CrashShutdown(SECRET),
        psycopg.errors.CannotConnectNow(SECRET),
    ):
        assert error.sqlstate in {"08006", "57P01", "57P02", "57P03"}
        service, connection = _service(error)
        app = _app(service)
        with TestClient(app) as client:
            response = client.post("/internal/v1/memories", headers=_headers(app.state.ticket), json=_create())
        assert response.status_code == 503
        assert response.json()["message"] == "服务内部错误"
        assert response.status_code != 403
        assert SECRET not in response.text
        assert error.sqlstate not in response.text
        assert "memory_item" not in "\n".join(connection.statements)
        assert connection.rolled_back is True
        assert connection.committed is False


def test_password_privilege_constraint_and_ambiguous_failures_stay_500(monkeypatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    from psycopg_pool import PoolTimeout

    cases = (
        psycopg.errors.InvalidPassword(SECRET),
        psycopg.errors.InsufficientPrivilege(SECRET),
        psycopg.errors.NotNullViolation(f"null value in column secret {SECRET}"),
        psycopg.errors.TransactionResolutionUnknown(SECRET),
        psycopg.errors.ProtocolViolation(SECRET),
        psycopg.errors.ConnectionTimeout(SECRET),
        PoolTimeout(SECRET),
        psycopg.OperationalError(f"the connection is closed {SECRET}"),
    )
    assert psycopg.errors.NotNullViolation("x").sqlstate == "23502"
    assert psycopg.errors.InsufficientPrivilege("x").sqlstate == "42501"
    assert psycopg.errors.InvalidPassword("x").sqlstate == "28P01"
    assert psycopg.errors.TransactionResolutionUnknown("x").sqlstate == "08007"
    for error in cases:
        assert getattr(error, "sqlstate", None) not in {"08006", "57P01", "57P02", "57P03"}
        service, connection = _service(error)
        app = _app(service)
        with TestClient(app) as client:
            response = client.post("/internal/v1/memories", headers=_headers(app.state.ticket), json=_create())
        assert response.status_code == 500
        assert response.status_code != 403
        assert response.status_code != 503
        assert SECRET not in response.text
        assert connection.committed is False
        assert "memory_audit" not in "\n".join(connection.statements)


def test_unclassified_authorization_sqlstate_stays_500(monkeypatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    service = BoomMemory(psycopg.errors.InvalidAuthorizationSpecification(SECRET))
    app = _app(service)
    with TestClient(app) as client:
        response = client.post("/internal/v1/memories", headers=_headers(app.state.ticket), json=_create())
    assert response.status_code == 500
    assert response.json()["message"] == "服务内部错误"
    assert SECRET not in response.text
    assert service.calls == 1


def test_fail_closed_follow_up_keeps_28000_as_403_and_other_states_as_500(monkeypatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    denied = BoomMemory(AuthorizationTransactionFailed(CONSUME_DENIAL_SQLSTATE))
    app = _app(denied)
    with TestClient(app) as client:
        denied_response = client.post("/internal/v1/memories", headers=_headers(app.state.ticket), json=_create())
    assert denied_response.status_code == 403
    assert denied.calls == 1

    lost = BoomMemory(AuthorizationTransactionFailed("08006"))
    app = _app(lost)
    with TestClient(app) as client:
        lost_response = client.post("/internal/v1/memories", headers=_headers(app.state.ticket), json=_create())
    assert lost_response.status_code == 503
    assert "08006" not in lost_response.text

    privilege = BoomMemory(AuthorizationTransactionFailed("42501"))
    app = _app(privilege)
    with TestClient(app) as client:
        privilege_response = client.post("/internal/v1/memories", headers=_headers(app.state.ticket), json=_create())
    assert privilege_response.status_code == 500
    assert "42501" not in privilege_response.text


def test_consume_failure_blocks_later_sql_and_commit_until_the_pool_resets():
    connection = ScriptedConnection(None)
    error = psycopg.errors.InvalidAuthorizationSpecification("grant not consumable")
    _note_consume_failure(connection, "select auth.consume_grant(%s, %s)", error)
    with pytest.raises(AuthorizationTransactionFailed) as blocked:
        FailClosedConnection.execute(connection, "insert into agent.memory_item values (1)")
    assert blocked.value.sqlstate == "28000"
    with pytest.raises(AuthorizationTransactionFailed) as commit:
        FailClosedConnection.commit(connection)
    assert commit.value.sqlstate == "28000"
    assert connection.committed is False

    release_authorization_failure(connection)
    assert authorization_failure(connection) is None
    with pytest.raises(Exception) as reused:
        FailClosedConnection.execute(connection, "select 1")
    assert not isinstance(reused.value, AuthorizationTransactionFailed)

    unrelated = ScriptedConnection(None)
    _note_consume_failure(unrelated, "insert into agent.memory_item values (%s)", error)
    assert authorization_failure(unrelated) is None
