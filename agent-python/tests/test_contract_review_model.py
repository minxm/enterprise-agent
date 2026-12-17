"""Model structured review, evidence checks, and keyword fallback."""

from __future__ import annotations

import json
from uuid import uuid4

from langgraph.checkpoint.memory import MemorySaver

from app.agents.contract_review.builder import build_contract_review_graph
from app.agents.contract_review.model_review import plan_batches
from app.agents.contract_review.service import ContractReviewService, ReviewFlowError, checkpoint_thread_id
from app.agents.contract_review.text import ContractChunk, build_review
from app.core.config import Settings
from app.documents.extract import extract_document
from app.knowledge.chunking import chunk_text
from app.models.chat import ChatAPIError
from test_contract_review_graph import BoundText, Directory, _events, _task


def test_model_switch_defaults_off():
    assert Settings.model_fields["contract_review_model_enabled"].default is False


class Chat:
    def __init__(self, responder) -> None:
        self.calls = 0
        self.prompts: list[str] = []
        self._responder = responder

    def complete(self, *, system: str, user: str) -> str:
        self.calls += 1
        self.prompts.append(user)
        return self._responder(user)


class BatchScriptChat:
    def __init__(self, script: dict[int, list[object]]) -> None:
        self.script = script
        self.calls: list[tuple[int, int]] = []
        self.attempts: dict[int, int] = {}

    def complete(self, *, system: str, user: str) -> str:
        batch = int(user.split("批次 ", 1)[1].split("/", 1)[0])
        attempt = self.attempts.get(batch, 0)
        self.attempts[batch] = attempt + 1
        self.calls.append((batch, attempt + 1))
        responses = self.script[batch]
        response = responses[min(attempt, len(responses) - 1)]
        if isinstance(response, Exception):
            raise response
        assert isinstance(response, str)
        return response


class Chunks:
    def __init__(self, chunks: list[ContractChunk]) -> None:
        self.chunks = chunks
        self.loads = 0
        self.reads = 0

    def load_chunks(self, task: dict) -> list[ContractChunk]:
        self.loads += 1
        if not self.chunks:
            raise ReviewFlowError(409, "知识入库尚未完成")
        return list(self.chunks)

    def read(self, task: dict) -> dict:
        self.reads += 1
        rows = [(item.document_id, item.checksum, item.chunk_index, item.content) for item in self.chunks]
        return build_review(task, rows)


def _chunk(text: str, index: int = 0, chunk_id: str | None = None) -> ContractChunk:
    return ContractChunk("doc-1", "abc", chunk_id or str(uuid4()), index, text)


def _risk(chunk: ContractChunk, **changes) -> dict:
    body = {
        "risk_level": "medium",
        "risk_category": "payment",
        "clause_name": "Payment",
        "risk_description": "付款条款需要人工核对",
        "original_text": chunk.content,
        "chunk_id": chunk.chunk_id,
        "chunk_index": chunk.chunk_index,
        "recommendation": "核对付款节点",
        "confidence": 0.8,
        "evidence_status": "verified_contract_text",
        "fileId": "forged-file",
        "versionId": "forged-version",
        "legal_basis": "民法典第577条",
    }
    body.update(changes)
    return body


def _reasons(**overrides) -> dict[str, int]:
    body = {
        "chunk_not_found": 0,
        "chunk_index_mismatch": 0,
        "excerpt_not_contiguous": 0,
        "other": 0,
    }
    body.update(overrides)
    return body


def _success_batch(index: int, parsed: int, verified: int, rejected: int, retries: int = 0, **reasons) -> dict:
    assert parsed == verified + rejected
    return {
        "batch_index": index,
        "status": "success",
        "parsed_risk_count": parsed,
        "verified_risk_count": verified,
        "rejected_risk_count": rejected,
        "structure_retry_count": retries,
        "reject_reasons": _reasons(**reasons),
    }


def _failed_batch(index: int, retries: int = 0) -> dict:
    return {
        "batch_index": index,
        "status": "failed",
        "parsed_risk_count": None,
        "verified_risk_count": None,
        "rejected_risk_count": None,
        "structure_retry_count": retries,
        "reject_reasons": None,
    }


