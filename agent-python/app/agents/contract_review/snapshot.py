"""Server-side approval snapshot for the node that is currently running.

The snapshot is loaded by the service after Java redeems a ticket. Graph state
can keep identifiers. It does not keep the ticket, and the node does not trust
the value passed to Command(resume).
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any

_CURRENT: ContextVar[dict[str, Any] | None] = ContextVar("contract_review_snapshot", default=None)


def current_snapshot() -> dict[str, Any] | None:
    value = _CURRENT.get()
    if value is None:
        return None
    return dict(value)


def bind_snapshot(snapshot: dict[str, Any]):
    return _CURRENT.set(dict(snapshot))


def reset_snapshot(token) -> None:
    _CURRENT.reset(token)
