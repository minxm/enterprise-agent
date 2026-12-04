"""Internal knowledge ingestion. The browser never calls this router.

Java proves the caller with the shared token. The file ticket is redeemed
later, when Python asks Java for the bytes. The body cannot carry a tenant,
an object key, or a knowledge status.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.core.internal_auth import require_gateway
from app.knowledge.pipeline import KnowledgePipeline

router = APIRouter()
logger = logging.getLogger(__name__)


class StartBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket: str = Field(min_length=20, max_length=200, pattern=r"^[A-Za-z0-9_-]+$")
    fileId: UUID
    contractId: UUID


@router.post("/knowledge/ingestions", status_code=202)
def start(
    body: StartBody,
    request: Request,
    _: None = Depends(require_gateway),
) -> dict[str, object]:
    pipeline = _pipeline(request)
    _submit(request, lambda: pipeline.run(body.ticket, body.fileId, body.contractId))
    return {
        "fileId": str(body.fileId),
        "contractId": str(body.contractId),
        "knowledgeStatus": "processing",
        "stage": "fetch",
        "error": None,
        "documentId": None,
        "attempt": 0,
    }


@router.get("/knowledge/ingestions/{file_id}")
def status(
    file_id: UUID,
    request: Request,
    x_knowledge_tenant: str = Header(alias="X-Knowledge-Tenant"),
    x_knowledge_contract: str = Header(alias="X-Knowledge-Contract"),
    x_knowledge_file: str = Header(alias="X-Knowledge-File"),
    _: None = Depends(require_gateway),
) -> dict[str, object]:
    tenant_id = _uuid_header(x_knowledge_tenant)
    contract_id = _uuid_header(x_knowledge_contract)
    claimed_file = _uuid_header(x_knowledge_file)
    if claimed_file != file_id:
        raise HTTPException(status_code=400, detail="请求参数不合法")
    job = _pipeline(request).get(tenant_id, file_id)
    if job is None:
        return _view(file_id, contract_id, "absent", None, None, None, 0)
    return _view(
        job.file_id,
        job.contract_id,
        job.status,
        job.stage,
        job.error,
        job.document_id,
        job.attempt,
    )


def _pipeline(request: Request) -> KnowledgePipeline:
    pipeline = getattr(request.app.state, "knowledge_ingestion", None)
    if pipeline is None:
        raise HTTPException(status_code=503, detail="知识入库尚未装配")
    return pipeline


def _submit(request: Request, work: Callable[[], None]) -> None:
    scheduler = getattr(request.app.state, "knowledge_scheduler", None)
    if scheduler is None:
        threading.Thread(target=work, name="knowledge-ingestion", daemon=True).start()
        return
    scheduler(work)


def _uuid_header(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="请求参数不合法") from exc


def _view(
    file_id: UUID,
    contract_id: UUID,
    knowledge_status: str,
    stage: str | None,
    error: str | None,
    document_id: UUID | None,
    attempt: int,
) -> dict[str, object]:
    return {
        "fileId": str(file_id),
        "contractId": str(contract_id),
        "knowledgeStatus": knowledge_status,
        "stage": stage,
        "error": error,
        "documentId": None if document_id is None else str(document_id),
        "attempt": attempt,
    }
