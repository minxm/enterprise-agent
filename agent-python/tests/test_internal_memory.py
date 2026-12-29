"""Internal memory route. The service is scripted; the token is a test value."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes.internal_memory import router
from app.clients.java_backend.client import JavaBackendClient, JavaBackendError
from app.core.config import settings
from app.core.errors import install_exception_handlers
from app.main import app as runtime
from app.memory.context import MemoryAccessContext
from app.memory.errors import MemoryForbidden, MemoryNotFound, MemoryVersionConflict
from app.memory.service import MemoryRecord, MemoryService
from tests.memory_grants import MemoryGrantBook, UnavailableMemoryGrants

import httpx

TOKEN = "test-internal-token"
TENANT = UUID("00000000-0000-4000-8000-00000000e391")
OTHER_TENANT = UUID("00000000-0000-4000-8000-00000000e392")
ACTOR = UUID("00000000-0000-4000-8000-00000000a391")
OTHER = UUID("00000000-0000-4000-8000-00000000a392")
MEMORY = UUID("00000000-0000-4000-8000-00000000d391")
NOW = datetime(2026, 1, 2, tzinfo=timezone.utc)
BODY = "以后优先使用表格"


class RecordingMemory(MemoryService):
    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []
        self.records: dict[UUID, MemoryRecord] = {}
        self.boom: Exception | None = None
        self.expired = False

    def create(self, ctx, *, scope, memory_type, content, expires_at=None, source_conversation_id=None):
        self.calls.append(("create", ctx, scope, content))
        if self.boom is not None:
            raise self.boom
        if scope == "tenant" and not ctx.allow_tenant_write:
            raise MemoryForbidden("无权写入租户记忆")
        record = _record(
            scope=scope,
            content=content,
            user_id=ctx.actor_id if scope == "user" else None,
            memory_type=memory_type,
            source_conversation_id=source_conversation_id,
        )
        self.records[record.id] = record
        return record

    def list(self, ctx, *, scope=None, memory_type=None, status=None, include_expired=False):
        self.calls.append(("list", ctx, scope, include_expired))
        if scope == "tenant" and not (ctx.allow_tenant_read or ctx.allow_tenant_write):
            raise MemoryForbidden("无权读取租户记忆")
        items = self.records.values()
        if scope is not None:
            items = [item for item in items if item.scope == scope]
        return tuple(items)

    def get(self, ctx, memory_id):
        self.calls.append(("get", ctx, memory_id))
        record = self.records.get(memory_id)
        if record is None or (record.scope == "user" and record.user_id != ctx.actor_id):
            raise MemoryNotFound("记忆不存在")
        return record

    def update(self, ctx, *, memory_id, expected_version, content, expires_at):
        self.calls.append(("update", ctx, memory_id, expected_version, content))
        if self.boom is not None:
            raise self.boom
        current = self.get(ctx, memory_id)
        if current.scope == "tenant" and not ctx.allow_tenant_write:
            raise MemoryForbidden("无权修改租户记忆")
        if current.version != expected_version:
            raise MemoryVersionConflict("记忆版本冲突")
        updated = _replace(current, content=content, version=current.version + 1)
        self.records[memory_id] = updated
        return updated

    def archive(self, ctx, *, memory_id, expected_version):
        self.calls.append(("archive", ctx, memory_id))
        current = self.get(ctx, memory_id)
        if current.scope == "tenant" and not ctx.allow_tenant_write:
            raise MemoryForbidden("无权归档租户记忆")
        updated = _replace(current, status="archived", version=current.version + 1)
        self.records[memory_id] = updated
        return updated

    def delete(self, ctx, *, memory_id, expected_version):
        self.calls.append(("delete", ctx, memory_id))
        current = self.get(ctx, memory_id)
        if current.scope == "tenant" and not ctx.allow_tenant_write:
            raise MemoryForbidden("无权删除租户记忆")
        updated = _replace(current, content="", status="deleted", version=current.version + 1)
        self.records[memory_id] = updated
        return updated

    def expire_due(self, ctx):
        self.expired = True
        return 0


def test_missing_or_wrong_internal_token_is_rejected(monkeypatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    service = RecordingMemory()
    book = MemoryGrantBook()
    ticket = book.issue(tenant_id=TENANT, actor_id=ACTOR, action="memory_create_user", scope="user")
    with TestClient(_app(service, book)) as client:
        missing = client.post("/internal/v1/memories", json=_create())
        wrong = client.post(
            "/internal/v1/memories",
            json=_create(),
            headers={"X-Agent-Token": "other-token", "X-Memory-Ticket": ticket},
        )
    assert missing.status_code == 401
    assert wrong.status_code == 401
    assert service.calls == []
    assert ticket in book.pending
    assert TOKEN not in missing.text
    assert TOKEN not in wrong.text
    assert "traceback" not in missing.text.lower()


def test_valid_token_creates_a_user_memory(monkeypatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    service = RecordingMemory()
    book = MemoryGrantBook()
    ticket = book.issue(tenant_id=TENANT, actor_id=ACTOR, action="memory_create_user", scope="user")
    with TestClient(_app(service, book)) as client:
        response = client.post("/internal/v1/memories", headers=_headers(ticket), json=_create())
    assert response.status_code == 200
    body = response.json()
    assert body["scope"] == "user"
    assert body["content"] == BODY
    assert body["source"] == "user_explicit"
    assert "tenant_id" not in body
    assert "confidence" not in body
    assert "content_sha256" not in body
    assert TOKEN not in response.text
    assert ticket not in response.text
    context = service.calls[0][1]
    assert isinstance(context, MemoryAccessContext)
    assert context.tenant_id == TENANT
    assert context.actor_id == ACTOR
    assert context.allow_tenant_read is False
    assert context.allow_tenant_write is False


def test_missing_ticket_illegal_uuid_and_old_identity_fields_are_rejected(monkeypatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    service = RecordingMemory()
    book = MemoryGrantBook()
    ticket = book.issue(tenant_id=TENANT, actor_id=ACTOR, action="memory_create_user", scope="user")
    list_ticket = book.issue(tenant_id=TENANT, actor_id=ACTOR, action="memory_list_user", scope="user")
    with TestClient(_app(service, book)) as client:
        missing_ticket = client.post("/internal/v1/memories", headers=_headers(), json=_create())
        illegal_uuid = client.get("/internal/v1/memories/not-a-uuid", headers=_headers(ticket))
        text_bool = client.post(
            "/internal/v1/memories",
            headers=_headers(ticket),
            json={**_create(), "allow_tenant_read": "true"},
        )
        query_bool = client.get(
            "/internal/v1/memories",
            headers=_headers(list_ticket),
            params={"allow_tenant_read": "yes", "tenant_id": str(OTHER_TENANT), "actor_id": str(OTHER)},
        )
    assert missing_ticket.status_code == 401
    assert illegal_uuid.status_code == 422
    assert text_bool.status_code == 422
    assert query_bool.status_code == 422
    assert service.calls == []
    assert ticket in book.pending
    assert list_ticket in book.pending
    assert missing_ticket.json()["message"] == "请求无法完成"
    for response in (illegal_uuid, text_bool):
        assert response.json()["message"] == "请求参数不合法"
    assert query_bool.json()["message"] == "请求无法完成"


def test_tenant_create_requires_write_and_user_create_does_not(monkeypatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    service = RecordingMemory()
    book = MemoryGrantBook()
    denied_ticket = book.issue(
        tenant_id=TENANT, actor_id=ACTOR, action="memory_create_tenant", scope="tenant", allow_tenant_write=False
    )
    allowed_ticket = book.issue(
        tenant_id=TENANT, actor_id=ACTOR, action="memory_create_tenant", scope="tenant", allow_tenant_write=True
    )
    with TestClient(_app(service, book)) as client:
        denied = client.post(
            "/internal/v1/memories",
            headers=_headers(denied_ticket),
            json=_create(scope="tenant"),
        )
        allowed = client.post(
            "/internal/v1/memories",
            headers=_headers(allowed_ticket),
            json=_create(scope="tenant"),
        )
    assert denied.status_code == 403
    assert allowed.status_code == 200
    assert allowed.json()["scope"] == "tenant"
    assert [call[0] for call in service.calls] == ["create"]
    assert service.calls[0][1].allow_tenant_write is True
    assert service.calls[0][2] == "tenant"


def test_user_memory_is_hidden_from_another_actor(monkeypatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    service = RecordingMemory()
    book = MemoryGrantBook()
    created_ticket = book.issue(tenant_id=TENANT, actor_id=ACTOR, action="memory_create_user", scope="user")
    with TestClient(_app(service, book)) as client:
        created = client.post("/internal/v1/memories", headers=_headers(created_ticket), json=_create())
        memory_id = UUID(created.json()["id"])
        hidden_ticket = book.issue(
            tenant_id=TENANT, actor_id=OTHER, action="memory_get", memory_id=memory_id
        )
        hidden = client.get(f"/internal/v1/memories/{memory_id}", headers=_headers(hidden_ticket))
    assert created.status_code == 200
    assert hidden.status_code == 404
    assert BODY not in hidden.text
    assert hidden.json()["message"] == "请求无法完成"
    assert service.calls[-1][1].actor_id == OTHER


def test_tenant_read_and_write_are_independent(monkeypatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    service = RecordingMemory()
    book = MemoryGrantBook()
    created_ticket = book.issue(
        tenant_id=TENANT,
        actor_id=ACTOR,
        action="memory_create_tenant",
        scope="tenant",
        allow_tenant_write=True,
    )
    with TestClient(_app(service, book)) as client:
        created = client.post(
            "/internal/v1/memories",
            headers=_headers(created_ticket),
            json=_create(scope="tenant", content="租户共享口径"),
        )
        memory_id = UUID(created.json()["id"])
        listed = client.get(
            "/internal/v1/memories",
            headers=_headers(book.issue(tenant_id=TENANT, actor_id=ACTOR, action="memory_list_user", scope="user")),
            params={"scope": "user"},
        )
        hidden = client.get(
            f"/internal/v1/memories/{memory_id}",
            headers=_headers(book.issue(
                tenant_id=TENANT,
                actor_id=ACTOR,
                action="memory_get",
                memory_id=memory_id,
                allow_tenant_write=True,
            )),
        )
        denied_update = client.put(
            f"/internal/v1/memories/{memory_id}",
            headers=_headers(book.issue(
                tenant_id=TENANT,
                actor_id=ACTOR,
                action="memory_update",
                memory_id=memory_id,
                expected_version=1,
                allow_tenant_read=True,
            )),
            json=_change(),
        )
        denied_delete = client.request(
            "DELETE",
            f"/internal/v1/memories/{memory_id}",
            headers=_headers(book.issue(
                tenant_id=TENANT,
                actor_id=ACTOR,
                action="memory_delete",
                memory_id=memory_id,
                expected_version=1,
                allow_tenant_read=True,
            )),
            json=_version(),
        )
    assert created.status_code == 200
    assert listed.status_code == 200
    assert listed.json()["items"] == []
    assert service.calls[1][0] == "list"
    assert service.calls[1][2] == "user"
    assert hidden.status_code == 404
    assert "租户共享口径" not in hidden.text
    assert denied_update.status_code == 403
    assert denied_delete.status_code == 403


def test_version_conflict_archive_and_delete_shapes(monkeypatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    service = RecordingMemory()
    book = MemoryGrantBook()
    with TestClient(_app(service, book)) as client:
        created = client.post(
            "/internal/v1/memories",
            headers=_headers(book.issue(tenant_id=TENANT, actor_id=ACTOR, action="memory_create_user", scope="user")),
            json=_create(),
        )
        memory_id = UUID(created.json()["id"])
        conflict = client.put(
            f"/internal/v1/memories/{memory_id}",
            headers=_headers(book.issue(
                tenant_id=TENANT,
                actor_id=ACTOR,
                action="memory_update",
                memory_id=memory_id,
                expected_version=9,
            )),
            json=_change(expected_version=9),
        )
        archived = client.post(
            f"/internal/v1/memories/{memory_id}/archive",
            headers=_headers(book.issue(
                tenant_id=TENANT,
                actor_id=ACTOR,
                action="memory_archive",
                memory_id=memory_id,
                expected_version=1,
            )),
            json=_version(),
        )
        removed = client.request(
            "DELETE",
            f"/internal/v1/memories/{memory_id}",
            headers=_headers(book.issue(
                tenant_id=TENANT,
                actor_id=ACTOR,
                action="memory_delete",
                memory_id=memory_id,
                expected_version=2,
            )),
            json=_version(expected_version=2),
        )
    assert conflict.status_code == 409
    assert conflict.json()["message"] == "请求无法完成"
    assert BODY not in conflict.text
    assert archived.status_code == 200
    assert archived.json()["status"] == "archived"
    assert archived.json()["content"] == BODY
    assert removed.status_code == 200
    assert removed.json()["content"] == ""
    assert removed.json()["status"] == "deleted"


def test_request_cannot_override_source_confidence_or_identity(monkeypatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    service = RecordingMemory()
    book = MemoryGrantBook()
    ticket = book.issue(tenant_id=TENANT, actor_id=ACTOR, action="memory_create_user", scope="user")
    forged = _create()
    forged["source"] = "authorized_workflow"
    forged["confidence"] = "0.10"
    forged["user_id"] = str(OTHER)
    forged["tenant_id"] = str(uuid4())
    forged["caller"] = {
        "tenant_id": str(OTHER_TENANT),
        "actor_id": str(OTHER),
        "allow_tenant_read": True,
        "allow_tenant_write": True,
    }
    with TestClient(_app(service, book)) as client:
        response = client.post("/internal/v1/memories", headers=_headers(ticket), json=forged)
        query = client.get(
            "/internal/v1/memories",
            headers=_headers(ticket),
            params={"source": "user_explicit", "confidence": "1", "actor_id": str(OTHER)},
        )
    assert response.status_code == 422
    assert query.status_code == 422
    assert service.calls == []
    assert ticket in book.pending


def test_forged_identity_does_not_replace_the_redeemed_actor(monkeypatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    service = RecordingMemory()
    book = MemoryGrantBook()
    ticket = book.issue(tenant_id=TENANT, actor_id=ACTOR, action="memory_list_user", scope="user")
    with TestClient(_app(service, book)) as client:
        response = client.get(
            "/internal/v1/memories",
            headers=_headers(ticket),
            params={"scope": "user"},
        )
    assert response.status_code == 200
    assert service.calls[0][1].tenant_id == TENANT
    assert service.calls[0][1].actor_id == ACTOR
    assert service.calls[0][1].allow_tenant_read is False
    assert service.calls[0][1].allow_tenant_write is False


def test_ticket_action_memory_and_version_must_match(monkeypatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    service = RecordingMemory()
    book = MemoryGrantBook()
    other_memory = uuid4()
    with TestClient(_app(service, book)) as client:
        create_on_update = client.put(
            f"/internal/v1/memories/{MEMORY}",
            headers=_headers(book.issue(tenant_id=TENANT, actor_id=ACTOR, action="memory_create_user", scope="user")),
            json=_change(),
        )
        update_on_delete = client.request(
            "DELETE",
            f"/internal/v1/memories/{MEMORY}",
            headers=_headers(book.issue(
                tenant_id=TENANT,
                actor_id=ACTOR,
                action="memory_update",
                memory_id=MEMORY,
                expected_version=1,
            )),
            json=_version(),
        )
        wrong_memory = client.put(
            f"/internal/v1/memories/{other_memory}",
            headers=_headers(book.issue(
                tenant_id=TENANT,
                actor_id=ACTOR,
                action="memory_update",
                memory_id=MEMORY,
                expected_version=1,
            )),
            json=_change(),
        )
        wrong_version = client.put(
            f"/internal/v1/memories/{MEMORY}",
            headers=_headers(book.issue(
                tenant_id=TENANT,
                actor_id=ACTOR,
                action="memory_update",
                memory_id=MEMORY,
                expected_version=1,
            )),
            json=_change(expected_version=2),
        )
        user_ticket_as_tenant = client.post(
            "/internal/v1/memories",
            headers=_headers(book.issue(tenant_id=TENANT, actor_id=ACTOR, action="memory_create_user", scope="user")),
            json=_create(scope="tenant"),
        )
    assert create_on_update.status_code == 401
    assert update_on_delete.status_code == 401
    assert wrong_memory.status_code == 401
    assert wrong_version.status_code == 401
    assert user_ticket_as_tenant.status_code == 401
    assert service.calls == []


def test_replay_and_unknown_ticket_are_rejected(monkeypatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    service = RecordingMemory()
    book = MemoryGrantBook()
    ticket = book.issue(tenant_id=TENANT, actor_id=ACTOR, action="memory_create_user", scope="user")
    with TestClient(_app(service, book)) as client:
        first = client.post("/internal/v1/memories", headers=_headers(ticket), json=_create())
        second = client.post("/internal/v1/memories", headers=_headers(ticket), json=_create())
        missing = client.post("/internal/v1/memories", headers=_headers("a" * 32), json=_create())
    assert first.status_code == 200
    assert second.status_code == 401
    assert missing.status_code == 401
    assert [call[0] for call in service.calls] == ["create"]


def test_java_redeem_outage_fails_closed_without_calling_memory(monkeypatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    service = RecordingMemory()
    with TestClient(_app(service, UnavailableMemoryGrants())) as client:
        response = client.post("/internal/v1/memories", headers=_headers("b" * 32), json=_create())
    assert response.status_code == 503
    assert service.calls == []
    assert "secret" not in response.text


def test_internal_failure_does_not_leak_and_route_does_not_expire(monkeypatch, caplog):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    service = RecordingMemory()
    book = MemoryGrantBook()
    service.boom = RuntimeError("postgres://agent_app:secret@db/agent sk-live " + TOKEN + " " + BODY)
    with TestClient(_app(service, book)) as client:
        response = client.post(
            "/internal/v1/memories",
            headers=_headers(book.issue(tenant_id=TENANT, actor_id=ACTOR, action="memory_create_user", scope="user")),
            json=_create(),
        )
    assert response.status_code == 500
    assert response.json()["message"] == "服务内部错误"
    assert "secret" not in response.text
    assert "sk-live" not in response.text
    assert TOKEN not in response.text
    assert BODY not in response.text
    assert "traceback" not in response.text.lower()
    assert "postgres://" not in response.text
    assert service.expired is False
    assert TOKEN not in caplog.text
    assert BODY not in caplog.text
    assert "sk-live" not in caplog.text

    source = (Path(__file__).resolve().parents[1] / "app" / "api" / "routes" / "internal_memory.py").read_text(
        encoding="utf-8"
    )
    assert "expire_due" not in source
    assert "MemoryAccessContext(" not in source
    assert "for_trusted_caller" in source
    assert "TrustedCaller" not in source
    assert "_query_context" not in source
    assert "execute(" not in source
    assert "checkpoint" not in source
    assert "agent_conversation" not in source
    mounted = []
    for route in runtime.routes:
        context = getattr(route, "include_context", None)
        if context is None:
            continue
        for child in context.included_router.routes:
            mounted.append(context.prefix + getattr(child, "path", ""))
    assert "/internal/v1/memories" in mounted
    assert "/api/v1/memories" not in mounted
    assert not any(path.startswith("/api/") and "memor" in path for path in mounted)


def test_redeem_parses_only_the_java_claim(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Memory-Ticket"] == "ticket-value-not-logged-0123456789"
        assert "tenant_id" not in str(request.url)
        return httpx.Response(200, json={"data": {
            "tenantId": str(TENANT),
            "actorId": str(ACTOR),
            "action": "memory_get",
            "scope": None,
            "allowTenantRead": False,
            "allowTenantWrite": False,
            "memoryId": str(MEMORY),
            "expectedVersion": None,
        }})

    client = JavaBackendClient("http://java.test", TOKEN, transport=httpx.MockTransport(handler))
    grant = client.redeem_memory_ticket("ticket-value-not-logged-0123456789")
    assert grant.tenant_id == TENANT
    assert grant.actor_id == ACTOR
    assert grant.memory_id == MEMORY
    assert grant.allow_tenant_write is False
    client.close()

    def bad(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": {
            "tenantId": str(TENANT),
            "actorId": str(OTHER),
            "action": "memory_create_user",
            "scope": "user",
            "allowTenantRead": False,
            "allowTenantWrite": True,
            "memoryId": None,
            "expectedVersion": None,
        }})

    widened = JavaBackendClient("http://java.test", TOKEN, transport=httpx.MockTransport(bad))
    try:
        widened.redeem_memory_ticket("ticket-value-not-logged-0123456789")
    except JavaBackendError as exc:
        assert exc.code == "unauthorized"
    else:
        raise AssertionError("widened grant")
    widened.close()

    def confirm_claim(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(200, json={"data": {
            "tenantId": str(TENANT),
            "actorId": str(ACTOR),
            "action": "memory_confirm_user",
            "scope": "user",
            "allowTenantRead": False,
            "allowTenantWrite": False,
            "memoryId": str(MEMORY),
            "expectedVersion": 1,
        }})

    confirm_client = JavaBackendClient("http://java.test", TOKEN, transport=httpx.MockTransport(confirm_claim))
    confirm_grant = confirm_client.redeem_memory_ticket("ticket-value-not-logged-0123456789")
    assert confirm_grant.action == "memory_confirm_user"
    assert confirm_grant.memory_id == MEMORY
    assert confirm_grant.expected_version == 1
    confirm_client.close()

    def unbound_confirm(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(200, json={"data": {
            "tenantId": str(TENANT),
            "actorId": str(ACTOR),
            "action": "memory_confirm_user",
            "scope": "user",
            "allowTenantRead": False,
            "allowTenantWrite": False,
            "memoryId": None,
            "expectedVersion": None,
        }})

    unbound = JavaBackendClient("http://java.test", TOKEN, transport=httpx.MockTransport(unbound_confirm))
    try:
        unbound.redeem_memory_ticket("ticket-value-not-logged-0123456789")
    except JavaBackendError as exc:
        assert exc.code == "unauthorized"
    else:
        raise AssertionError("unbound confirm grant")
    unbound.close()


def _app(service: RecordingMemory, grants: object) -> FastAPI:
    app = FastAPI()
    install_exception_handlers(app)
    app.include_router(router, prefix="/internal/v1")
    app.state.memory = service
    app.state.memory_grants = grants
    return app


def _headers(ticket: str | None = None) -> dict[str, str]:
    headers = {"X-Agent-Token": TOKEN}
    if ticket is not None:
        headers["X-Memory-Ticket"] = ticket
    return headers


def _create(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "scope": "user",
        "memory_type": "preference",
        "content": BODY,
    }
    body.update(overrides)
    return body


def _change(**overrides: object) -> dict[str, object]:
    version = overrides.pop("expected_version", 1)
    return {
        "expected_version": version,
        "content": overrides.get("content", "改成列表"),
    }


def _version(**overrides: object) -> dict[str, object]:
    return {"expected_version": overrides.get("expected_version", 1)}


def _record(**overrides: object) -> MemoryRecord:
    values: dict[str, object] = {
        "id": uuid4(),
        "tenant_id": TENANT,
        "user_id": ACTOR,
        "scope": "user",
        "memory_type": "preference",
        "content": BODY,
        "source": "user_explicit",
        "source_conversation_id": None,
        "confidence": Decimal("1.00"),
        "status": "active",
        "created_at": NOW,
        "updated_at": NOW,
        "expires_at": None,
        "deleted_at": None,
        "created_by": ACTOR,
        "updated_by": None,
        "version": 1,
        "content_sha256": "ab" * 32,
    }
    values.update(overrides)
    return MemoryRecord(**values)


def _replace(record: MemoryRecord, **overrides: object) -> MemoryRecord:
    data = {field: getattr(record, field) for field in record.__dataclass_fields__}
    data.update(overrides)
    return MemoryRecord(**data)
