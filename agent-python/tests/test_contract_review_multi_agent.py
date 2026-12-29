"""Multi-agent contract review: handoff, isolation of failures, aggregation."""

from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.agents.contract_review import multi_agent as ma
from app.agents.contract_review.builder import build_contract_review_graph
from app.agents.contract_review.model_review import REVIEW_SYSTEM_PROMPT
from app.agents.contract_review.service import ContractReviewService, ReviewFlowError, checkpoint_thread_id
from app.agents.contract_review.text import ContractChunk, build_review
from app.clients.java_backend.approval_client import ContractApprovalClient
from app.models.chat import ChatAPIError, ChatClient
from app.persistence.db_budget import current_request_budget

ROLES = {ma.PLAN_PROMPT: "plan", ma.CLAUSE_PROMPT: "clause", ma.RISK_PROMPT: "risk",
         ma.COMPLIANCE_PROMPT: "check", ma.SUMMARY_PROMPT: "summary", REVIEW_SYSTEM_PROMPT: "legacy"}

PAY = "甲方应在验收合格后三百六十日内支付全部价款。"
BREACH = "乙方每延迟一日应支付合同总价百分之十的违约金。"
SECRET = "双方对本合同内容承担保密义务。"
DOC = str(uuid4())


def _chunks(*texts: str) -> list[ContractChunk]:
    return [ContractChunk(DOC, "abc", str(uuid4()), i, t) for i, t in enumerate(texts)]


class Reader:
    def __init__(self, task, chunks):
        self.owner = (task["tenant_id"], task["file_id"])
        self.chunks = chunks

    def load_chunks(self, task):
        if (task["tenant_id"], task["file_id"]) != self.owner:
            raise ReviewFlowError(409, "知识入库尚未完成")
        return self.chunks

    def read(self, task):
        return build_review(task, [(c.document_id, c.checksum, c.chunk_index, c.content) for c in self.load_chunks(task)])


class Directory:
    def __init__(self, task):
        self.task = task

    def fetch(self, approval_id, ticket):
        if ticket != "ticket-owned-by-tenant" or approval_id != self.task["approval_id"]:
            raise ReviewFlowError(401, "未认证")
        return dict(self.task)


def _task(**changes):
    task = {k: str(uuid4()) for k in ("approval_id", "tenant_id", "contract_id", "thread_id", "file_id", "version_id")}
    task.update(status="pending", decision=None, review_mode="multi_agent")
    task.update(changes)
    return task


def _find(payload, text):
    return next((p["ref"] for p in payload["passages"] if text in p["text"]), None)


def clause_reply(payload):
    rows = [("payment", "付款", PAY), ("liability", "违约", BREACH), ("confidentiality", "保密", SECRET)]
    return {"clauses": [{"category": c, "title": t, "obligation": f"{t}义务", "ref": _find(payload, x), "excerpt": x}
                        for c, t, x in rows if _find(payload, x)]}


def risk_reply(payload):
    ids = {c["category"]: c["clause_id"] for c in payload["clauses"]}
    rows = [("low", "付款周期", "payment", PAY), ("high", "违约金", "liability", BREACH)]
    return {"risks": [{"risk_level": lv, "risk_category": cat, "risk_description": f"{cat}风险", "recommendation": "请核对",
                       "confidence": 0.8, "clause_id": ids.get(k, ""), "ref": _find(payload, x), "excerpt": x}
                      for lv, cat, k, x in rows if _find(payload, x)]}


def check_reply(payload):
    known = {"payment": ("attention", PAY), "liability": ("satisfied", BREACH), "confidentiality": ("satisfied", SECRET)}
    out = []
    for check in payload["checks"]:
        key = check["check_id"]
        status, text = known.get(key, ("missing", "\0"))
        ref = _find(payload, text)
        out.append({"check_id": key, "status": status if ref else "missing", "finding": f"{key} 结论",
                    "recommendation": "", "ref": ref or "", "excerpt": text if ref else ""})
    return {"checks": out}


DEFAULTS = {
    "plan": lambda p: {"contract_type": "服务合同", "clause_focus": "付款安排", "risk_focus": "违约金比例", "optional_checks": ["unknown"]},
    "clause": clause_reply, "risk": risk_reply, "check": check_reply,
    "summary": lambda p: {"summary": "违约金比例偏高。", "priorities": ["R2", "R99", "R1"]},
}