def _summary(total: int, succeeded: int, failed: int, batches: list[dict]) -> dict:
    return {"total": total, "succeeded": succeeded, "failed": failed, "batches": batches}


def _assert_batch_arithmetic(summary: dict) -> None:
    assert summary["succeeded"] + summary["failed"] == summary["total"]
    assert len(summary["batches"]) == summary["total"]
    for row in summary["batches"]:
        if row["status"] == "failed":
            assert row["parsed_risk_count"] is None
            assert row["verified_risk_count"] is None
            assert row["rejected_risk_count"] is None
            assert row["reject_reasons"] is None
            continue
        assert row["parsed_risk_count"] == row["verified_risk_count"] + row["rejected_risk_count"]
        assert sum(row["reject_reasons"].values()) == row["rejected_risk_count"]


def _service(task, reader, chat, *, enabled=True, batch=6000):
    directory = Directory(task)
    saver = MemorySaver()
    service = ContractReviewService(
        directory,
        saver,
        reader,
        chat=chat,
        model_enabled=enabled,
        batch_chars=batch,
    )
    return service, directory, saver


def _review(service, task):
    events = _events(service, "start", task)
    assert [name for name, _ in events] == ["run_started", "review_ready", "approval_required"]
    return events[1][1]


def test_disabled_switch_keeps_the_keyword_review_and_does_not_call_the_model():
    task = _task(file_id=str(uuid4()), version_id=str(uuid4()))
    chat = Chat(lambda _user: "should-not-run")
    service, _, _ = _service(task, BoundText(), chat, enabled=False)
    review = _review(service, task)
    assert chat.calls == 0
    assert "method" not in review
    assert review["source"] == "ingested_document"
    assert review["findings"] == [{"code": "payment_term", "message": "入库文本包含付款条款。"}]
    direct = build_review(task, [("doc-1", "abc", 0, "Payment term is clause three.")])
    assert "method" not in direct


def test_valid_model_risk_is_stored_with_snapshot_identifiers():
    task = _task(file_id=str(uuid4()), version_id=str(uuid4()))
    chunk = _chunk("Payment term is clause three.")
    chat = Chat(lambda _user: json.dumps({"risks": [_risk(chunk)]}))
    service, directory, saver = _service(task, Chunks([chunk]), chat)
    review = _review(service, task)
    assert review["method"] == "model_structured"
    assert review["fileId"] == task["file_id"]
    assert review["versionId"] == task["version_id"]
    assert review["contractId"] == task["contract_id"]
    assert review["risks"][0]["original_text"] == chunk.content
    assert review["risks"][0]["fileId"] == task["file_id"]
    assert review["risks"][0]["evidence_status"] == "verified_contract_text"
    assert "legal_basis" not in review["risks"][0]
    assert "forged-file" not in json.dumps(review)
    assert review["findings"][0]["code"] == "ingested_text"
    assert review["findings"][1]["code"] == "model_risk"
    assert review["modelReviewStatus"] == "complete"
    assert review["modelBatchSummary"] == _summary(1, 1, 0, [_success_batch(1, 1, 1, 0)])
    saved = build_contract_review_graph(saver).get_state(
        {"configurable": {"thread_id": checkpoint_thread_id(task["tenant_id"], task["thread_id"])}}
    )
    assert saved.next == ("human_gate",)
    directory.task["status"] = "approved"
    directory.task["decision"] = "approved"
    completed = _events(service, "resume", task)
    assert completed[-1][1]["applied"] == 1
    assert chat.calls == 1


def test_restart_and_resume_do_not_call_the_model_again():
    task = _task(file_id=str(uuid4()), version_id=str(uuid4()))
    chunk = _chunk("Payment term is clause three.")
    chat = Chat(lambda _user: json.dumps({"risks": [_risk(chunk)]}))
    reader = Chunks([chunk])
    service, directory, saver = _service(task, reader, chat)
    first = _review(service, task)
    restarted = ContractReviewService(
        directory, saver, reader, chat=chat, model_enabled=True, batch_chars=6000
    )
    again = _review(restarted, task)
    assert again == first
    assert chat.calls == 1
    directory.task["status"] = "rejected"
    directory.task["decision"] = "rejected"
    resumed = _events(restarted, "resume", task)
    assert resumed[-1][1]["branch"] == "rejected"
    assert chat.calls == 1
    assert reader.loads == 1


