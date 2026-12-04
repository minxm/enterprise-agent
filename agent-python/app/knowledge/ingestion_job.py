"""Knowledge-ingestion job state.

The stored-file row stays in the business schema and is not updated here.
A ready file is not a finished knowledge job. One job exists per tenant and
file id. A new upload creates a new file id, so it is a different job.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from threading import Lock
from typing import Protocol
from uuid import UUID

from psycopg_pool import ConnectionPool

from app.persistence.postgres import tenant_transaction

LEASE = timedelta(seconds=120)
_STATUSES = {"processing", "ready", "failed"}
_STAGES = {"fetch", "parse", "chunk", "embed", "store", "done"}


class IngestionJobError(RuntimeError):
    """The job row could not be updated for this attempt."""


@dataclass(frozen=True)
class IngestionJob:
    tenant_id: UUID
    file_id: UUID
    contract_id: UUID
    checksum: str
    status: str
    stage: str
    error: str | None
    document_id: UUID | None
    attempt: int
    lease_until: datetime | None


@dataclass(frozen=True)
class BeginResult:
    action: str
    job: IngestionJob


def decide(existing: IngestionJob | None, *, checksum: str, now: datetime) -> str:
    """Return start, reuse, busy, or retry.

    A live processing lease is left alone. A failed job, an expired lease, or
    a checksum change can be taken over. The same checksum on a ready job is
    not processed again.
    """
    if existing is None:
        return "start"
    if existing.status == "ready" and existing.checksum == checksum:
        return "reuse"
    if (
        existing.status == "processing"
        and existing.lease_until is not None
        and existing.lease_until > now
        and existing.checksum == checksum
    ):
        return "busy"
    return "retry"


class IngestionJobStore(Protocol):
    def begin(
        self,
        *,
        tenant_id: UUID,
        file_id: UUID,
        contract_id: UUID,
        checksum: str,
    ) -> BeginResult: ...

    def mark_stage(self, job: IngestionJob, stage: str) -> IngestionJob: ...

    def fail(self, job: IngestionJob, stage: str, message: str) -> IngestionJob: ...

    def succeed(self, job: IngestionJob, document_id: UUID) -> IngestionJob: ...

    def get(self, tenant_id: UUID, file_id: UUID) -> IngestionJob | None: ...


class MemoryIngestionJobStore:
    """In-process store used by tests. Production uses the SQL store."""

    def __init__(self) -> None:
        self._rows: dict[tuple[UUID, UUID], IngestionJob] = {}
        self._lock = Lock()

    def begin(
        self,
        *,
        tenant_id: UUID,
        file_id: UUID,
        contract_id: UUID,
        checksum: str,
    ) -> BeginResult:
        now = datetime.now(timezone.utc)
        with self._lock:
            current = self._rows.get((tenant_id, file_id))
            action = decide(current, checksum=checksum, now=now)
            if action in {"reuse", "busy"}:
                assert current is not None
                return BeginResult(action, current)
            attempt = 1 if current is None else current.attempt + 1
            job = IngestionJob(
                tenant_id=tenant_id,
                file_id=file_id,
                contract_id=contract_id,
                checksum=checksum,
                status="processing",
                stage="fetch",
                error=None,
                document_id=None if current is None else current.document_id,
                attempt=attempt,
                lease_until=now + LEASE,
            )
            self._rows[(tenant_id, file_id)] = job
            return BeginResult("start", job)

    def mark_stage(self, job: IngestionJob, stage: str) -> IngestionJob:
        return self._update(job, stage=stage, lease_until=datetime.now(timezone.utc) + LEASE)

    def fail(self, job: IngestionJob, stage: str, message: str) -> IngestionJob:
        text = message.strip()[:500] or "知识处理失败"
        return self._update(job, status="failed", stage=stage, error=text, lease_until=None)

    def succeed(self, job: IngestionJob, document_id: UUID) -> IngestionJob:
        return self._update(
            job,
            status="ready",
            stage="done",
            error=None,
            document_id=document_id,
            lease_until=None,
        )

    def get(self, tenant_id: UUID, file_id: UUID) -> IngestionJob | None:
        with self._lock:
            return self._rows.get((tenant_id, file_id))

    def _update(self, job: IngestionJob, **changes: object) -> IngestionJob:
        _require_stage(str(changes.get("stage", job.stage)))
        with self._lock:
            current = self._rows.get((job.tenant_id, job.file_id))
            if current is None or current.attempt != job.attempt:
                raise IngestionJobError("知识处理租约已失效")
            updated = replace(current, **changes)
            self._rows[(job.tenant_id, job.file_id)] = updated
            return updated


class SqlIngestionJobStore:
    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    def begin(
        self,
        *,
        tenant_id: UUID,
        file_id: UUID,
        contract_id: UUID,
        checksum: str,
    ) -> BeginResult:
        with tenant_transaction(self._pool, str(tenant_id)) as connection:
            connection.execute(
                "select pg_advisory_xact_lock(hashtext(%s)::bigint)",
                (f"knowledge-ingestion:{tenant_id}:{file_id}",),
            ).fetchone()
            current, now = _lock_row(connection, tenant_id, file_id)
            action = decide(current, checksum=checksum, now=now)
            if action in {"reuse", "busy"}:
                assert current is not None
                return BeginResult(action, current)
            attempt = 1 if current is None else current.attempt + 1
            document_id = None if current is None else current.document_id
            row = connection.execute(
                """
                insert into agent.knowledge_ingestion (
                    tenant_id, file_id, contract_id, checksum, status, stage,
                    error_message, document_id, attempt, lease_until
                ) values (
                    %s, %s, %s, %s, 'processing', 'fetch', null, %s, %s,
                    now() + make_interval(secs => %s)
                )
                on conflict (tenant_id, file_id) do update set
                    contract_id = excluded.contract_id,
                    checksum = excluded.checksum,
                    status = 'processing',
                    stage = 'fetch',
                    error_message = null,
                    document_id = excluded.document_id,
                    attempt = excluded.attempt,
                    lease_until = excluded.lease_until,
                    updated_at = now()
                returning tenant_id, file_id, contract_id, checksum, status, stage,
                          error_message, document_id, attempt, lease_until, now()
                """,
                (tenant_id, file_id, contract_id, checksum, document_id, attempt, int(LEASE.total_seconds())),
            ).fetchone()
            if row is None:
                raise IngestionJobError("知识处理状态没有写入")
            return BeginResult("start", _job(row))

    def mark_stage(self, job: IngestionJob, stage: str) -> IngestionJob:
        return self._write(
            job,
            """
            update agent.knowledge_ingestion
            set stage = %s,
                lease_until = now() + make_interval(secs => %s),
                updated_at = now()
            where tenant_id = %s and file_id = %s and attempt = %s and status = 'processing'
            returning tenant_id, file_id, contract_id, checksum, status, stage,
                      error_message, document_id, attempt, lease_until, now()
            """,
            (stage, int(LEASE.total_seconds()), job.tenant_id, job.file_id, job.attempt),
        )

    def fail(self, job: IngestionJob, stage: str, message: str) -> IngestionJob:
        text = message.strip()[:500] or "知识处理失败"
        return self._write(
            job,
            """
            update agent.knowledge_ingestion
            set status = 'failed',
                stage = %s,
                error_message = %s,
                lease_until = null,
                updated_at = now()
            where tenant_id = %s and file_id = %s and attempt = %s and status = 'processing'
            returning tenant_id, file_id, contract_id, checksum, status, stage,
                      error_message, document_id, attempt, lease_until, now()
            """,
            (stage, text, job.tenant_id, job.file_id, job.attempt),
        )

    def succeed(self, job: IngestionJob, document_id: UUID) -> IngestionJob:
        return self._write(
            job,
            """
            update agent.knowledge_ingestion
            set status = 'ready',
                stage = 'done',
                error_message = null,
                document_id = %s,
                lease_until = null,
                updated_at = now()
            where tenant_id = %s and file_id = %s and attempt = %s and status = 'processing'
            returning tenant_id, file_id, contract_id, checksum, status, stage,
                      error_message, document_id, attempt, lease_until, now()
            """,
            (document_id, job.tenant_id, job.file_id, job.attempt),
        )

    def get(self, tenant_id: UUID, file_id: UUID) -> IngestionJob | None:
        with tenant_transaction(self._pool, str(tenant_id)) as connection:
            row = connection.execute(
                """
                select tenant_id, file_id, contract_id, checksum, status, stage,
                       error_message, document_id, attempt, lease_until, now()
                from agent.knowledge_ingestion
                where tenant_id = %s and file_id = %s
                """,
                (tenant_id, file_id),
            ).fetchone()
        if row is None:
            return None
        return _job(row)

    def _write(self, job: IngestionJob, statement: str, parameters: tuple[object, ...]) -> IngestionJob:
        with tenant_transaction(self._pool, str(job.tenant_id)) as connection:
            row = connection.execute(statement, parameters).fetchone()
        if row is None:
            raise IngestionJobError("知识处理租约已失效")
        return _job(row)


def _lock_row(connection: object, tenant_id: UUID, file_id: UUID) -> tuple[IngestionJob | None, datetime]:
    row = connection.execute(
        """
        select tenant_id, file_id, contract_id, checksum, status, stage,
               error_message, document_id, attempt, lease_until, now()
        from agent.knowledge_ingestion
        where tenant_id = %s and file_id = %s
        for update
        """,
        (tenant_id, file_id),
    ).fetchone()
    if row is None:
        clock = connection.execute("select now()").fetchone()
        return None, clock[0]
    return _job(row), row[10]


def _job(row: object) -> IngestionJob:
    status = row[4]
    stage = row[5]
    if status not in _STATUSES or stage not in _STAGES:
        raise IngestionJobError("知识处理状态无法识别")
    return IngestionJob(
        tenant_id=row[0],
        file_id=row[1],
        contract_id=row[2],
        checksum=row[3],
        status=status,
        stage=stage,
        error=row[6],
        document_id=row[7],
        attempt=row[8],
        lease_until=row[9],
    )


def _require_stage(stage: str) -> None:
    if stage not in _STAGES:
        raise IngestionJobError("知识处理阶段无法识别")
