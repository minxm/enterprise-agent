"""Fetch one contract file from Java.

The ticket was issued for that file. This client does not send a tenant id,
an object key, or a knowledge status.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from uuid import UUID
from urllib.parse import unquote

import httpx


class FileFetchError(RuntimeError):
    """Java did not return the bound file."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.safe_message = message


@dataclass(frozen=True)
class FilePayload:
    tenant_id: UUID
    file_id: UUID
    contract_id: UUID
    filename: str
    extension: str
    checksum: str
    content: bytes


class JavaFileClient:
    def __init__(self, base_url: str, token: str, *, timeout: float = 60) -> None:
        self._base = base_url.rstrip("/")
        self._token = token
        self._timeout = timeout

    def close(self) -> None:
        return None

    def fetch(self, ticket: str, file_id: UUID, contract_id: UUID) -> FilePayload:
        url = f"{self._base}/internal/v1/files/{file_id}/content"
        headers = {
            "X-Agent-Token": self._token,
            "X-Knowledge-File-Ticket": ticket,
        }
        try:
            response = httpx.get(url, headers=headers, timeout=self._timeout)
        except httpx.HTTPError as exc:
            raise FileFetchError("文件读取失败") from exc
        if response.status_code == 401:
            raise FileFetchError("文件读取未授权")
        if response.status_code == 404:
            raise FileFetchError("文件不存在")
        if response.status_code != 200:
            raise FileFetchError("文件读取失败")
        return _payload(response, file_id, contract_id)


def _payload(response: httpx.Response, file_id: UUID, contract_id: UUID) -> FilePayload:
    try:
        tenant_id = UUID(response.headers.get("x-file-tenant", ""))
        returned_file = UUID(response.headers.get("x-file-id", ""))
        returned_contract = UUID(response.headers.get("x-contract-id", ""))
    except ValueError as exc:
        raise FileFetchError("文件读取失败") from exc
    checksum = (response.headers.get("x-file-checksum") or "").strip().lower()
    extension = (response.headers.get("x-file-extension") or "").strip().lower()
    filename = unquote(response.headers.get("x-file-name") or "").strip()
    content = response.content
    actual = hashlib.sha256(content).hexdigest()
    if (
        returned_file != file_id
        or returned_contract != contract_id
        or checksum != actual
        or extension not in {"pdf", "docx", "txt"}
        or not filename
        or not content
    ):
        raise FileFetchError("文件读取失败")
    return FilePayload(tenant_id, file_id, contract_id, filename, extension, checksum, content)