def test_bad_excerpt_chunk_identity_and_schema_fall_back():
    text = "Payment term is clause three."
    cases = [
        {"original_text": "this sentence is not in the contract"},
        {"chunk_id": str(uuid4())},
        {"chunk_index": 4},
        {"original_text": ""},
        {"confidence": 1.5},
        {"evidence_status": "verified_contract_text", "original_text": "   "},
    ]
    for changes in cases:
        task = _task(file_id=str(uuid4()), version_id=str(uuid4()))
        chunk = _chunk(text)
        chat = Chat(lambda _user, payload=changes, current=chunk: json.dumps({"risks": [_risk(current, **payload)]}))
        reader = Chunks([chunk])
        service, _, _ = _service(task, reader, chat)
        review = _review(service, task)
        assert review["method"] == "keyword_fallback"
        assert "risks" not in review
        assert "this sentence is not in the contract" not in json.dumps(review)
        assert reader.reads == 1


def test_invalid_json_and_request_failure_fall_back_without_leaking_the_error():
    task = _task(file_id=str(uuid4()), version_id=str(uuid4()))
    chunk = _chunk("Payment term is clause three.")

    def broken(_user: str) -> str:
        raise ChatAPIError("SECRET-MODEL-BODY")

    for responder in (lambda _user: "not-json", broken):
        chat = Chat(responder)
        service, _, _ = _service(task, Chunks([chunk]), chat)
        events = _events(service, "start", task)
        rendered = json.dumps(events, ensure_ascii=False)
        assert events[1][1]["method"] == "keyword_fallback"
        assert "SECRET-MODEL-BODY" not in rendered
        assert "not-json" not in rendered


def test_mixed_risks_keep_only_verified_quotes_and_drop_invented_law():
    task = _task(file_id=str(uuid4()), version_id=str(uuid4()))
    chunk = _chunk("Payment term is clause three.")
    invented = _risk(
        chunk,
        original_text="根据民法典应当承担违约责任",
        clause_name="不存在的条款",
        risk_description="根据民法典第577条，付款过短",
    )
    valid = _risk(chunk, risk_description="根据民法典第577条，付款过短", clause_name="不存在的条款")

    def respond(_user: str) -> str:
        return json.dumps({"risks": [invented, valid]})

    service, _, _ = _service(task, Chunks([chunk]), Chat(respond))
    review = _review(service, task)
    assert review["method"] == "model_structured"
    assert len(review["risks"]) == 1
    assert review["risks"][0]["original_text"] == chunk.content
    assert review["risks"][0]["clause_name"] == ""
    assert review["risks"][0]["risk_description"] == "风险说明超出合同原文，未采信摘录之外的法律依据。"
    assert "民法典" not in json.dumps(review, ensure_ascii=False)
    assert "不存在的条款" not in json.dumps(review, ensure_ascii=False)


def test_unsupported_only_output_falls_back():
    task = _task(file_id=str(uuid4()), version_id=str(uuid4()))
    chunk = _chunk("Payment term is clause three.")
    payload = _risk(chunk, evidence_status="unsupported", original_text="")
    chat = Chat(lambda _user: json.dumps({"risks": [payload]}))
    service, _, _ = _service(task, Chunks([chunk]), chat)
    review = _review(service, task)
    assert review["method"] == "keyword_fallback"


