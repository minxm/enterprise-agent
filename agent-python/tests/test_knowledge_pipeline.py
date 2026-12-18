"""Knowledge ingestion pipeline without a database.

PDF, DOCX, and TXT bytes go through the real extract_document and chunk_text
functions. The job store, the document writer, and the embedding writer are
in-memory stand-ins, so these tests do not prove a pgvector row exists.
"""

from __future__ import annotations

import codecs
import hashlib
import threading
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.clients.java_backend.file_client import FileFetchError, FilePayload, JavaFileClient
from app.core.config import Settings, settings
from app.documents.extract import MAX_TEXT_CHARACTERS, extract_document
from app.knowledge.chunking import chunk_text
from app.knowledge.embeddings import EmbeddingAPIError
from app.knowledge.ingest import IngestResult
from app.knowledge.ingestion_job import (
    IngestionJob,
    MemoryIngestionJobStore,
    decide,
)
from app.knowledge.pipeline import KnowledgePipeline
from app.knowledge.vectorization import VectorizationConflictError
from integration_env import load_integration_env
from test_extract import _docx, _pdf_pages

TOKEN = "test-internal-token"


class RecordingFiles:
    def __init__(self, payload: FilePayload | None = None, error: Exception | None = None) -> None:
        self.payload = payload
        self.error = error
        self.calls = 0

    def fetch(self, ticket: str, file_id: UUID, contract_id: UUID) -> FilePayload:
        self.calls += 1
        if self.error is not None:
            raise self.error
        assert self.payload is not None
        assert self.payload.file_id == file_id
        assert self.payload.contract_id == contract_id
        return self.payload


class RecordingIngest:
    def __init__(self) -> None:
        self.calls = 0
        self.rows: dict[tuple[UUID, UUID], dict[str, object]] = {}

    def ingest(self, document: object) -> IngestResult:
        extracted = extract_document(document.content, document.file_type)
        chunks = tuple(chunk_text(extracted.text))
        checksum = hashlib.sha256(document.content).hexdigest()
        key = (document.tenant_id, document.file_id)
        previous = self.rows.get(key)
        reused = previous is not None and previous["checksum"] == checksum
        document_id = uuid4() if previous is None else previous["document_id"]
        self.rows[key] = {
            "document_id": document_id,
            "checksum": checksum,
            "chunks": chunks,
            "text": extracted.text,
            "file_type": extracted.file_type,
            "source_encoding": extracted.source_encoding,
            "replacements": 0 if previous is None else int(previous["replacements"]) + (0 if reused else 1),
        }
        self.calls += 1
        return IngestResult(
            document_id=document_id,
            chunk_count=len(chunks),
            status="ready",
            reused=reused,
        )


class RecordingVectors:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.committed: list[UUID] = []
        self.pending: list[UUID] = []

    def vectorize(self, tenant_id: UUID, document_id: UUID) -> None:
        del tenant_id
        self.pending.append(document_id)
        if self.error is not None:
            self.pending.clear()
            raise self.error
        self.committed.extend(self.pending)
        self.pending.clear()


def _payload(content: bytes, extension: str, *, tenant_id: UUID | None = None, file_id: UUID | None = None) -> FilePayload:
    return FilePayload(
        tenant_id=tenant_id or uuid4(),
        file_id=file_id or uuid4(),
        contract_id=uuid4(),
        filename=f"contract.{extension}",
        extension=extension,
        checksum=hashlib.sha256(content).hexdigest(),
        content=content,
    )


def _pipeline(
    payload: FilePayload | None = None,
    *,
    files: RecordingFiles | None = None,
    vectors: RecordingVectors | None = None,
    jobs: MemoryIngestionJobStore | None = None,
) -> tuple[KnowledgePipeline, RecordingIngest, RecordingVectors, MemoryIngestionJobStore]:
    ingest = RecordingIngest()
    vectors = vectors or RecordingVectors()
    jobs = jobs or MemoryIngestionJobStore()
    pipeline = KnowledgePipeline(
        files=files or RecordingFiles(payload),
        jobs=jobs,
        ingestion=ingest,  # type: ignore[arg-type]
        vectorization=vectors,  # type: ignore[arg-type]
    )
    return pipeline, ingest, vectors, jobs


def test_pdf_is_parsed_chunked_and_recorded_once():
    content = _pdf_pages(["Payment term is clause three."])
    payload = _payload(content, "pdf")
    pipeline, ingest, vectors, jobs = _pipeline(payload)

    job = pipeline.run_payload(payload)

    assert job is not None
    assert job.status == "ready"
    assert job.stage == "done"
    assert job.error is None
    assert job.document_id is not None
    stored = ingest.rows[(payload.tenant_id, payload.file_id)]
    assert "Payment term" in stored["text"]
    assert stored["chunks"]
    assert vectors.committed == [job.document_id]
    assert jobs.get(payload.tenant_id, payload.file_id) == job