class Model:
    def __init__(self, **overrides):
        self.handlers = {**DEFAULTS, **overrides}
        self.calls: list[tuple[str, object]] = []

    def complete(self, *, system, user):
        role = ROLES[system]
        payload = user if role == "legacy" else json.loads(user)
        self.calls.append((role, payload))
        reply = self.handlers[role](payload)
        return reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)

    def sent(self, role):
        return [p for r, p in self.calls if r == role]


def _down(_payload):
    raise ChatAPIError("Chat 连接失败")


def _setup(model=None, chunks=None, **kwargs):
    task = kwargs.pop("task", None) or _task()
    model = model or Model()
    reader = Reader(task, chunks or _chunks(PAY, BREACH, SECRET))
    saver = MemorySaver()
    options = {"chat": model, "model_enabled": True, **kwargs}
    return ContractReviewService(Directory(task), saver, reader, **options), task, model


def _run(service, task, method="start"):
    stream = service.stream_start if method == "start" else service.stream_resume
    return dict(stream(task["approval_id"], "ticket-owned-by-tenant"))["review_ready" if method == "start" else "run_completed"]


def _review(**kwargs):
    service, task, _ = _setup(**kwargs)
    return _run(service, task)


def _agents(review):
    return {a["agent"]: a for a in review["collaboration"]["agents"]}


def test_agents_collaborate_and_replay_without_rerunning():
    service, task, model = _setup()
    review = _run(service, task)
    info = review["collaboration"]
    assert review["method"] == "model_structured" and info["status"] == "complete"
    assert [a["status"] for a in info["agents"]] == ["succeeded"] * 3
    assert model.calls[0][0] == "plan" and model.calls[1][0] == "clause" and model.calls[-1][0] == "summary"
    assert model.sent("risk")[0]["focus"] == "违约金比例"
    assert [c["clause_id"] for c in model.sent("risk")[0]["clauses"]] == ["C1", "C2", "C3"]
    # Coordinator adds the check for a category the clause agent discovered.
    assert info["coordinator"]["addedChecks"] == ["confidentiality"]
    assert _agents(review)[ma.RISK]["input"] == "clauses_and_text"

    high, merged = review["risks"]
    assert (high["risk_id"], high["risk_level"], high["clause_id"]) == ("R1", "high", "C2")
    assert merged["risk_level"] == "medium" and merged["sources"] == [ma.RISK, ma.COMPLIANCE]
    assert all(r["fileId"] == task["file_id"] and r["evidence_status"] == "verified_contract_text" for r in review["risks"])
    assert info["coordinator"]["overallRiskLevel"] == "high"
    assert info["coordinator"]["recommendation"] == "priority_review"
    assert info["coordinator"]["priorityRiskIds"] == ["R1", "R2"]
    assert [c["code"] for c in info["conflicts"]] == ["satisfied_but_high_risk"]
    assert review["findings"][0]["code"] == "multi_agent_summary"
    assert sum(f["code"] == "compliance_gap" for f in review["findings"]) == 2
    dumped = json.dumps(review)
    assert task["tenant_id"] not in dumped and task["thread_id"] not in dumped

    count = len(model.calls)
    assert _run(service, task) == review
    task.update(status="approved", decision="approved")
    assert _run(service, task, "resume")["outcome"] == "approval_approved"
    assert len(model.calls) == count


def test_downstream_agents_run_in_parallel():
    barrier = threading.Barrier(2, timeout=5)
    once = threading.Lock()

    def gated(reply):
        return lambda p: (barrier.wait(), reply(p))[1]

    def check(p):
        if once.acquire(blocking=False):
            barrier.wait()
        return check_reply(p)

    review = _review(model=Model(risk=gated(risk_reply), check=check))
    assert review["collaboration"]["status"] == "complete"


def test_clause_failure_falls_through_to_source_text():
    review = _review(model=Model(clause=_down), chunks=_chunks(PAY + "付款"))
    agents = _agents(review)
    assert review["method"] == "model_structured_partial" and review["modelReviewStatus"] == "partial"
    assert agents[ma.CLAUSE]["status"] == "failed" and agents[ma.CLAUSE]["errorCode"] == "model_error"
    assert agents[ma.RISK]["status"] == "succeeded" and agents[ma.RISK]["input"] == "contract_text"
    assert review["collaboration"]["coordinator"]["summary"].startswith("审查不完整")
    assert review["collaboration"]["coordinator"]["recommendation"] == "manual_completion"


