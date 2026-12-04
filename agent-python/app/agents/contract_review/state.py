"""State for one contract-review thread.

tenant_id and thread_id are copied from the Java approval record when the run
starts. They are not taken from the browser.
"""

from __future__ import annotations

from typing import TypedDict


class ContractReviewState(TypedDict, total=False):
    approval_id: str
    tenant_id: str
    contract_id: str
    thread_id: str
    decision: str | None
    status: str
    branch: str
    outcome: str
    applied: int
    review: dict