def test_docx_is_parsed_chunked_and_recorded_once():
    content = _docx(paragraphs=["保密期限为合同终止后两年。"])
    payload = _payload(content, "docx")
    pipeline, ingest, vectors, _jobs = _pipeline(payload)

    job = pipeline.run_payload(payload)

    assert job is not None and job.status == "ready"
    stored = ingest.rows[(payload.tenant_id, payload.file_id)]
    assert "保密期限" in stored["text"]
    assert stored["chunks"]
    assert vectors.committed == [job.document_id]


def test_txt_is_parsed_chunked_and_embedded_with_its_source_encoding():
    content = "甲方应付款，金额为人民币 1,000 元。\r\n乙方承担保密义务。".encode("gb18030")
    payload = _payload(content, "txt")
    pipeline, ingest, vectors, _jobs = _pipeline(payload)

    job = pipeline.run_payload(payload)

    assert job is not None and job.status == "ready"
    stored = ingest.rows[(payload.tenant_id, payload.file_id)]
    assert stored["file_type"] == "txt"
    assert stored["source_encoding"] == "gb18030"
    assert "甲方应付款" in stored["text"]
    assert stored["chunks"]
    assert vectors.committed == [job.document_id]


def test_empty_or_oversized_txt_reports_a_specific_ingestion_error():
    empty = _payload(b" \r\n\t ", "txt")
    pipeline, ingest, vectors, _jobs = _pipeline(empty)

    empty_job = pipeline.run_payload(empty)

    assert empty_job is not None and empty_job.status == "failed"
    assert empty_job.error == "TXT 文件为空或只包含空白字符"
    assert ingest.calls == 0
    assert vectors.committed == []

    oversized = _payload(b"a" * 100_001, "txt")
    oversized_job = pipeline.run_payload(oversized)

    assert oversized_job is not None and oversized_job.status == "failed"
    assert oversized_job.error == "TXT 文本超过处理长度限制"
    assert ingest.calls == 0
    assert vectors.committed == []


def test_empty_file_fails_before_ingest():
    payload = _payload(b"", "pdf")
    pipeline, ingest, vectors, _jobs = _pipeline(payload)

    job = pipeline.run_payload(payload)

    assert job is not None
    assert job.status == "failed"
    assert job.stage == "parse"
    assert job.error == "文档解析失败"
    assert job.document_id is None
    assert ingest.calls == 0
    assert vectors.committed == []


def test_invalid_txt_encoding_fails_before_ingest():
    payload = _payload(b"\xff\xff\x81", "txt")
    pipeline, ingest, vectors, _jobs = _pipeline(payload)

    job = pipeline.run_payload(payload)

    assert job is not None
    assert job.status == "failed"
    assert job.stage == "parse"
    assert job.error == "TXT 编码无法识别，请另存为 UTF-8 或 GB18030 后重试"
    assert ingest.calls == 0
    assert vectors.committed == []


def test_embedding_failure_keeps_the_stage_and_does_not_publish_vectors():
    payload = _payload(_pdf_pages(["Clause one."]), "pdf")
    vectors = RecordingVectors(error=EmbeddingAPIError("upstream"))
    pipeline, ingest, vectors, _jobs = _pipeline(payload, vectors=vectors)

    job = pipeline.run_payload(payload)

    assert job is not None
    assert job.status == "failed"
    assert job.stage == "embed"
    assert job.error == "向量生成失败"
    assert ingest.calls == 1
    assert vectors.committed == []
    assert vectors.pending == []


def test_vector_write_failure_rolls_back_the_pending_write_and_can_be_retried():
    payload = _payload(_pdf_pages(["Clause two."]), "pdf")
    vectors = RecordingVectors(error=VectorizationConflictError("向量写入未命中目标 Chunk"))
    pipeline, ingest, vectors, _jobs = _pipeline(payload, vectors=vectors)

    failed = pipeline.run_payload(payload)

    assert failed is not None
    assert failed.status == "failed"
    assert failed.stage == "embed"
    assert failed.error == "向量写入失败"
    assert vectors.committed == []
    assert vectors.pending == []
    first_id = ingest.rows[(payload.tenant_id, payload.file_id)]["document_id"]

    vectors.error = None
    retried = pipeline.run_payload(payload)

    assert retried is not None
    assert retried.status == "ready"
    assert retried.attempt == 2
    assert retried.document_id == first_id
    assert ingest.calls == 2
    assert ingest.rows[(payload.tenant_id, payload.file_id)]["replacements"] == 0
    assert len(ingest.rows) == 1
    assert vectors.committed == [first_id]