def test_risk_failure_keeps_compliance_risks_and_keyword_hints():
    model = Model(risk=lambda p: "不是 JSON")
    review = _review(model=model)
    assert len(model.sent("risk")) == 2
    assert _agents(review)[ma.RISK]["errorCode"] == "invalid_output"
    assert [r["sources"] for r in review["risks"]] == [[ma.COMPLIANCE]]
    assert "confidentiality" in [f["code"] for f in review["findings"]]
    summary = review["modelBatchSummary"]
    assert summary["failed"] == 1 and summary["succeeded"] + 1 == summary["total"]


def test_unexpected_agent_bug_is_contained(monkeypatch):
    monkeypatch.setattr(ma._Run, "check_compliance", lambda self, state: 1 / 0)
    review = _review()
    assert _agents(review)[ma.COMPLIANCE]["errorCode"] == "internal_error"
    assert review["collaboration"]["status"] == "partial" and len(review["risks"]) == 2


def test_single_batch_failure_keeps_other_batches():
    review = _review(chunks=_chunks(PAY, BREACH), batch_chars=30,
                     model=Model(risk=lambda p: _down(p) if _find(p, PAY) else risk_reply(p)))
    agent = _agents(review)[ma.RISK]
    assert (agent["status"], agent["unitsSucceeded"], agent["unitsFailed"]) == ("partial", 1, 1)
    assert review["risks"][0]["original_text"] == BREACH


def test_truncated_output_keeps_finished_items_as_partial():
    review = _review(model=Model(risk=lambda p: json.dumps(risk_reply(p), ensure_ascii=False)[:-60]))
    agent = _agents(review)[ma.RISK]
    assert (agent["status"], agent["errorCode"], agent["acceptedItems"]) == ("partial", "incomplete_output", 1)
    assert review["collaboration"]["status"] == "partial"


def test_model_outage_skips_downstream_and_uses_keywords():
    model = Model(**{role: _down for role in DEFAULTS})
    review = _review(model=model)
    assert review["method"] == "keyword_fallback" and review["collaboration"]["status"] == "failed"
    assert _agents(review)[ma.RISK]["status"] == "skipped" and not model.sent("risk")
    assert review["collaboration"]["coordinator"]["recommendation"] == "unavailable"


def test_all_invalid_and_disabled_model_fall_back():
    def bad(_p):
        return "{}"
    assert _review(model=Model(**{role: bad for role in DEFAULTS}))["collaboration"]["errorCode"] == "agents_failed"
    service, task, model = _setup(model_enabled=False)
    review = _run(service, task)
    assert review["collaboration"]["errorCode"] == "model_unavailable" and not model.calls


def test_coordinator_model_failure_uses_rules(monkeypatch):
    review = _review(model=Model(plan=_down, summary=_down))
    info = review["collaboration"]
    assert info["status"] == "complete"
    assert (info["coordinator"]["planning"], info["coordinator"]["synthesis"]) == ("default", "rules")
    assert "confidentiality" in [c["checkId"] for c in info["complianceChecks"]]
    monkeypatch.setattr(ma._Run, "_merge", lambda *a: 1 / 0)
    assert _review()["collaboration"]["errorCode"] == "orchestration_error"


def test_conflicts_and_unverified_evidence_are_reconciled():
    def check(p):
        rows = {"payment": {"status": "missing"}, "term": {"status": "satisfied", "ref": "S1", "excerpt": "这是编造的一句话"},
                "liability": {"status": "missing"}}
        return {"checks": [{"check_id": c["check_id"], **rows[c["check_id"]]} for c in p["checks"] if c["check_id"] in rows]}

    def summary(p):
        return {"summary": "依据《民法典》第五百条应认定无效"}

    review = _review(model=Model(check=check, summary=summary))
    info = review["collaboration"]
    states = {c["checkId"]: c for c in info["complianceChecks"]}
    assert {c["status"] for c in states.values()} == {"unverified"}
    assert states["payment"]["excerpt"] == PAY and states["term"]["excerpt"] is None
    assert {c["code"] for c in info["conflicts"]} == {"missing_but_clause_found"}
    assert _agents(review)[ma.COMPLIANCE]["status"] == "partial"
    assert info["coordinator"]["synthesis"] == "rules" and "民法典" not in json.dumps(review, ensure_ascii=False)


