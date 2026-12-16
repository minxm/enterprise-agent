"""Run parse, chunk, ingest, and vectorization for one stored file.

extract_document and chunk_text run before KnowledgeIngestionService, which
persists the document and chunks. VectorizationService writes the embeddings.
This module does not talk to MinIO or the business schema.
"""

from __future__ import annotations

import logging
from uuid import UUID

from app.clients.java_backend.file_client import FileFetchError, FilePayload, JavaFileClient
from app.documents.extract import (
    DocumentParseError,
    DocumentValidationError,
    EmptyTextFileError,
    NoExtractableTextError,
    TextControlCharacterError,
    TextEncodingError,
    TextLengthError,
    UnsupportedDocumentTypeError,
    extract_document,
)
from app.knowledge.chunking import ChunkingError, chunk_text
from app.knowledge.embeddings import EmbeddingError
from app.knowledge.ingest import IngestDocument, KnowledgeIngestionService, KnowledgeValidationError
from app.knowledge.ingestion_job import (
    BeginResult,
    IngestionJob,
    IngestionJobError,
    IngestionJobStore,
)
from app.knowledge.vectorization import (
    DocumentNotFoundError,
    VectorizationConflictError,
    VectorizationService,
)

logger = logging.getLogger(__name__)


class KnowledgePipeline:
    def __init__(
        self,
        *,
        files: JavaFileClient,
        jobs: IngestionJobStore,
        ingestion: KnowledgeIngestionService,
        vectorization: VectorizationService,
    ) -> None:
        self._files = files
        self._jobs = jobs
        self._ingestion = ingestion
        self._vectorization = vectorization

    def run(self, ticket: str, file_id: UUID, contract_id: UUID) -> IngestionJob | None:
        try:
            payload = self._files.fetch(ticket, file_id, contract_id)
        except FileFetchError as exc:
            logger.warning("知识文件读取失败 error=%s", exc.safe_message)
            return None
        return self.run_payload(payload)

    def run_payload(self, payload: FilePayload) -> IngestionJob | None:
        try:
            begun = self._jobs.begin(
                tenant_id=payload.tenant_id,
                file_id=payload.file_id,
                contract_id=payload.contract_id,
                checksum=payload.checksum,
            )
        except IngestionJobError as exc:
            logger.warning("知识处理状态写入失败 error=%s", exc.__class__.__name__)
            return None
        if begun.action != "start":
            return begun.job
        return self._process(begun, payload)

    def get(self, tenant_id: UUID, file_id: UUID) -> IngestionJob | None:
        return self._jobs.get(tenant_id, file_id)

    def _process(self, begun: BeginResult, payload: FilePayload) -> IngestionJob | None:
        job = begun.job
        stage = "parse"
        try:
            job = self._jobs.mark_stage(job, "parse")
            extracted = extract_document(payload.content, payload.extension)
            stage = "chunk"
            job = self._jobs.mark_stage(job, "chunk")
            chunks = chunk_text(extracted.text)
            if not chunks:
                raise ChunkingError("文本不能为空")
            stage = "store"
            job = self._jobs.mark_stage(job, "store")
            stored = self._ingestion.ingest(
                IngestDocument(
                    tenant_id=payload.tenant_id,
                    content=payload.content,
                    file_type=extracted.file_type,
                    document_name=_document_name(payload.filename, extracted.file_type),
                    file_id=payload.file_id,
                )
            )
            stage = "embed"
            job = self._jobs.mark_stage(job, "embed")
            self._vectorization.vectorize(payload.tenant_id, stored.document_id)
            return self._jobs.succeed(job, stored.document_id)
        except IngestionJobError:
            logger.warning("知识处理租约已失效 file_id=%s", payload.file_id)
            return None
        except Exception as exc:
            message = _failure_message(stage, exc)
            logger.warning("知识处理失败 stage=%s error=%s", stage, exc.__class__.__name__)
            try:
                return self._jobs.fail(job, stage, message)
            except IngestionJobError:
                return None


def _document_name(filename: str, file_type: str) -> str:
    name = filename.strip()
    if not name:
        name = f"file.{file_type}"
    if len(name) > 200:
        name = name[:200]
    return name


def _failure_message(stage: str, exc: Exception) -> str:
    if isinstance(exc, TextEncodingError):
        return "TXT 编码无法识别，请另存为 UTF-8 或 GB18030 后重试"
    if isinstance(exc, EmptyTextFileError):
        return "TXT 文件为空或只包含空白字符"
    if isinstance(exc, TextLengthError):
        return "TXT 文本超过处理长度限制"
    if isinstance(exc, TextControlCharacterError):
        return "TXT 文件包含不支持的控制字符"
    if isinstance(exc, (DocumentValidationError, UnsupportedDocumentTypeError, NoExtractableTextError)):
        return "文档解析失败"
    if isinstance(exc, DocumentParseError):
        return "文档解析失败"
    if isinstance(exc, ChunkingError):
        return "文本分块失败"
    if isinstance(exc, KnowledgeValidationError):
        return "知识入库失败"
    if isinstance(exc, EmbeddingError):
        return "向量生成失败"
    if isinstance(exc, (VectorizationConflictError, DocumentNotFoundError)):
        return "向量写入失败"
    if stage == "chunk":
        return "文本分块失败"
    if stage == "embed":
        return "向量写入失败"
    if stage == "store":
        return "知识入库失败"
    return "文档解析失败"
