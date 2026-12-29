"""Internal start and resume for contract review.

Java presents the shared token and a one-time ticket. thread_id and an
approved flag are rejected by the body model.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import StreamingResponse

from app.agents.contract_review.service import ContractReviewService, ReviewFlowError
from app.agents.knowledge_qa.events import encode_sse
from app.agents.knowledge_qa.sse import SSE_HEADERS
from app.core.internal_auth import require_gateway

router = APIRouter()
_TICKET = re.compile(r"[A-Za-z0-9_-]{20,128}")
_HIDDEN = {"thread_id", "tenant_id", "threadId", "tenantId"}


class ReviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    approval_id: UUID = Field(alias="approvalId")
    actor_ticket: str = Field(alias="actorTicket")
    allow_tenant_read: bool = Field(default=False, alias="allowTenantRead")
    memory_grant_id: UUID | None = Field(default=None, alias="memoryGrantId")
    memory_action: str | None = Field(default=None, alias="memoryAction")
    memory_scope: str | None = Field(default=None, alias="memoryScope")
    caller_proof: str | None = Field(default=None, alias="callerProof")
    request_id: str | None = Field(default=None, alias="requestId")

    @classmethod
    def _check_ticket(cls, value: str) -> str:
        if _TICKET.fullmatch(value) is None:
            raise ValueError("票据不合法")
        return value

    @staticmethod
    def validate_ticket(value: str) -> str:
        return ReviewBody._check_ticket(value)


def _ticket(value: str) -> str:
    if _TICKET.fullmatch(value) is None:
        raise ValueError("票据不合法")
    return value


ReviewBody.model_rebuild()


def _parse_ticket(body: ReviewBody) -> str:
    try:
        return _ticket(body.actor_ticket)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="请求参数不合法") from exc


def get_contract_review(request: Request) -> ContractReviewService:
    service = getattr(request.app.state, "contract_review", None)
    if not isinstance(service, ContractReviewService):
        raise HTTPException(status_code=503, detail="合同审批尚未就绪")
    return service


@router.post("/contract-reviews/start", dependencies=[Depends(require_gateway)])
def start_contract_review(body: ReviewBody, service: ContractReviewService = Depends(get_contract_review)):
    ticket = _parse_ticket(body)
    recall_grant = None
    if body.memory_grant_id is not None or body.caller_proof or body.memory_action or body.request_id:
        recall_grant = {
            "grant_id": body.memory_grant_id,
            "action": body.memory_action,
            "scope": body.memory_scope,
            "caller_proof": body.caller_proof,
            "request_id": body.request_id,
        }
    return _stream(service.stream_start(
        str(body.approval_id),
        ticket,
        allow_tenant_read=body.allow_tenant_read is True,
        recall_grant=recall_grant,
    ))


@router.post("/contract-reviews/resume", dependencies=[Depends(require_gateway)])
def resume_contract_review(body: ReviewBody, service: ContractReviewService = Depends(get_contract_review)):
    ticket = _parse_ticket(body)
    return _stream(service.stream_resume(str(body.approval_id), ticket))


def _stream(events: Iterator[tuple[str, dict[str, object]]]) -> StreamingResponse:
    def generate():
        try:
            for name, data in events:
                public = {key: value for key, value in data.items() if key not in _HIDDEN}
                yield encode_sse(name, public)
        except ReviewFlowError as exc:
            yield encode_sse("run_failed", {"error_code": "review_rejected", "message": exc.detail})

    return StreamingResponse(generate(), media_type="text/event-stream", headers=dict(SSE_HEADERS))
