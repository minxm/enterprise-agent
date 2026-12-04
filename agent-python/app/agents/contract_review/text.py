"""Read the ingested text for one file.

The review may quote only rows stored for that file id. It does not run a
similarity search and does not treat recalled chunks from other files as the
contract.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from psycopg_pool import ConnectionPool

from app.persistence.postgres import tenant_transaction

_READER: ContextVar[Any] = ContextVar("contract_review_reader", default=None)


@dataclass(frozen=True)
class ContractChunk:
    document_id: str
    checksum: str
    chunk_id: str
    chunk_index: int
    content: str


class ContractTextReader(Protocol):
    def read(self, task: dict[str, Any]) -> dict[str, Any]:
        """Return a structured review grounded in the ingested document."""


def current_reader() -> ContractTextReader | None:
    value = _READER.get()
    return value if value is not None else None


def bind_reader(reader: ContractTextReader | None):
    return _READER.set(reader)


def reset_reader(token) -> None:
    _READER.reset(token)


def build_review(task: dict[str, Any], rows: list[tuple[str, str, int, str]]) -> dict[str, Any]:
    if not rows:
        from app.agents.contract_review.service import ReviewFlowError

        raise ReviewFlowError(409, "知识入库尚未完成")
    excerpts: list[dict[str, Any]] = []
    pieces: list[str] = []
    for _document_id, _checksum, index, content in rows:
        text = content.strip()
        pieces.append(text)
        excerpts.append({"chunkIndex": index, "text": text[:500]})
    joined = "\n".join(pieces)
    findings = [{"code": "ingested_text", "message": "审查依据是该文件已入库的文本，不是检索召回。"}]
    if any(token in joined for token in ("付款", "Payment", "payment")):
        findings.append({"code": "payment_term", "message": "入库文本包含付款条款。"})
    if any(token in joined for token in ("保密", "Confidentiality", "confidential")):
        findings.append({"code": "confidentiality", "message": "入库文本包含保密条款。"})
    document_id, checksum, _index, _content = rows[0]
    return {
        "contractId": task.get("contract_id"),
        "fileId": task.get("file_id"),
        "versionId": task.get("version_id"),
        "documentId": document_id,
        "checksum": checksum,
        "source": "ingested_document",
        "chunkCount": len(rows),
        "excerpts": excerpts[:20],
        "findings": findings,
    }


class SqlContractText:
    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    def read(self, task: dict[str, Any]) -> dict[str, Any]:
        chunks = self.load_chunks(task)
        return build_review(
            task,
            [(chunk.document_id, chunk.checksum, chunk.chunk_index, chunk.content) for chunk in chunks],
        )

    def load_chunks(self, task: dict[str, Any]) -> list[ContractChunk]:
        try:
            tenant_id = UUID(str(task.get("tenant_id")))
            file_id = UUID(str(task.get("file_id")))
        except (TypeError, ValueError) as exc:
            from app.agents.contract_review.service import ReviewFlowError

            raise ReviewFlowError(409, "合同原文未绑定") from exc
        with tenant_transaction(self._pool, str(tenant_id)) as connection:
            rows = connection.execute(
                """
                select d.id::text, d.file_checksum, c.id::text, c.chunk_index, c.content
                from agent.knowledge_document d
                join agent.knowledge_chunk c
                  on c.document_id = d.id and c.tenant_id = d.tenant_id
                where d.tenant_id = %s and d.file_id = %s
                order by c.chunk_index, c.id
                """,
                (tenant_id, file_id),
            ).fetchall()
        chunks: list[ContractChunk] = []
        for document_id, checksum, chunk_id, chunk_index, content in rows:
            if (
                not isinstance(document_id, str)
                or not isinstance(checksum, str)
                or not isinstance(chunk_id, str)
                or type(chunk_index) is not int
                or not isinstance(content, str)
            ):
                from app.agents.contract_review.service import ReviewFlowError

                raise ReviewFlowError(409, "合同原文未绑定")
            chunks.append(
                ContractChunk(
                    document_id=document_id,
                    checksum=checksum,
                    chunk_id=chunk_id,
                    chunk_index=chunk_index,
                    content=content,
                )
            )
        if not chunks:
            from app.agents.contract_review.service import ReviewFlowError

            raise ReviewFlowError(409, "知识入库尚未完成")
        return chunks