def test_ready_file_is_not_ingested_again():
    payload = _payload(_pdf_pages(["Clause three."]), "pdf")
    pipeline, ingest, vectors, _jobs = _pipeline(payload)
    first = pipeline.run_payload(payload)

    second = pipeline.run_payload(payload)

    assert first is not None and second is not None
    assert second.status == "ready"
    assert second.document_id == first.document_id
    assert second.attempt == 1
    assert ingest.calls == 1
    assert vectors.committed == [first.document_id]


def test_processing_request_does_not_start_a_second_worker():
    payload = _payload(_pdf_pages(["Clause four."]), "pdf")
    jobs = MemoryIngestionJobStore()
    pipeline, ingest, _vectors, jobs = _pipeline(payload, jobs=jobs)
    jobs.begin(
        tenant_id=payload.tenant_id,
        file_id=payload.file_id,
        contract_id=payload.contract_id,
        checksum=payload.checksum,
    )

    current = pipeline.run_payload(payload)

    assert current is not None
    assert current.status == "processing"
    assert current.attempt == 1
    assert ingest.calls == 0


def test_concurrent_triggers_create_one_document():
    payload = _payload(_pdf_pages(["Clause five."]), "pdf")
    pipeline, ingest, _vectors, jobs = _pipeline(payload)
    barrier = threading.Barrier(2)
    results: list[IngestionJob | None] = []

    def run() -> None:
        barrier.wait()
        results.append(pipeline.run_payload(payload))

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    finished = jobs.get(payload.tenant_id, payload.file_id)
    assert finished is not None and finished.status == "ready"
    assert ingest.calls == 1
    assert len(ingest.rows) == 1
    assert {result.document_id for result in results if result and result.document_id} == {finished.document_id}


def test_failed_job_retry_replaces_chunks_for_a_new_checksum_without_a_second_document():
    first = _payload(_pdf_pages(["Old clause."]), "pdf")
    pipeline, ingest, _vectors, _jobs = _pipeline(first)
    ready = pipeline.run_payload(first)
    replacement = _payload(
        _pdf_pages(["New clause."]),
        "pdf",
        tenant_id=first.tenant_id,
        file_id=first.file_id,
    )
    replacement = replace(replacement, contract_id=first.contract_id)

    retried = pipeline.run_payload(replacement)

    assert ready is not None and retried is not None
    assert retried.attempt == 2
    assert retried.document_id == ready.document_id
    assert len(ingest.rows) == 1
    assert ingest.rows[(first.tenant_id, first.file_id)]["replacements"] == 1
    assert "New clause" in ingest.rows[(first.tenant_id, first.file_id)]["text"]


def test_another_tenant_does_not_reuse_the_job_or_the_document():
    content = _pdf_pages(["Clause six."])
    owner = _payload(content, "pdf")
    pipeline, ingest, _vectors, jobs = _pipeline(owner)
    owned = pipeline.run_payload(owner)
    intruder = _payload(content, "pdf", file_id=owner.file_id)

    foreign = pipeline.run_payload(intruder)

    assert owned is not None and foreign is not None
    assert foreign.tenant_id != owned.tenant_id
    assert foreign.document_id != owned.document_id
    assert jobs.get(intruder.tenant_id, owner.file_id).document_id == foreign.document_id
    assert jobs.get(owner.tenant_id, owner.file_id).document_id == owned.document_id
    assert len(ingest.rows) == 2


def test_fetch_failure_does_not_create_a_job():
    payload = _payload(_pdf_pages(["Clause seven."]), "pdf")
    files = RecordingFiles(error=FileFetchError("文件读取失败"))
    pipeline, ingest, _vectors, jobs = _pipeline(files=files)
    result = pipeline.run("ticket-value-0123456789", payload.file_id, payload.contract_id)

    assert result is None
    assert files.calls == 1
    assert ingest.calls == 0
    assert jobs.get(payload.tenant_id, payload.file_id) is None


def test_decide_reuses_ready_work_and_retries_a_stale_or_failed_job():
    from datetime import timedelta

    now = jobs_now()
    ready = _job(status="ready", stage="done", checksum="a" * 64, lease_until=None)
    processing = _job(status="processing", stage="parse", lease_until=now + timedelta(seconds=30))
    failed = _job(status="failed", stage="embed", error="向量生成失败", lease_until=None)

    assert decide(None, checksum="a" * 64, now=now) == "start"
    assert decide(ready, checksum="a" * 64, now=now) == "reuse"
    assert decide(ready, checksum="b" * 64, now=now) == "retry"
    assert decide(processing, checksum="a" * 64, now=now) == "busy"
    assert decide(processing, checksum="a" * 64, now=now + timedelta(seconds=31)) == "retry"
    assert decide(failed, checksum="a" * 64, now=now) == "retry"