def test_batches_cover_every_chunk_and_cannot_quote_another_batch():
    first = _chunk("alpha payment clause one.", 0)
    second = _chunk("beta confidentiality clause.", 1)
    third = _chunk("gamma liability clause end.", 2)
    chunks = [first, second, third]
    chat = Chat(lambda user: _quote_visible(user, chunks))
    task = _task(file_id=str(uuid4()), version_id=str(uuid4()))
    service, _, _ = _service(task, Chunks(chunks), chat, batch=40)
    review = _review(service, task)
    assert chat.calls == 3
    assert {item["chunk_id"] for item in review["risks"]} == {first.chunk_id, second.chunk_id, third.chunk_id}
    for prompt, chunk in zip(chat.prompts, chunks, strict=True):
        assert chunk.chunk_id in prompt
        assert chunk.content in prompt
        for other in chunks:
            if other is not chunk:
                assert other.content not in prompt
    foreign = _chunk("other file sentence.", 9, str(uuid4()))
    assert foreign.content not in json.dumps(review)
    assert review["modelBatchSummary"] == _summary(
        3,
        3,
        0,
        [
            _success_batch(1, 1, 1, 0),
            _success_batch(2, 2, 1, 1, chunk_not_found=1),
            _success_batch(3, 2, 1, 1, chunk_not_found=1),
        ],
    )


def test_txt_chunks_enter_model_review_and_quotes_remain_bound_to_their_chunk():
    lines = [f"第{i:03d}条付款：甲方应支付人民币{1000 + i}元，乙方按期交付。" for i in range(100)]
    raw_text = "\r\n".join(lines)
    extracted = extract_document(b"\xef\xbb\xbf" + raw_text.encode("utf-8"), "txt")
    text_chunks = chunk_text(extracted.text)
    chunks = [
        _chunk(item.content, index=item.chunk_index)
        for item in text_chunks
    ]
    chosen, excerpt = next(
        (chunk, line)
        for chunk in chunks
        for line in lines
        if line in chunk.content and sum(line in other.content for other in chunks) == 1
    )
    task = _task(file_id=str(uuid4()), version_id=str(uuid4()))

    valid_chat = Chat(lambda _user: json.dumps({"risks": [_risk(chosen, original_text=excerpt)]}, ensure_ascii=False))
    valid_service, _, _ = _service(task, Chunks(chunks), valid_chat)
    valid_review = _review(valid_service, task)

    assert valid_review["method"] == "model_structured"
    assert valid_review["chunkCount"] == len(text_chunks)
    assert valid_review["risks"][0]["chunk_id"] == chosen.chunk_id
    assert valid_review["risks"][0]["chunk_index"] == chosen.chunk_index
    assert valid_review["risks"][0]["original_text"] == excerpt
    assert excerpt in chosen.content

    wrong_chunk = next(chunk for chunk in chunks if chunk.chunk_id != chosen.chunk_id)
    invalid_chat = Chat(
        lambda _user: json.dumps(
            {"risks": [_risk(wrong_chunk, original_text=excerpt)]},
            ensure_ascii=False,
        )
    )
    invalid_service, _, _ = _service(task, Chunks(chunks), invalid_chat)
    invalid_review = _review(invalid_service, task)

    assert invalid_review["method"] == "keyword_fallback"
    assert "risks" not in invalid_review


def test_schema_failure_gets_one_extra_attempt_and_can_finish_completely():
    task = _task(file_id=str(uuid4()), version_id=str(uuid4()))
    chunk = _chunk("Payment clause text.")
    invalid = _risk(chunk, risk_level="critical")
    valid = _risk(chunk)
    chat = BatchScriptChat(
        {1: [json.dumps({"risks": [invalid]}), json.dumps({"risks": [valid]})]}
    )
    service, _, _ = _service(task, Chunks([chunk]), chat)

    review = _review(service, task)

    assert chat.calls == [(1, 1), (1, 2)]
    assert review["method"] == "model_structured"
    assert review["modelReviewStatus"] == "complete"
    assert review["modelBatchSummary"] == _summary(1, 1, 0, [_success_batch(1, 1, 1, 0, retries=1)])
    assert len(review["risks"]) == 1


