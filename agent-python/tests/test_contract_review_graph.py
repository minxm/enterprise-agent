"""Contract review interrupt, resume, rejection, and SSE."""

from __future__ import annotations

import json
import threading
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

from app.agents.contract_review.builder import build_contract_review_graph
from app.agents.contract_review.service import ContractReviewService, ReviewFlowError, checkpoint_thread_id
from app.core.config import settings
from app.main import create_app


class Directory:
    def __init__(self, task: dict):
        self.task = dict(task)
        self.tickets = {task["ticket"]}

    def fetch(self, approval_id: str, ticket: str) -> dict:
        if ticket not in self.tickets or approval_id != self.task["approval_id"]:
            raise ReviewFlowError(401, "未认证")
        return dict(self.task)


def _task(**changes) -> dict:
    task = {
        "approval_id": str(uuid4()),
        "tenant_id": str(uuid4()),
        "contract_id": str(uuid4()),
        "thread_id": str(uuid4()),
        "status": "pending",
        "decision": None,
        "ticket": "day108-review-ticket-0001",
    }
    task.update(changes)
    return task


def _events(service: ContractReviewService, method: str, task: dict):
    stream = service.stream_start if method == "start" else service.stream_resume
    return list(stream(task["approval_id"], task["ticket"]))


def _service(task: dict) -> tuple[ContractReviewService, Directory, MemorySaver]:
    directory = Directory(task)
    saver = MemorySaver()
    return ContractReviewService(directory, saver), directory, saver


class BoundText:
    def read(self, task: dict) -> dict:
        return {
            "contractId": task["contract_id"],
            "fileId": task["file_id"],
            "versionId": task["version_id"],
            "documentId": "doc-1",
            "checksum": "abc",
            "source": "ingested_document",
            "chunkCount": 1,
            "excerpts": [{"chunkIndex": 0, "text": "Payment term is clause three."}],
            "findings": [{"code": "payment_term", "message": "入库文本包含付款条款。"}],
        }


def test_bound_file_review_is_structured_and_resume_does_not_repeat_it():
    task = _task(file_id=str(uuid4()), version_id=str(uuid4()))
    directory = Directory(task)
    saver = MemorySaver()
    service = ContractReviewService(directory, saver, BoundText())
    events = _events(service, "start", task)
    assert [name for name, _ in events] == ["run_started", "review_ready", "approval_required"]
    review = events[1][1]
    assert review["source"] == "ingested_document"
    assert review["fileId"] == task["file_id"]
    assert review["versionId"] == task["version_id"]
    assert review["contractId"] == task["contract_id"]
    restarted = ContractReviewService(directory, saver, BoundText())
    again = _events(restarted, "start", task)
    assert again[1][1] == review
    directory.task["status"] = "approved"
    directory.task["decision"] = "approved"
    completed = _events(restarted, "resume", task)
    assert completed[-1][1]["applied"] == 1
    repeated = _events(restarted, "resume", task)
    assert repeated[-1][1]["applied"] == 1


class CountingFences:
    def __init__(self) -> None:
        self.threads: list[str] = []

    def next_fence(self, tenant, thread: str) -> int:
        self.threads.append(thread)
        return len(self.threads)


def test_fence_is_allocated_only_when_the_graph_writes():
    task = _task(file_id=str(uuid4()), version_id=str(uuid4()))
    directory = Directory(task)
    saver = MemorySaver()
    fences = CountingFences()
    service = ContractReviewService(directory, saver, BoundText(), fences)
    _events(service, "start", task)
    _events(service, "start", task)
    directory.task["status"] = "approved"
    directory.task["decision"] = "approved"
    _events(service, "resume", task)
    _events(service, "resume", task)
    expected = checkpoint_thread_id(task["tenant_id"], task["thread_id"])
    assert fences.threads == [expected, expected]


def test_graph_interrupts_and_checkpoint_keeps_the_pending_task():
    task = _task()
    service, _, saver = _service(task)
    events = _events(service, "start", task)
    assert [name for name, _ in events] == ["run_started", "approval_required"]
    saved = build_contract_review_graph(saver).get_state(
        {"configurable": {"thread_id": checkpoint_thread_id(task["tenant_id"], task["thread_id"])}}
    )
    assert saved.next == ("human_gate",)
    assert saved.interrupts
    assert saved.values["approval_id"] == task["approval_id"]
    assert saved.values["tenant_id"] == task["tenant_id"]
    assert "thread_id" not in events[1][1]