def test_stolen_lease_does_not_overwrite_the_new_attempt():
    payload = _payload(_pdf_pages(["Clause eight."]), "pdf")

    class StealingStore(MemoryIngestionJobStore):
        def mark_stage(self, job: IngestionJob, stage: str) -> IngestionJob:
            updated = super().mark_stage(job, stage)
            if stage == "parse":
                self._rows[(job.tenant_id, job.file_id)] = replace(updated, attempt=updated.attempt + 1)
            return updated

    jobs = StealingStore()
    pipeline, ingest, vectors, jobs = _pipeline(payload, jobs=jobs)

    result = pipeline.run_payload(payload)

    assert result is None
    current = jobs.get(payload.tenant_id, payload.file_id)
    assert current is not None
    assert current.status == "processing"
    assert current.attempt == 2
    assert ingest.calls == 0
    assert vectors.committed == []


def test_migration_does_not_reference_the_business_schema_or_vectors():
    sql = Path(__file__).resolve().parents[1].joinpath("migrations", "008_knowledge_ingestion.sql").read_text(encoding="utf-8").lower()

    assert "business." not in sql
    assert "vector(" not in sql
    assert "stored_file" not in sql
    assert "enable row level security" in sql
    assert "force row level security" in sql


def test_txt_migration_is_new_version_and_records_supported_encoding():
    from app.persistence.migrate import _migration_files

    migrations = _migration_files(Path(__file__).resolve().parents[1] / "migrations")
    version, name, path = migrations[-1]
    sql = path.read_text(encoding="utf-8").lower()
    legacy_sql = next(
        migration_path
        for _, _, migration_path in migrations
        if migration_path.name == "001_knowledge.sql"
    ).read_text(encoding="utf-8").lower()

    assert (version, name, path.name) == ("009", "txt_knowledge_document", "009_txt_knowledge_document.sql")
    assert "file_type in ('pdf', 'docx', 'txt')" in sql
    assert "source_encoding" in sql
    assert "file_type in ('pdf', 'docx')" in legacy_sql
    assert "gb18030" in sql and "utf-8-sig" in sql