def test_failed_middle_batch_continues_and_keeps_all_other_verified_risks(caplog):
    task = _task(file_id=str(uuid4()), version_id=str(uuid4()))
    first = _chunk("Payment clause text.", 0)
    middle = _chunk("Second payment text.", 1)
    last = _chunk("Final payment text.", 2)
    invalid = _risk(middle, risk_level="private-schema-value")
    chat = BatchScriptChat(
        {
            1: [json.dumps({"risks": [_risk(first)]})],
            2: [json.dumps({"risks": [invalid]}), json.dumps({"risks": [invalid]})],
            3: [json.dumps({"risks": [_risk(last)]})],
        }
    )
    service, _, _ = _service(task, Chunks([first, middle, last]), chat, batch=20)

    review = _review(service, task)

    assert chat.calls == [(1, 1), (2, 1), (2, 2), (3, 1)]
    assert review["method"] == "model_structured_partial"
    assert review["modelReviewStatus"] == "partial"
    assert review["modelBatchSummary"] == _summary(
        3,
        2,
        1,
        [
            _success_batch(1, 1, 1, 0),
            _failed_batch(2, retries=1),
            _success_batch(3, 1, 1, 0),
        ],
    )
    assert {risk["chunk_id"] for risk in review["risks"]} == {first.chunk_id, last.chunk_id}
    assert middle.chunk_id not in json.dumps(review)
    assert "retries=1 status=failed error=schema fields=risk_level" in caplog.text
    assert first.chunk_id not in caplog.text
    assert first.content not in caplog.text
    assert "private-schema-value" not in caplog.text


def test_all_batches_failing_schema_validation_keeps_keyword_fallback_distinct():
    task = _task(file_id=str(uuid4()), version_id=str(uuid4()))
    first = _chunk("Payment clause text.", 0)
    second = _chunk("Second payment text.", 1)
    invalid_first = _risk(first, risk_level="critical")
    invalid_second = _risk(second, risk_level="critical")
    chat = BatchScriptChat(
        {
            1: [json.dumps({"risks": [invalid_first]})] * 2,
            2: [json.dumps({"risks": [invalid_second]})] * 2,
        }
    )
    reader = Chunks([first, second])
    service, _, _ = _service(task, reader, chat, batch=20)

    review = _review(service, task)

    assert review["method"] == "keyword_fallback"
    assert review["modelReviewStatus"] == "failed"
    assert review["modelBatchSummary"] == _summary(2, 0, 2, [_failed_batch(1, retries=1), _failed_batch(2, retries=1)])
    assert "risks" not in review
    assert all(finding["code"] != "model_risk" for finding in review["findings"])
    assert chat.calls == [(1, 1), (1, 2), (2, 1), (2, 2)]
    assert reader.reads == 1


def test_excerpt_from_another_chunk_is_rejected_even_inside_the_same_batch():
    task = _task(file_id=str(uuid4()), version_id=str(uuid4()))
    first = _chunk("Payment clause text.", 0)
    second = _chunk("Second payment text.", 1)
    wrong_chunk = _risk(second, original_text=first.content)
    chat = Chat(lambda _user: json.dumps({"risks": [wrong_chunk]}))
    reader = Chunks([first, second])
    service, _, _ = _service(task, reader, chat, batch=100)

    review = _review(service, task)

    assert review["method"] == "keyword_fallback"
    assert review["modelBatchSummary"] == _summary(
        1, 1, 0, [_success_batch(1, 1, 0, 1, excerpt_not_contiguous=1)]
    )
    assert review["modelReviewStatus"] == "failed"
    assert "risks" not in review
    assert reader.reads == 1


def test_duplicate_verified_quote_across_batches_is_stored_once():
    task = _task(file_id=str(uuid4()), version_id=str(uuid4()))
    chunk = _chunk("Payment clause text.Payment clause text.")
    chat = Chat(lambda _user: json.dumps({"risks": [_risk(chunk, original_text="Payment clause text.")]}))
    service, _, _ = _service(task, Chunks([chunk]), chat, batch=20)

    review = _review(service, task)

    assert review["method"] == "model_structured"
    assert chat.calls == 2
    assert len(review["risks"]) == 1
    assert review["modelBatchSummary"] == _summary(
        2,
        2,
        0,
        [_success_batch(1, 1, 1, 0), _success_batch(2, 1, 1, 0)],
    )
    _assert_batch_arithmetic(review["modelBatchSummary"])