def test_approved_resume_runs_the_approval_branch_once():
    task = _task()
    service, directory, _ = _service(task)
    _events(service, "start", task)
    directory.task["status"] = "approved"
    directory.task["decision"] = "approved"
    first = _events(service, "resume", task)
    second = _events(service, "resume", task)
    assert first[-1][1]["outcome"] == "approval_approved"
    assert first[-1][1]["branch"] == "approved"
    assert first[-1][1]["applied"] == 1
    assert second[-1][1]["applied"] == 1


def test_rejected_resume_uses_the_rejection_branch():
    task = _task()
    service, directory, _ = _service(task)
    _events(service, "start", task)
    directory.task["status"] = "rejected"
    directory.task["decision"] = "rejected"
    events = _events(service, "resume", task)
    assert [name for name, _ in events] == ["run_resumed", "approval_completed", "run_completed"]
    assert events[-1][1] == {
        "approval_id": task["approval_id"],
        "outcome": "approval_rejected",
        "branch": "rejected",
        "applied": 1,
    }


def test_resume_rejects_a_different_tenant_without_applying_the_decision():
    task = _task()
    service, directory, saver = _service(task)
    _events(service, "start", task)
    original_tenant = task["tenant_id"]
    directory.task["tenant_id"] = str(uuid4())
    directory.task["status"] = "approved"
    directory.task["decision"] = "approved"
    with pytest.raises(ReviewFlowError) as caught:
        _events(service, "resume", task)
    assert caught.value.status_code == 404
    saved = build_contract_review_graph(saver).get_state(
        {"configurable": {"thread_id": checkpoint_thread_id(original_tenant, task["thread_id"])}}
    )
    assert saved.interrupts
    assert saved.values.get("applied", 0) == 0


def test_concurrent_resume_applies_one_side_effect():
    task = _task()
    service, directory, _ = _service(task)
    _events(service, "start", task)
    directory.task["status"] = "approved"
    directory.task["decision"] = "approved"
    barrier = threading.Barrier(2)
    results = []

    def resume():
        barrier.wait()
        results.append(_events(service, "resume", task))

    threads = [threading.Thread(target=resume) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(results) == 2
    assert [item[-1][1]["applied"] for item in results] == [1, 1]


def test_resume_ignores_a_client_approved_flag_and_follows_java():
    task = _task()
    service, directory, _ = _service(task)
    _events(service, "start", task)
    directory.task["status"] = "rejected"
    directory.task["decision"] = "rejected"
    events = _events(service, "resume", task)
    assert events[-1][1]["branch"] == "rejected"


def test_http_resume_rejects_client_decision_and_hides_the_thread():
    task = _task()
    service, directory, _ = _service(task)
    settings.enterprise_infra_enabled = False
    app = create_app()
    previous = settings.agent_internal_token
    settings.agent_internal_token = "day108-http-token"
    try:
        with TestClient(app) as client:
            app.state.contract_review = service
            denied = client.post(
                "/internal/v1/contract-reviews/resume",
                json={"approvalId": task["approval_id"], "actorTicket": task["ticket"], "approved": True},
                headers={"X-Agent-Token": "day108-http-token"},
            )
            assert denied.status_code == 422
            missing = client.post(
                "/internal/v1/contract-reviews/start",
                json={"approvalId": task["approval_id"], "actorTicket": task["ticket"]},
            )
            assert missing.status_code == 401
            started = client.post(
                "/internal/v1/contract-reviews/start",
                json={"approvalId": task["approval_id"], "actorTicket": task["ticket"], "threadId": task["thread_id"]},
                headers={"X-Agent-Token": "day108-http-token"},
            )
            assert started.status_code == 422
            response = client.post(
                "/internal/v1/contract-reviews/start",
                json={"approvalId": task["approval_id"], "actorTicket": task["ticket"]},
                headers={"X-Agent-Token": "day108-http-token"},
            )
            assert response.status_code == 200
            assert "approval_required" in response.text
            assert task["thread_id"] not in response.text
            directory.task["status"] = "approved"
            directory.task["decision"] = "approved"
            resumed = client.post(
                "/internal/v1/contract-reviews/resume",
                json={"approvalId": task["approval_id"], "actorTicket": task["ticket"]},
                headers={"X-Agent-Token": "day108-http-token"},
            )
            assert resumed.status_code == 200
            names = [line.removeprefix("event: ") for line in resumed.text.splitlines() if line.startswith("event: ")]
            assert names == ["run_resumed", "approval_completed", "run_completed"]
            payload = json.loads([line.removeprefix("data: ") for line in resumed.text.splitlines() if line.startswith("data: ")][-1])
            assert payload["outcome"] == "approval_approved"
            assert payload["applied"] == 1
    finally:
        settings.agent_internal_token = previous