def test_missing_check_is_unverified_when_contract_has_the_signal():
    dispute = "协商不成的，提交本合同签订地有管辖权的人民法院诉讼。"

    def check(payload):
        rows = []
        for item in payload["checks"]:
            key = item["check_id"]
            if key == "dispute":
                rows.append({"check_id": key, "status": "missing", "finding": "未见争议解决",
                             "recommendation": "请补充", "ref": "", "excerpt": ""})
            else:
                rows.append({"check_id": key, "status": "satisfied", "ref": "S1", "excerpt": PAY})
        return {"checks": rows}

    review = _review(chunks=_chunks(PAY, BREACH, dispute), model=Model(check=check, clause=lambda p: {"clauses": []}))
    states = {c["checkId"]: c["status"] for c in review["collaboration"]["complianceChecks"]}
    assert states["dispute"] == "unverified"
    assert "missing_but_signal_found" in [c["code"] for c in review["collaboration"]["conflicts"]]
    assert not any(f["code"] == "compliance_gap" and "争议解决" in f["message"] for f in review["findings"])


def test_compliance_warning_merges_same_topic_without_shared_excerpt():
    other = "违约方应赔偿对方因此遭受的损失。"

    def risk(payload):
        ref = _find(payload, BREACH)
        return {"risks": [{"risk_level": "medium", "risk_category": "违约金", "risk_description": "违约金过高",
                           "recommendation": "请核对", "confidence": 0.8, "clause_id": "C2",
                           "ref": ref, "excerpt": BREACH}]}

    def check(payload):
        rows = []
        for item in payload["checks"]:
            key = item["check_id"]
            if key == "liability":
                rows.append({"check_id": key, "status": "attention", "finding": "赔偿缺少上限",
                             "recommendation": "请补充上限", "ref": _find(payload, other) or "S1",
                             "excerpt": other if _find(payload, other) else BREACH})
            else:
                rows.append({"check_id": key, "status": "satisfied", "ref": "S1",
                             "excerpt": PAY if key == "payment" else BREACH})
        return {"checks": rows}

    review = _review(chunks=_chunks(PAY, BREACH + other), model=Model(risk=risk, check=check))
    liability = [r for r in review["risks"] if "liability" in (r.get("check_ids") or []) or r["original_text"] == BREACH]
    assert len(review["risks"]) == 1
    assert liability[0]["sources"] == [ma.RISK, ma.COMPLIANCE]
    assert liability[0]["check_ids"] == ["liability"]


def test_clean_contract_is_complete_with_no_risks():
    review = _review(chunks=_chunks(SECRET), model=Model(
        check=lambda p: {"checks": [{"check_id": c["check_id"], "status": "satisfied", "ref": "S1", "excerpt": SECRET} for c in p["checks"]]}))
    assert review["method"] == "model_structured" and review["risks"] == [] and review["excerpts"]
    assert review["collaboration"]["coordinator"]["overallRiskLevel"] == "none"


def test_evidence_location_and_sanitizing():
    batch = _chunks("甲方 应当\n按期付款", "乙方负责交付货物")
    assert ma._locate("S1", "甲方应当按期付款", batch)[1] == "甲方 应当\n按期付款"
    assert ma._locate("S1", "乙方负责交付", batch)[0] is batch[1]
    assert ma._locate("S1", "甲方必须付款", batch) is None
    assert ma._text("a\x00b\u2028c\ud800d", 20) == "a b c d"


class Retriever:
    def __init__(self, chunks, fail=False):
        self.chunks, self.fail, self.calls = chunks, fail, []

    def search(self, tenant_id, query, *, top_k, document_id):
        self.calls.append((str(tenant_id), str(document_id)))
        if self.fail:
            raise RuntimeError("down")
        foreign = SimpleNamespace(document_id=uuid4(), chunk_id=uuid4(), content="其他租户的合同")
        spoof = SimpleNamespace(document_id=uuid4(), chunk_id=_uuid(self.chunks[1]), content="伪造")
        good = SimpleNamespace(document_id=_uuid(self.chunks[0], "document_id"), chunk_id=_uuid(self.chunks[2]), content="被篡改的召回文本")
        return [foreign, spoof, good]


def _uuid(chunk, name="chunk_id"):
    return UUID(getattr(chunk, name))


