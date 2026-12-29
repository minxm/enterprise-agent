"""Read an approval task from Java. This client has no write methods."""

from __future__ import annotations

from typing import Any

import httpx

from app.agents.contract_review.service import ReviewFlowError

_FIELDS = {
    "approvalId": "approval_id",
    "tenantId": "tenant_id",
    "contractId": "contract_id",
    "threadId": "thread_id",
    "status": "status",
    "decision": "decision",
    "version": "version",
    "requestedBy": "requested_by",
    "fileId": "file_id",
    "versionId": "version_id",
    "reviewMode": "review_mode",
}


class ContractApprovalClient:
    def __init__(self, base_url: str, token: str, timeout: float = 5.0) -> None:
        self._base = base_url.rstrip("/")
        self._token = token
        self._http = httpx.Client(timeout=timeout)

    def close(self) -> None:
        self._http.close()

    def fetch(self, approval_id: str, ticket: str) -> dict[str, Any]:
        try:
            response = self._http.get(
                f"{self._base}/internal/v1/approval-tasks/{approval_id}",
                headers={"X-Agent-Token": self._token, "X-Actor-Ticket": ticket},
            )
        except httpx.HTTPError as exc:
            raise ReviewFlowError(502, "审批任务读取失败") from exc
        if response.status_code in {401, 403}:
            raise ReviewFlowError(401, "未认证")
        if response.status_code == 404:
            raise ReviewFlowError(404, "审批任务不存在")
        if response.status_code != 200:
            raise ReviewFlowError(502, "审批任务读取失败")
        try:
            body = response.json()
        except ValueError as exc:
            raise ReviewFlowError(502, "审批任务读取失败") from exc
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, dict):
            raise ReviewFlowError(502, "审批任务读取失败")
        task: dict[str, Any] = {}
        for source, target in _FIELDS.items():
            if source in data:
                task[target] = data[source]
        for key in ("approval_id", "tenant_id", "contract_id", "thread_id", "status", "decision", "version"):
            if key in data and key not in task:
                task[key] = data[key]
        if task.get("decision") is None:
            task["decision"] = None
        return task