def test_file_client_sends_only_the_token_and_ticket(monkeypatch: pytest.MonkeyPatch):
    tenant_id = uuid4()
    file_id = uuid4()
    contract_id = uuid4()
    content = b"%PDF-1.4 body"
    checksum = hashlib.sha256(content).hexdigest()
    captured: dict[str, object] = {}

    def fake_get(url: str, headers: dict[str, str], timeout: float) -> httpx.Response:
        captured["url"] = url
        captured["headers"] = dict(headers)
        captured["timeout"] = timeout
        return httpx.Response(
            200,
            headers={
                "x-file-tenant": str(tenant_id),
                "x-file-id": str(file_id),
                "x-contract-id": str(contract_id),
                "x-file-checksum": checksum,
                "x-file-extension": "pdf",
                "x-file-name": "%E5%90%88%E5%90%8C.pdf",
            },
            content=content,
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(httpx, "get", fake_get)
    client = JavaFileClient("http://java.internal", "internal-token")

    payload = client.fetch("ticket-value-0123456789", file_id, contract_id)

    headers = captured["headers"]
    assert set(headers) == {"X-Agent-Token", "X-Knowledge-File-Ticket"}
    assert "tenant" not in str(captured["url"])
    assert payload.tenant_id == tenant_id
    assert payload.filename == "合同.pdf"
    assert payload.checksum == checksum


def test_file_client_accepts_txt_and_preserves_original_bytes(monkeypatch: pytest.MonkeyPatch):
    tenant_id = uuid4()
    file_id = uuid4()
    contract_id = uuid4()
    content = "GB18030 合同条款".encode("gb18030")
    checksum = hashlib.sha256(content).hexdigest()

    def fake_get(url: str, headers: dict[str, str], timeout: float) -> httpx.Response:
        del headers, timeout
        return httpx.Response(
            200,
            headers={
                "x-file-tenant": str(tenant_id),
                "x-file-id": str(file_id),
                "x-contract-id": str(contract_id),
                "x-file-checksum": checksum,
                "x-file-extension": "txt",
                "x-file-name": "%E5%90%88%E5%90%8C.txt",
            },
            content=content,
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(httpx, "get", fake_get)

    payload = JavaFileClient("http://java.internal", "internal-token").fetch(
        "ticket-value-0123456789", file_id, contract_id
    )

    assert payload.extension == "txt"
    assert payload.content == content
    assert payload.checksum == checksum


def test_file_client_rejects_a_body_that_does_not_match_the_checksum(monkeypatch: pytest.MonkeyPatch):
    file_id = uuid4()
    contract_id = uuid4()

    def fake_get(url: str, headers: dict[str, str], timeout: float) -> httpx.Response:
        del headers, timeout
        return httpx.Response(
            200,
            headers={
                "x-file-tenant": str(uuid4()),
                "x-file-id": str(file_id),
                "x-contract-id": str(contract_id),
                "x-file-checksum": "a" * 64,
                "x-file-extension": "pdf",
                "x-file-name": "a.pdf",
            },
            content=b"%PDF-1.4",
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(httpx, "get", fake_get)

    with pytest.raises(FileFetchError, match="文件读取失败"):
        JavaFileClient("http://java.internal", "internal-token").fetch("ticket-value-0123456789", file_id, contract_id)


def test_internal_route_rejects_a_missing_token_and_a_client_tenant(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    app = FastAPI()
    from app.api.routes.internal_knowledge_ingestion import router

    app.include_router(router, prefix="/internal/v1")
    scheduled: list[object] = []
    app.state.knowledge_scheduler = scheduled.append
    client = TestClient(app)
    body = {
        "ticket": "ticket-value-0123456789",
        "fileId": str(uuid4()),
        "contractId": str(uuid4()),
    }

    missing = client.post("/internal/v1/knowledge/ingestions", json=body)
    extra = client.post(
        "/internal/v1/knowledge/ingestions",
        json={**body, "tenantId": str(uuid4())},
        headers={"X-Agent-Token": TOKEN},
    )
    unconfigured = client.post(
        "/internal/v1/knowledge/ingestions",
        json=body,
        headers={"X-Agent-Token": TOKEN},
    )

    assert missing.status_code == 401
    assert extra.status_code == 422
    assert unconfigured.status_code == 503
    assert scheduled == []


def test_accepted_start_returns_before_the_file_is_fetched(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    payload = _payload(b"%PDF-1.4 unused", "pdf")
    files = RecordingFiles(payload)
    pipeline, _ingest, _vectors, _jobs = _pipeline(payload, files=files)
    app = FastAPI()
    from app.api.routes.internal_knowledge_ingestion import router

    app.include_router(router, prefix="/internal/v1")
    scheduled: list[object] = []
    app.state.knowledge_ingestion = pipeline
    app.state.knowledge_scheduler = scheduled.append

    response = TestClient(app).post(
        "/internal/v1/knowledge/ingestions",
        json={
            "ticket": "ticket-value-0123456789",
            "fileId": str(payload.file_id),
            "contractId": str(payload.contract_id),
        },
        headers={"X-Agent-Token": TOKEN},
    )

    assert response.status_code == 202
    assert response.json()["knowledgeStatus"] == "processing"
    assert response.json()["stage"] == "fetch"
    assert files.calls == 0
    assert len(scheduled) == 1
    scheduled[0]()
    assert files.calls == 1


def test_status_is_scoped_to_the_tenant_header(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "agent_internal_token", TOKEN)
    payload = _payload(_pdf_pages(["Clause ten."]), "pdf")
    pipeline, _ingest, _vectors, _jobs = _pipeline(payload)
    finished = pipeline.run_payload(payload)
    app = FastAPI()
    from app.api.routes.internal_knowledge_ingestion import router

    app.include_router(router, prefix="/internal/v1")
    app.state.knowledge_ingestion = pipeline
    client = TestClient(app)

    def read(tenant: UUID) -> dict[str, object]:
        response = client.get(
            f"/internal/v1/knowledge/ingestions/{payload.file_id}",
            headers={
                "X-Agent-Token": TOKEN,
                "X-Knowledge-Tenant": str(tenant),
                "X-Knowledge-Contract": str(payload.contract_id),
                "X-Knowledge-File": str(payload.file_id),
            },
        )
        assert response.status_code == 200
        return response.json()

    assert finished is not None
    visible = read(payload.tenant_id)
    hidden = read(uuid4())

    assert visible["knowledgeStatus"] == "ready"
    assert visible["documentId"] == str(finished.document_id)
    assert hidden["knowledgeStatus"] == "absent"
    assert hidden["documentId"] is None


@pytest.fixture(scope="module")
def ingestion_db():
    env = load_integration_env()
    if not env.get("AGENT_APP_PASSWORD") or not env.get("AGENT_MIGRATOR_PASSWORD") or not env.get("POSTGRES_DB"):
        pytest.skip("未配置 INTEGRATION_ENV_FILE，跳过真实 PostgreSQL/pgvector 入库")
    if env.get("POSTGRES_PORT") in {"5432", "55540"} or env.get("POSTGRES_DB") in {"enterprise", "postgres"}:
        pytest.fail("隔离检查拒绝使用生产或长期库")
    settings = Settings(
        postgres_host=env.get("POSTGRES_HOST", "127.0.0.1"),
        postgres_port=int(env.get("POSTGRES_PORT", "5432")),
        postgres_db=env["POSTGRES_DB"],
        agent_app_user="agent_app",
        agent_app_password=env["AGENT_APP_PASSWORD"],
        agent_migrator_user="agent_migrator",
        agent_migrator_password=env["AGENT_MIGRATOR_PASSWORD"],
    )
    from psycopg import OperationalError
    from psycopg_pool import ConnectionPool

    from app.persistence.migrate import apply_migrations
    from app.persistence.postgres import build_conninfo

    try:
        apply_migrations(settings)
    except OperationalError as exc:
        pytest.skip(f"PostgreSQL 不可用，跳过真实数据库测试: {exc.__class__.__name__}")
    pool = ConnectionPool(
        build_conninfo(
            settings.postgres_host,
            settings.postgres_port,
            settings.postgres_db,
            settings.agent_app_user,
            settings.agent_app_password,
        ),
        min_size=1,
        max_size=4,
        timeout=10,
        kwargs={"options": "-c search_path=agent"},
        open=True,
    )
    try:
        yield type("IngestionDatabase", (), {"pool": pool, "env": env, "settings": settings})()
    finally:
        pool.close()


def test_pdf_docx_and_txt_are_stored_in_pgvector_once(ingestion_db):
    from app.knowledge.ingest import KnowledgeIngestionService
    from app.knowledge.ingestion_job import SqlIngestionJobStore
    from app.knowledge.vectorization import VectorizationService
    from app.agents.contract_review.text import SqlContractText, build_review
    from app.persistence.postgres import tenant_transaction
    from test_vectorization import FakeEmbeddingClient

    pdf = _payload(_pdf_pages(["Payment term is clause three."]), "pdf")
    docx = _payload(_docx(paragraphs=["Confidentiality lasts two years."]), "docx", tenant_id=pdf.tenant_id)
    txt = _payload("付款条款约定人民币 1,000 元。\r\n乙方承担保密义务。".encode("gb18030"), "txt", tenant_id=pdf.tenant_id)
    client = FakeEmbeddingClient(seed=0.2)
    pipeline = KnowledgePipeline(
        files=RecordingFiles(),
        jobs=SqlIngestionJobStore(ingestion_db.pool),
        ingestion=KnowledgeIngestionService(ingestion_db.pool),
        vectorization=VectorizationService(ingestion_db.pool, client),
    )
    try:
        pdf_job = pipeline.run_payload(pdf)
        docx_job = pipeline.run_payload(docx)
        txt_job = pipeline.run_payload(txt)
        again = pipeline.run_payload(pdf)
        pdf_rows = _stored(ingestion_db.pool, pdf, tenant_transaction)
        docx_rows = _stored(ingestion_db.pool, docx, tenant_transaction)
        txt_rows = _stored(ingestion_db.pool, txt, tenant_transaction)
        txt_foreign_rows = _stored(
            ingestion_db.pool,
            replace(txt, tenant_id=uuid4()),
            tenant_transaction,
        )
        text_reader = SqlContractText(ingestion_db.pool)
        review_task = {"tenant_id": str(txt.tenant_id), "file_id": str(txt.file_id)}
        stored_txt_chunks = text_reader.load_chunks(review_task)
        from app.agents.contract_review.service import ReviewFlowError

        with pytest.raises(ReviewFlowError, match="知识入库尚未完成"):
            text_reader.load_chunks({"tenant_id": str(uuid4()), "file_id": str(txt.file_id)})
        keyword_review = build_review(
            review_task,
            [
                (chunk.document_id, chunk.checksum, chunk.chunk_index, chunk.content)
                for chunk in stored_txt_chunks
            ],
        )

        assert pdf_job is not None and pdf_job.status == "ready" and pdf_job.document_id is not None
        assert docx_job is not None and docx_job.status == "ready"
        assert again is not None and again.document_id == pdf_job.document_id and again.attempt == 1
        assert pdf_rows["documents"] == 1
        assert pdf_rows["chunks"] >= 1
        assert pdf_rows["vectors"] == pdf_rows["chunks"]
        assert pdf_rows["vector_width"] == 1024
        assert "Payment term" in pdf_rows["text"]
        assert docx_rows["documents"] == 1
        assert "Confidentiality" in docx_rows["text"]
        assert docx_rows["vectors"] == docx_rows["chunks"]
        assert txt_job is not None and txt_job.status == "ready"
        assert txt_rows["file_type"] == "txt"
        assert txt_rows["source_encoding"] == "gb18030"
        assert "付款条款" in txt_rows["text"]
        assert txt_rows["vectors"] == txt_rows["chunks"]
        assert pdf_rows["file_type"] == "pdf" and pdf_rows["source_encoding"] is None
        assert docx_rows["file_type"] == "docx" and docx_rows["source_encoding"] is None
        assert _metadata(txt_rows, "txt", "gb18030")
        assert _metadata(pdf_rows, "pdf", None)
        assert _metadata(docx_rows, "docx", None)
        assert txt_foreign_rows["documents"] == 0
        assert [chunk.chunk_index for chunk in stored_txt_chunks] == list(range(txt_rows["chunks"]))
        assert all(chunk.chunk_id and chunk.content in txt_rows["text"] for chunk in stored_txt_chunks)
        assert {finding["code"] for finding in keyword_review["findings"]} >= {"payment_term"}
        assert client.inputs
    finally:
        _cleanup(ingestion_db.pool, pdf, tenant_transaction)
        _cleanup(ingestion_db.pool, docx, tenant_transaction)
        _cleanup(ingestion_db.pool, txt, tenant_transaction)


def test_txt_source_encodings_are_stored_and_invalid_text_is_not_persisted(ingestion_db):
    from app.knowledge.ingest import KnowledgeIngestionService
    from app.knowledge.ingestion_job import SqlIngestionJobStore
    from app.knowledge.retrieval import VectorRetriever
    from app.knowledge.vectorization import VectorizationService
    from app.persistence.postgres import tenant_transaction
    from test_vectorization import FakeEmbeddingClient

    tenant_id = uuid4()
    utf8 = "甲方应于 2026 年付款，金额￥1,000.50。\n乙方承担保密义务。"
    gb18030 = "甲方应于2026年12月31日前付款，乙方承担保密义务。"
    samples = (
        ("utf-8", utf8.encode("utf-8"), utf8),
        ("utf-8-sig", codecs.BOM_UTF8 + "合同正文。\r\n".encode("utf-8"), "合同正文。"),
        ("gb18030", gb18030.encode("gb18030"), gb18030),
    )
    rejected = (
        (b"\xff\xff\x81", "TXT 编码无法识别，请另存为 UTF-8 或 GB18030 后重试"),
        (codecs.BOM_UTF8 + b"\xff", "TXT 编码无法识别，请另存为 UTF-8 或 GB18030 后重试"),
        (b"", "文档解析失败"),
        (" \t\r\n\r ".encode("utf-8"), "TXT 文件为空或只包含空白字符"),
        (b"clause\x01text", "TXT 文件包含不支持的控制字符"),
        (b"a" * (MAX_TEXT_CHARACTERS + 1), "TXT 文本超过处理长度限制"),
    )
    client = FakeEmbeddingClient(seed=0.2)
    client.embed_query = lambda text: client.embed([text])[0]  # type: ignore[method-assign]
    pipeline = KnowledgePipeline(
        files=RecordingFiles(),
        jobs=SqlIngestionJobStore(ingestion_db.pool),
        ingestion=KnowledgeIngestionService(ingestion_db.pool),
        vectorization=VectorizationService(ingestion_db.pool, client),
    )
    payloads = [
        _payload(content, "txt", tenant_id=tenant_id) for _encoding, content, _text in samples
    ]
    refused = [_payload(content, "txt", tenant_id=tenant_id) for content, _message in rejected]
    try:
        stored_rows = []
        for payload, (encoding, _content, text) in zip(payloads, samples, strict=True):
            job = pipeline.run_payload(payload)
            rows = _stored(ingestion_db.pool, payload, tenant_transaction)
            stored_rows.append(rows)
            assert job is not None and job.status == "ready"
            assert rows["file_type"] == "txt"
            assert rows["source_encoding"] == encoding
            assert text in rows["text"]
            assert "\ufffd" not in rows["text"]
            assert rows["vectors"] == rows["chunks"] >= 1
            assert rows["vector_width"] == 1024
            assert _metadata(rows, "txt", encoding)

        hits = VectorRetriever(ingestion_db.pool, client).search(
            tenant_id,
            "付款",
            document_id=stored_rows[0]["document_id"],
        )
        foreign_hits = VectorRetriever(ingestion_db.pool, client).search(uuid4(), "付款")
        assert hits and hits[0].content in stored_rows[0]["text"]
        assert hits[0].similarity == 1
        assert foreign_hits == []

        for payload, (_content, message) in zip(refused, rejected, strict=True):
            job = pipeline.run_payload(payload)
            rows = _stored(ingestion_db.pool, payload, tenant_transaction)
            assert job is not None and job.status == "failed" and job.error == message
            assert rows["documents"] == 0
    finally:
        for payload in (*payloads, *refused):
            _cleanup(ingestion_db.pool, payload, tenant_transaction)


def test_vector_update_failure_rolls_back_and_retry_keeps_one_document(ingestion_db):
    from app.knowledge.ingest import KnowledgeIngestionService
    from app.knowledge.ingestion_job import SqlIngestionJobStore
    from app.knowledge.vectorization import VectorizationService
    from app.persistence.postgres import tenant_transaction
    from test_vectorization import FakeEmbeddingClient, _set_chunk_update

    payload = _payload(_pdf_pages(["Clause for rollback."]), "pdf")
    client = FakeEmbeddingClient(seed=0.4)
    pipeline = KnowledgePipeline(
        files=RecordingFiles(),
        jobs=SqlIngestionJobStore(ingestion_db.pool),
        ingestion=KnowledgeIngestionService(ingestion_db.pool),
        vectorization=VectorizationService(ingestion_db.pool, client),
    )
    try:
        _set_chunk_update(ingestion_db.env, granted=False)
        failed = pipeline.run_payload(payload)
        denied = _stored(ingestion_db.pool, payload, tenant_transaction)
        assert failed is not None
        assert failed.status == "failed"
        assert failed.error == "向量写入失败"
        assert denied["documents"] == 1
        assert denied["chunks"] >= 1
        assert denied["vectors"] == 0

        _set_chunk_update(ingestion_db.env, granted=True)
        restored = pipeline.run_payload(payload)
        stored = _stored(ingestion_db.pool, payload, tenant_transaction)
        assert restored is not None and restored.status == "ready"
        assert restored.attempt == 2
        assert stored["documents"] == 1
        assert stored["chunks"] == denied["chunks"]
        assert stored["vectors"] == stored["chunks"]
        assert stored["document_id"] == denied["document_id"]
    finally:
        _set_chunk_update(ingestion_db.env, granted=True)
        _cleanup(ingestion_db.pool, payload, tenant_transaction)


def _stored(pool: object, payload: FilePayload, tenant_transaction: object) -> dict[str, object]:
    with tenant_transaction(pool, str(payload.tenant_id)) as connection:
        document = connection.execute(
            """
            select id, file_type, source_encoding
            from agent.knowledge_document
            where tenant_id = %s and file_id = %s
            """,
            (payload.tenant_id, payload.file_id),
        ).fetchone()
        if document is None:
            return {"documents": 0, "chunks": 0, "vectors": 0, "vector_width": 0, "text": "", "document_id": None}
        rows = connection.execute(
            """
            select chunk_index, content, embedding::text, metadata
            from agent.knowledge_chunk
            where tenant_id = %s and document_id = %s
            order by chunk_index
            """,
            (payload.tenant_id, document[0]),
        ).fetchall()
    widths = [len(row[2].strip()[1:-1].split(",")) for row in rows if row[2]]
    return {
        "documents": 1,
        "chunks": len(rows),
        "vectors": sum(1 for row in rows if row[2]),
        "vector_width": widths[0] if widths else 0,
        "text": " ".join(row[1] for row in rows),
        "document_id": document[0],
        "file_type": document[1],
        "source_encoding": document[2],
        "chunk_indexes": [row[0] for row in rows],
        "chunk_metadata": [row[3] for row in rows],
    }


def _metadata(rows: dict[str, object], file_type: str, source_encoding: str | None) -> bool:
    metadata = rows["chunk_metadata"]
    return bool(metadata) and all(
        item.get("file_type") == file_type and item.get("source_encoding") == source_encoding
        for item in metadata
    )


def _cleanup(pool: object, payload: FilePayload, tenant_transaction: object) -> None:
    with tenant_transaction(pool, str(payload.tenant_id)) as connection:
        connection.execute(
            "delete from agent.knowledge_ingestion where tenant_id = %s and file_id = %s",
            (payload.tenant_id, payload.file_id),
        )
        connection.execute(
            "delete from agent.knowledge_document where tenant_id = %s and file_id = %s",
            (payload.tenant_id, payload.file_id),
        )


def jobs_now():
    from datetime import datetime, timezone

    return datetime.now(timezone.utc)


def _job(**changes: object) -> IngestionJob:
    now = jobs_now()
    base = IngestionJob(
        tenant_id=uuid4(),
        file_id=uuid4(),
        contract_id=uuid4(),
        checksum="a" * 64,
        status="processing",
        stage="fetch",
        error=None,
        document_id=None,
        attempt=1,
        lease_until=now,
    )
    return replace(base, **changes)