def test_retrieval_is_scoped_and_never_supplies_text():
    chunks = _chunks("甲" * 25, "乙" * 25, "丙" * 25)
    retriever = Retriever(chunks)
    service, task, model = _setup(chunks=chunks, batch_chars=30, retriever=retriever)
    review = _run(service, task)
    assert review["collaboration"]["evidenceSearch"] == "rag"
    assert set(retriever.calls) == {(task["tenant_id"], DOC)}
    assert [p["text"] for p in model.sent("check")[0]["passages"]] == ["丙" * 25]
    # Full clause coverage lets a "missing" verdict stand even for a long contract.
    assert all(c["status"] == "missing" for c in review["collaboration"]["complianceChecks"])

    degraded = _review(chunks=chunks, batch_chars=30, retriever=Retriever(chunks, fail=True), model=Model(clause=_down))
    assert degraded["collaboration"]["evidenceSearch"] == "local"
    assert all(c["status"] == "unverified" for c in degraded["collaboration"]["complianceChecks"])


def test_evidence_budget_is_shared_by_all_checks():
    filler = "甲" * 200
    chunks = _chunks(PAY + filler * 2, filler * 2, filler + BREACH + filler, filler + SECRET)
    service, task, model = _setup(chunks=chunks, batch_chars=600)
    review = _run(service, task)
    first = "".join(p["text"] for p in model.sent("check")[0]["passages"])
    assert PAY in first and BREACH in first
    assert not [c for c in review["collaboration"]["conflicts"] if c["code"] == "missing_but_clause_found"]


def test_capacity_limit_is_reported_as_partial(monkeypatch):
    monkeypatch.setattr(ma, "MAX_BATCHES", 1)
    review = _review(chunks=_chunks(PAY, BREACH), batch_chars=30)
    assert review["collaboration"]["coverage"] == {"totalBatches": 2, "assignedBatches": 1}
    assert _agents(review)[ma.RISK]["errorCode"] == "capacity_limit" and review["modelReviewStatus"] == "partial"


def test_time_budget_bounds_a_hanging_model():
    seen = []

    def slow(p):
        seen.append(current_request_budget().wall_remaining_ms())
        time.sleep(0.5)
        raise ChatAPIError("x")

    review = _review(model=Model(risk=slow), multi_agent_budget_seconds=0.6)
    assert seen and seen[0] <= 600
    assert _agents(review)[ma.RISK]["errorCode"] == "timeout"
    assert current_request_budget() is None


def test_real_chat_client_honours_stage_budget():
    def handler(request):
        return httpx.Response(503)

    chat = ChatClient(api_key="k", base_url="http://model.invalid/v1", client=httpx.Client(transport=httpx.MockTransport(handler)), sleeper=lambda s: None)
    assert _review(model=chat)["collaboration"]["errorCode"] == "agents_failed"


def test_other_tenant_cannot_start_or_read():
    service, task, model = _setup()
    with pytest.raises(ReviewFlowError):
        list(service.stream_start(task["approval_id"], "ticket-of-other-tenant"))
    intruder = dict(task, tenant_id=str(uuid4()))
    other = ContractReviewService(Directory(intruder), service._graph.checkpointer, service._reader, chat=model, model_enabled=True)
    with pytest.raises(ReviewFlowError):
        _run(other, intruder)
    assert not model.calls
    key = {"configurable": {"thread_id": checkpoint_thread_id(task["tenant_id"], task["thread_id"])}}
    assert not build_contract_review_graph(service._graph.checkpointer).get_state(key).values


def test_default_mode_keeps_single_agent_path():
    task = _task()
    del task["review_mode"]
    chunks = _chunks(PAY)
    legacy = {"risks": [{"risk_level": "low", "risk_category": "付款", "risk_description": "周期长", "original_text": PAY,
                         "chunk_id": chunks[0].chunk_id, "chunk_index": 0, "confidence": 0.5}]}
    service, task, model = _setup(task=task, chunks=chunks, model=Model(legacy=lambda p: legacy))
    review = _run(service, task)
    assert [r for r, _ in model.calls] == ["legacy"]
    assert "collaboration" not in review and "sources" not in review["risks"][0]
    with pytest.raises(ReviewFlowError):
        _review(task=_task(review_mode="swarm"))


def test_java_snapshot_carries_review_mode():
    client = ContractApprovalClient("http://java.invalid", "t")
    client._http = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"data": {"approvalId": "a", "reviewMode": "multi_agent"}})))
    assert client.fetch("a", "ticket")["review_mode"] == "multi_agent"