def test_long_chunk_slices_keep_the_same_id_and_cover_the_text():
    text = "abcdefghijklmnopqrstuvwxyz0123456789"
    chunk = _chunk(text)
    batches = plan_batches([chunk], 10)
    flat = [piece for batch in batches for piece in batch]
    assert "".join(piece.content for piece in flat) == text
    assert {piece.chunk_id for piece in flat} == {chunk.chunk_id}
    assert {piece.chunk_index for piece in flat} == {0}

    def respond(user: str) -> str:
        if "0123456789" in user:
            return json.dumps({"risks": [_risk(chunk, original_text="0123456789")]})
        return json.dumps({"risks": []})

    task = _task(file_id=str(uuid4()), version_id=str(uuid4()))
    chat = Chat(respond)
    service, _, _ = _service(task, Chunks([chunk]), chat, batch=20)
    review = _review(service, task)
    assert review["method"] == "model_structured"
    assert review["chunkCount"] == 1
    assert review["risks"][0]["original_text"] == "0123456789"
    assert review["risks"][0]["chunk_id"] == chunk.chunk_id
    assert "".join(prompt.split("text:\n", 1)[-1] for prompt in chat.prompts) == text


def test_missing_chunks_do_not_emit_a_review():
    task = _task(file_id=str(uuid4()), version_id=str(uuid4()))
    chat = Chat(lambda _user: "{}")
    service, _, _ = _service(task, Chunks([]), chat)
    try:
        _events(service, "start", task)
    except ReviewFlowError as exc:
        assert exc.status_code == 409
    else:
        raise AssertionError("empty knowledge produced a review")
    assert chat.calls == 0


def test_empty_model_risks_record_zero_verification_counts():
    task = _task(file_id=str(uuid4()), version_id=str(uuid4()))
    chunk = _chunk("Payment clause text.")
    chat = Chat(lambda _user: json.dumps({"risks": []}))
    service, _, _ = _service(task, Chunks([chunk]), chat)

    review = _review(service, task)

    assert review["method"] == "keyword_fallback"
    assert review["modelReviewStatus"] == "failed"
    assert review["modelBatchSummary"] == _summary(1, 1, 0, [_success_batch(1, 0, 0, 0)])
    _assert_batch_arithmetic(review["modelBatchSummary"])
    assert "risks" not in review
    assert chat.calls == 1


def test_three_rejected_risks_stay_in_the_batch_summary_after_keyword_fallback():
    task = _task(file_id=str(uuid4()), version_id=str(uuid4()))
    chunk = _chunk("Payment clause text.")
    risks = [
        _risk(chunk, chunk_id=str(uuid4())),
        _risk(chunk, chunk_index=9),
        _risk(chunk, original_text="not in this clause"),
    ]
    chat = Chat(lambda _user: json.dumps({"risks": risks}))
    service, _, _ = _service(task, Chunks([chunk]), chat)

    review = _review(service, task)

    assert review["method"] == "keyword_fallback"
    assert review["modelReviewStatus"] == "failed"
    assert review["modelBatchSummary"] == _summary(
        1,
        1,
        0,
        [
            _success_batch(
                1,
                3,
                0,
                3,
                chunk_not_found=1,
                chunk_index_mismatch=1,
                excerpt_not_contiguous=1,
            )
        ],
    )
    _assert_batch_arithmetic(review["modelBatchSummary"])
    assert "risks" not in review
    assert "not in this clause" not in json.dumps(review["modelBatchSummary"])


def test_two_verified_and_one_rejected_risk_keep_complete_batch_counts():
    task = _task(file_id=str(uuid4()), version_id=str(uuid4()))
    chunk = _chunk("Payment clause text.")
    risks = [
        _risk(chunk, original_text="Payment clause", risk_category="payment"),
        _risk(chunk, original_text="clause text.", risk_category="timing"),
        _risk(chunk, original_text="missing clause", risk_category="other"),
    ]
    chat = Chat(lambda _user: json.dumps({"risks": risks}))
    service, _, _ = _service(task, Chunks([chunk]), chat)

    review = _review(service, task)

    assert review["method"] == "model_structured"
    assert review["modelReviewStatus"] == "complete"
    assert len(review["risks"]) == 2
    assert review["modelBatchSummary"] == _summary(
        1, 1, 0, [_success_batch(1, 3, 2, 1, excerpt_not_contiguous=1)]
    )
    _assert_batch_arithmetic(review["modelBatchSummary"])
    assert "missing clause" not in json.dumps(review)


