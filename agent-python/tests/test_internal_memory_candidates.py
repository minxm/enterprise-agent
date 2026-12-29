from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from app.core.config import settings
from app.memory.service import MemoryCandidate
from tests.memory_grants import MemoryGrantBook
from tests.test_internal_memory import ACTOR, TENANT, TOKEN, RecordingMemory, _app, _headers

NOW = datetime(2026, 1, 2, tzinfo=timezone.utc)
CONVERSATION = UUID("00000000-0000-4000-8000-00000000c391")


class CandidateMemory(RecordingMemory):
    def __init__(self) -> None:
        super().__init__()
        self.candidates: list[MemoryCandidate] = []

    def store_candidates(self, ctx, *, scope, proposals, source_conversation_id):
        self.calls.append(("store_candidates", ctx, scope, proposals, source_conversation_id))
        stored = []
        for memory_type, content in proposals:
            item = MemoryCandidate(
                id=uuid4(),
                tenant_id=ctx.tenant_id,
                user_id=ctx.actor_id,
                scope=scope,
                memory_type=memory_type,
                content=content,
                source="model_extract",
                source_conversation_id=source_conversation_id,
                status="pending",
                created_at=NOW,
                updated_at=NOW,
                created_by=ctx.actor_id,
                updated_by=None,
                version=1,
                content_sha256="a" * 64,
                confirmed_memory_id=None,
            )
            stored.append(item)
            self.candidates.append(item)
        return tuple(stored)

    def list_candidates(self, ctx, *, scope=None):
        self.calls.append(("list_candidates", ctx, scope))
        return tuple(self.candidates)


class _Chat:
    def complete(self, *, system: str, user: str) -> str:
        del system, user
        return '{"candidates":[{"memory_type":"preference","content":"以后优先使用表格"},{"memory_type":"contract_amount","content":"金额"}]}'


def test_extract_stores_candidates_and_does_not_create_memory(monkeypatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    service = CandidateMemory()
    book = MemoryGrantBook()
    ticket = book.issue(tenant_id=TENANT, actor_id=ACTOR, action="memory_candidate_create_user", scope="user")
    app = _app(service, book)
    app.state.memory_chat = _Chat()
    with TestClient(app) as client:
        response = client.post(
            "/internal/v1/memory-candidates/extract",
            headers=_headers(ticket),
            json={
                "scope": "user",
                "conversation_id": str(CONVERSATION),
                "messages": [{"role": "user", "content": "以后优先使用表格"}],
            },
        )
    assert response.status_code == 200
    body = response.json()
    assert body["items"][0]["status"] == "pending"
    assert body["items"][0]["content"] == "以后优先使用表格"
    assert "tenant_id" not in body["items"][0]
    assert [call[0] for call in service.calls] == ["store_candidates"]
    assert service.records == {}


def test_extract_without_model_does_not_write(monkeypatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    service = CandidateMemory()
    book = MemoryGrantBook()
    ticket = book.issue(tenant_id=TENANT, actor_id=ACTOR, action="memory_candidate_create_user", scope="user")
    with TestClient(_app(service, book)) as client:
        response = client.post(
            "/internal/v1/memory-candidates/extract",
            headers=_headers(ticket),
            json={
                "scope": "user",
                "conversation_id": str(CONVERSATION),
                "messages": [{"role": "user", "content": "以后优先使用表格"}],
            },
        )
    assert response.status_code == 503
    assert service.calls == []


def test_create_memory_grant_cannot_extract_a_candidate(monkeypatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    service = CandidateMemory()
    book = MemoryGrantBook()
    ticket = book.issue(tenant_id=TENANT, actor_id=ACTOR, action="memory_create_user", scope="user")
    app = _app(service, book)
    app.state.memory_chat = _Chat()
    with TestClient(app) as client:
        response = client.post(
            "/internal/v1/memory-candidates/extract",
            headers=_headers(ticket),
            json={
                "scope": "user",
                "conversation_id": str(CONVERSATION),
                "messages": [{"role": "user", "content": "以后优先使用表格"}],
            },
        )
    assert response.status_code == 401
    assert service.calls == []


def test_list_grant_cannot_confirm_or_reject_a_candidate(monkeypatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    service = CandidateMemory()
    book = MemoryGrantBook()
    list_ticket = book.issue(tenant_id=TENANT, actor_id=ACTOR, action="memory_list_user", scope="user")
    candidate_id = uuid4()
    with TestClient(_app(service, book)) as client:
        confirm = client.post(
            f"/internal/v1/memory-candidates/{candidate_id}/confirm",
            headers=_headers(list_ticket),
            json={"expected_version": 1},
        )
        reject_ticket = book.issue(tenant_id=TENANT, actor_id=ACTOR, action="memory_list_user", scope="user")
        reject = client.post(
            f"/internal/v1/memory-candidates/{candidate_id}/reject",
            headers=_headers(reject_ticket),
            json={"expected_version": 1},
        )
        create_ticket = book.issue(
            tenant_id=TENANT, actor_id=ACTOR, action="memory_candidate_create_user", scope="user"
        )
        create_confirm = client.post(
            f"/internal/v1/memory-candidates/{candidate_id}/confirm",
            headers=_headers(create_ticket),
            json={"expected_version": 1},
        )
        wrong = book.issue(
            tenant_id=TENANT,
            actor_id=ACTOR,
            action="memory_confirm_user",
            scope="user",
            memory_id=uuid4(),
            expected_version=1,
        )
        wrong_confirm = client.post(
            f"/internal/v1/memory-candidates/{candidate_id}/confirm",
            headers=_headers(wrong),
            json={"expected_version": 1},
        )
    assert confirm.status_code == 401
    assert reject.status_code == 401
    assert create_confirm.status_code == 401
    assert wrong_confirm.status_code == 401
    assert service.calls == []
