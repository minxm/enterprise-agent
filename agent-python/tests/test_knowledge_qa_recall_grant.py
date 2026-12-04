"""Knowledge QA recall follows the process memory authorization mode.

The database is scripted. These tests show the order of grant consumption and
recall SQL. They do not claim PostgreSQL row-level isolation.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import psycopg
import pytest

from app.agents.knowledge_qa.service import KnowledgeQAService, RecallGrant
from app.clients.java_backend.client import JavaBackendError
from app.clients.java_backend.client import _grant as parse_qa_grant
from app.knowledge.rag import RAGAnswer
from app.memory.context import MemoryAccessContext
from app.memory.service import MemoryService
from app.persistence.authorization_transaction import (
    CONSUME_DENIAL_SQLSTATE,
    AuthorizationTransactionFailed,
    authorization_failure,
    release_authorization_failure,
)
from app.persistence.authorization_transaction import _note_consume_failure

TENANT = UUID("00000000-0000-4000-8000-00000000e092")
OTHER_TENANT = UUID("00000000-0000-4000-8000-00000000e093")
ACTOR = UUID("00000000-0000-4000-8000-00000000a092")
OTHER_ACTOR = UUID("00000000-0000-4000-8000-00000000a093")
GRANT = UUID("00000000-0000-4000-8000-000000000092")
PROOF = "b" * 43
QUESTION = "付款由谁审批？"


class ScriptedConnection:
    def __init__(self, consume_error: Exception | None = None, rows: list[tuple[object, ...]] | None = None) -> None:
        self.consume_error = consume_error
        self.rows = [] if rows is None else rows
        self.context_row: tuple[object, ...] | None = (
            TENANT,
            ACTOR,
            "memory_list_user",
            "user",
            False,
            False,
            None,
            None,
        )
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
            return _Result()
        failed = authorization_failure(self)
        if failed is not None and "consume_grant" not in text:
            raise AuthorizationTransactionFailed(failed)
        self.statements.append(text)
        if "consume_grant" in text:
            if self.consume_error is not None:
                if isinstance(self.consume_error, psycopg.Error):
                    _note_consume_failure(self, text, self.consume_error)
                raise self.consume_error
            return _Result()
        if "current_context" in text:
            return _Result(row=self.context_row)
        if "memory_item" in text:
            return _Result(rows=self.rows)
        raise AssertionError(text)

    def commit(self) -> None:
        failed = authorization_failure(self)
        if failed is not None:
            raise AuthorizationTransactionFailed(failed)
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True


class _Result:
    def __init__(self, row: tuple[object, ...] | None = None, rows: list[tuple[object, ...]] | None = None) -> None:
        self._row = row
        self._rows = [] if rows is None else rows

    def fetchone(self):
        return self._row

    def fetchall(self):
        return self._rows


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
        self.connection.marker_at_return = authorization_failure(self.connection)
        if exc_type is None:
            self.connection.commit()
        else:
            self.connection.rollback()
        release_authorization_failure(self.connection)
        return False


class ScriptedRAG:
    def __init__(self) -> None:
        self.calls: list[object] = []
        self._default_top_k = 5
        self._default_strategy = "vector"

    def ask(self, tenant_id: object, question: object, *, top_k: object = 5, strategy: object = None) -> RAGAnswer:
        self.calls.append(question)
        return RAGAnswer("部门负责人审批。", (), 0, "fake", retrieval_strategy="vector", effective_strategy="vector")


def _service(connection: ScriptedConnection, mode: str = "grant") -> tuple[KnowledgeQAService, ScriptedRAG, ScriptedPool]:
    pool = ScriptedPool(connection)
    rag = ScriptedRAG()
    service = KnowledgeQAService(
        rag,
        memory=MemoryService(pool, authorization_mode=mode),  # type: ignore[arg-type]
        authorization_mode=mode,
    )
    return service, rag, pool


def _grant(
    action: str = "memory_list_user",
    scope: str | None = "user",
    request_id: str = "day92-request",
) -> RecallGrant:
    return RecallGrant(GRANT, PROOF, action, scope, request_id)


def _ask(service: KnowledgeQAService, recall_grant: RecallGrant | None, *, allow: bool = False):
    return service.ask(TENANT, QUESTION, actor_id=ACTOR, allow_tenant_read=allow, recall_grant=recall_grant)


def test_legacy_recall_keeps_the_ungranted_path_and_skips_errors(monkeypatch):
    seen: list[UUID | None] = []
    original = MemoryAccessContext.for_trusted_caller

    def spy(cls, **kwargs):
        seen.append(kwargs.get("grant_id"))
        return original.__func__(cls, **kwargs)

    monkeypatch.setattr(MemoryAccessContext, "for_trusted_caller", classmethod(spy))

    class Broken:
        def recall(self, ctx):
            raise RuntimeError("legacy store unavailable")

    rag = ScriptedRAG()
    service = KnowledgeQAService(rag, memory=Broken(), authorization_mode="legacy")
    result = service.ask(TENANT, QUESTION, actor_id=ACTOR, recall_grant=_grant())
    assert result.status == "answered"
    assert seen == [None]
    assert rag.calls == [QUESTION]


def test_grant_mode_requires_a_grant_and_does_not_call_the_ungranted_path(monkeypatch):
    calls: list[object] = []

    def spy(cls, **kwargs):
        calls.append(kwargs.get("grant_id"))
        raise AssertionError("missing grant must not build a caller context")

    monkeypatch.setattr(MemoryAccessContext, "for_trusted_caller", classmethod(spy))
    connection = ScriptedConnection()
    service, rag, pool = _service(connection)
    result = _ask(service, None)
    assert result.error_code == "memory_forbidden"
    assert rag.calls == []
    assert pool.checkouts == 0
    assert calls == []
    assert "memory_item" not in "\n".join(connection.statements)


def test_grant_success_runs_recall_sql_only_after_consume():
    connection = ScriptedConnection(rows=[(uuid4(), "user", "preference", "喜欢摘要")])
    service, rag, _pool = _service(connection)
    result = _ask(service, _grant())
    assert result.status == "answered"
    joined = connection.statements
    consume_at = next(index for index, text in enumerate(joined) if "consume_grant" in text)
    recall_at = next(index for index, text in enumerate(joined) if "memory_item" in text)
    assert consume_at < recall_at
    assert connection.committed is True
    assert rag.calls == [QUESTION]


def test_grant_denial_does_not_run_recall_sql_or_commit():
    connection = ScriptedConnection(psycopg.errors.InvalidAuthorizationSpecification("grant not consumable"))
    service, rag, _pool = _service(connection)
    result = _ask(service, _grant())
    assert result.error_code == "memory_forbidden"
    assert result.status == "failed"
    assert "memory_item" not in "\n".join(connection.statements)
    assert connection.committed is False
    assert connection.rolled_back is True
    assert connection.marker_at_return == CONSUME_DENIAL_SQLSTATE
    assert rag.calls == []


def test_savepoint_rollback_does_not_clear_fail_closed():
    connection = ScriptedConnection()
    error = psycopg.errors.InvalidAuthorizationSpecification("grant not consumable")
    _note_consume_failure(connection, "select auth.consume_grant(%s, %s)", error)
    connection.rollback()
    with pytest.raises(AuthorizationTransactionFailed) as denied:
        connection.execute("select id from agent.memory_item")
    assert denied.value.sqlstate == CONSUME_DENIAL_SQLSTATE
    with pytest.raises(AuthorizationTransactionFailed):
        connection.commit()
    assert connection.committed is False
    assert authorization_failure(connection) == CONSUME_DENIAL_SQLSTATE


def test_grant_mode_does_not_fall_back_to_an_ungranted_caller(monkeypatch):
    calls: list[UUID | None] = []
    original = MemoryAccessContext.for_trusted_caller

    def spy(cls, **kwargs):
        calls.append(kwargs.get("grant_id"))
        return original.__func__(cls, **kwargs)

    monkeypatch.setattr(MemoryAccessContext, "for_trusted_caller", classmethod(spy))
    connection = ScriptedConnection(psycopg.errors.InvalidAuthorizationSpecification("grant not consumable"))
    service, rag, _pool = _service(connection)
    result = _ask(service, _grant())
    assert result.error_code == "memory_forbidden"
    assert calls == [GRANT]
    assert None not in calls
    assert rag.calls == []


def test_valid_grant_with_no_memory_continues_the_answer():
    connection = ScriptedConnection(rows=[])
    service, rag, _pool = _service(connection)
    result = _ask(service, _grant())
    assert result.status == "answered"
    assert "memory_item" in "\n".join(connection.statements)
    assert connection.committed is True
    assert rag.calls == [QUESTION]


def test_connection_loss_is_not_reported_as_empty_memory():
    connection = ScriptedConnection(psycopg.errors.ConnectionFailure("connection failure"))
    service, rag, _pool = _service(connection)
    result = _ask(service, _grant())
    assert result.error_code == "memory_unavailable"
    assert result.error_code != "memory_forbidden"
    assert "memory_item" not in "\n".join(connection.statements)
    assert rag.calls == []


def test_context_for_another_tenant_or_actor_cannot_recall():
    for tenant, actor in ((OTHER_TENANT, ACTOR), (TENANT, OTHER_ACTOR)):
        connection = ScriptedConnection()
        connection.context_row = (tenant, actor, "memory_list_user", "user", False, False, None, None)
        service, rag, _pool = _service(connection)
        result = _ask(service, _grant())
        assert result.error_code == "memory_forbidden"
        assert "memory_item" not in "\n".join(connection.statements)
        assert connection.committed is False
        assert rag.calls == []


def test_write_grant_cannot_be_used_for_recall():
    connection = ScriptedConnection()
    service, rag, pool = _service(connection)
    result = _ask(service, _grant("memory_create_user", "user"))
    assert result.error_code == "memory_forbidden"
    assert pool.checkouts == 0
    assert connection.statements == []
    assert rag.calls == []

    connection.context_row = (TENANT, ACTOR, "memory_update", None, False, True, uuid4(), 1)
    result = _ask(service, _grant())
    assert result.error_code == "memory_forbidden"
    assert "memory_item" not in "\n".join(connection.statements)
    assert connection.committed is False


def test_ticket_material_rejects_a_write_action_and_keeps_v1_empty():
    base = {
        "tenantId": str(TENANT),
        "actorId": str(ACTOR),
        "conversationId": str(uuid4()),
        "action": "knowledge_qa_stream",
        "allowTenantRead": False,
    }
    legacy = parse_qa_grant(base)
    assert legacy.memory_grant_id is None
    forged = {
        **base,
        "grantId": str(GRANT),
        "memoryAction": "memory_update",
        "scope": "user",
        "callerProof": PROOF,
        "requestId": "day92-request",
    }
    with pytest.raises(JavaBackendError) as denied:
        parse_qa_grant(forged)
    assert denied.value.code == "unauthorized"


def test_stream_failure_uses_the_dedicated_code():
    connection = ScriptedConnection(psycopg.errors.InvalidAuthorizationSpecification("grant not consumable"))
    service, rag, _pool = _service(connection)
    events = list(service.stream_events(TENANT, QUESTION, actor_id=ACTOR, recall_grant=_grant()))
    assert events[-1][0] == "run_failed"
    assert events[-1][1]["error_code"] == "memory_forbidden"
    assert rag.calls == []