def test_two_batches_keep_different_verification_counts():
    task = _task(file_id=str(uuid4()), version_id=str(uuid4()))
    first = _chunk("Payment clause text.", 0)
    second = _chunk("Second payment text.", 1)
    chat = BatchScriptChat(
        {
            1: [json.dumps({"risks": []})],
            2: [
                json.dumps(
                    {
                        "risks": [
                            _risk(second, original_text="Second payment", risk_category="payment"),
                            _risk(second, original_text="payment text.", risk_category="timing"),
                            _risk(second, original_text="absent clause", risk_category="other"),
                        ]
                    }
                )
            ],
        }
    )
    service, _, _ = _service(task, Chunks([first, second]), chat, batch=20)

    review = _review(service, task)

    assert review["method"] == "model_structured"
    assert review["modelReviewStatus"] == "complete"
    assert len(review["risks"]) == 2
    assert review["modelBatchSummary"] == _summary(
        2,
        2,
        0,
        [
            _success_batch(1, 0, 0, 0),
            _success_batch(2, 3, 2, 1, excerpt_not_contiguous=1),
        ],
    )
    _assert_batch_arithmetic(review["modelBatchSummary"])
    assert {risk["original_text"] for risk in review["risks"]} == {"Second payment", "payment text."}


def test_verified_empty_batches_keep_diagnostics_on_keyword_fallback():
    task = _task(file_id=str(uuid4()), version_id=str(uuid4()))
    first = _chunk("Payment clause text.", 0)
    second = _chunk("Second payment text.", 1)
    chat = BatchScriptChat(
        {
            1: [json.dumps({"risks": [_risk(first, original_text="not present")]})],
            2: [
                json.dumps(
                    {
                        "risks": [
                            _risk(second, chunk_id=str(uuid4())),
                            _risk(second, evidence_status="unsupported", original_text="Second payment"),
                        ]
                    }
                )
            ],
        }
    )
    service, _, _ = _service(task, Chunks([first, second]), chat, batch=20)

    review = _review(service, task)

    assert review["method"] == "keyword_fallback"
    assert review["modelReviewStatus"] == "failed"
    assert review["modelBatchSummary"] == _summary(
        2,
        2,
        0,
        [
            _success_batch(1, 1, 0, 1, excerpt_not_contiguous=1),
            _success_batch(2, 2, 0, 2, chunk_not_found=1, other=1),
        ],
    )
    _assert_batch_arithmetic(review["modelBatchSummary"])
    assert "risks" not in review
    assert "not present" not in json.dumps(review["modelBatchSummary"])


def test_partial_success_persists_failed_batch_without_pretending_it_was_parsed():
    task = _task(file_id=str(uuid4()), version_id=str(uuid4()))
    first = _chunk("Payment clause text.", 0)
    second = _chunk("Second payment text.", 1)
    chat = BatchScriptChat(
        {
            1: [json.dumps({"risks": [_risk(first)]})],
            2: [ChatAPIError("SECRET-MODEL-BODY")],
        }
    )
    service, _, _ = _service(task, Chunks([first, second]), chat, batch=20)

    review = _review(service, task)

    assert review["method"] == "model_structured_partial"
    assert review["modelReviewStatus"] == "partial"
    assert len(review["risks"]) == 1
    assert review["modelBatchSummary"] == _summary(
        2,
        1,
        1,
        [_success_batch(1, 1, 1, 0), _failed_batch(2)],
    )
    _assert_batch_arithmetic(review["modelBatchSummary"])
    assert "SECRET-MODEL-BODY" not in json.dumps(review)


def _quote_visible(user: str, chunks: list[ContractChunk]) -> str:
    visible = [chunk for chunk in chunks if chunk.content in user]
    if len(visible) != 1:
        return json.dumps({"risks": []})
    chunk = visible[0]
    forged = _risk(chunks[0], original_text=chunks[0].content, chunk_id=chunks[0].chunk_id, chunk_index=0)
    own = _risk(chunk, original_text=chunk.content, clause_name="")
    risks = [forged, own] if chunk is not chunks[0] else [own]
    return json.dumps({"risks": risks})
