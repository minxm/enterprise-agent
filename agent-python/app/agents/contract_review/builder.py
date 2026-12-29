"""Contract review graph.

START -> human_gate -> approved, rejected, or refused -> END

human_gate reads the snapshot Java stored. While that record is pending the
node interrupts. On the next invocation it reads the snapshot again and follows
the stored decision. The Command resume payload is not the decision.
"""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from app.agents.contract_review.snapshot import current_snapshot
from app.agents.contract_review.state import ContractReviewState
from app.agents.contract_review.text import current_reader


def build_contract_review_graph(checkpointer: object):
    if checkpointer is None:
        raise ValueError("合同审批图必须使用 checkpointer")
    graph = StateGraph(ContractReviewState)
    graph.add_node("draft_review", draft_review)
    graph.add_node("human_gate", human_gate)
    graph.add_node("finish_approved", finish_approved)
    graph.add_node("finish_rejected", finish_rejected)
    graph.add_node("finish_refused", finish_refused)
    graph.add_edge(START, "draft_review")
    graph.add_edge("draft_review", "human_gate")
    graph.add_conditional_edges(
        "human_gate",
        _after_gate,
        {"approved": "finish_approved", "rejected": "finish_rejected", "refused": "finish_refused"},
    )
    graph.add_edge("finish_approved", END)
    graph.add_edge("finish_rejected", END)
    graph.add_edge("finish_refused", END)
    return graph.compile(checkpointer=checkpointer)


def draft_review(state: ContractReviewState) -> dict[str, object]:
    if isinstance(state.get("review"), dict):
        return {}
    task = current_snapshot() or {}
    file_id = task.get("file_id")
    if not isinstance(file_id, str) or not file_id:
        return {}
    reader = current_reader()
    if reader is None:
        from app.agents.contract_review.service import ReviewFlowError

        raise ReviewFlowError(409, "合同原文未绑定")
    if task.get("review_mode") == "multi_agent":
        from app.agents.contract_review.model_review import current_batch_chars, current_chat
        from app.agents.contract_review.multi_agent import review_with_agents

        chat = current_chat() if _model_mode() else None
        review = review_with_agents(task, reader, chat, current_batch_chars())
    elif _model_mode():
        from app.agents.contract_review.model_review import (
            current_batch_chars,
            current_chat,
            review_with_model,
        )

        review = review_with_model(task, reader, current_chat(), current_batch_chars())
    else:
        review = reader.read(task)
    if not isinstance(review, dict) or review.get("source") != "ingested_document":
        from app.agents.contract_review.service import ReviewFlowError

        raise ReviewFlowError(409, "合同原文未绑定")
    if review.get("fileId") != file_id or review.get("contractId") != task.get("contract_id"):
        from app.agents.contract_review.service import ReviewFlowError

        raise ReviewFlowError(409, "审查结果与合同文件不一致")
    return {"review": review}


def human_gate(state: ContractReviewState) -> dict[str, object]:
    task = current_snapshot()
    if task is None or task.get("approval_id") != state.get("approval_id"):
        return {"status": "resume_refused", "decision": None, "outcome": "missing_task"}
    if task.get("tenant_id") != state.get("tenant_id") or task.get("thread_id") != state.get("thread_id"):
        return {"status": "resume_refused", "decision": None, "outcome": "tenant_mismatch"}
    if task.get("status") == "pending":
        interrupt({"approval_id": state["approval_id"], "status": "pending"})
        return {"status": "resume_refused", "decision": None, "outcome": "undecided"}
    decision = task.get("decision")
    if decision not in {"approved", "rejected"} or decision != task.get("status"):
        return {"status": "resume_refused", "decision": None, "outcome": "undecided"}
    return {"status": "decided", "decision": decision}


def finish_approved(state: ContractReviewState) -> dict[str, object]:
    return {"branch": "approved", "outcome": "approval_approved", "applied": _applied(state) + 1, "status": "approved"}


def finish_rejected(state: ContractReviewState) -> dict[str, object]:
    return {"branch": "rejected", "outcome": "approval_rejected", "applied": _applied(state) + 1, "status": "rejected"}


def finish_refused(state: ContractReviewState) -> dict[str, object]:
    return {
        "branch": "refused",
        "outcome": state.get("outcome") or "resume_refused",
        "applied": _applied(state),
        "status": "resume_refused",
    }


def _after_gate(state: ContractReviewState) -> str:
    if state.get("status") == "decided" and state.get("decision") == "approved":
        return "approved"
    if state.get("status") == "decided" and state.get("decision") == "rejected":
        return "rejected"
    return "refused"


def _model_mode() -> bool:
    from app.agents.contract_review.model_review import current_review_mode

    return current_review_mode() == "model"


def _applied(state: ContractReviewState) -> int:
    value = state.get("applied", 0)
    if type(value) is not int or value < 0:
        return 0
    return value
