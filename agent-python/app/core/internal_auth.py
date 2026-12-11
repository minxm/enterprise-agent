"""Shared internal token check for every /internal/v1 route.

Java and Python compare the same header value. An empty server token rejects
every caller. The previous token is accepted only before its absolute expiry.
"""

from __future__ import annotations

from fastapi import Header, HTTPException

from app.core.config import settings
from app.core.internal_tokens import request_accepted, utc_now

TOKEN_HEADER = "X-Agent-Token"


def require_gateway(x_agent_token: str | None = Header(default=None, alias=TOKEN_HEADER)) -> None:
    if not request_accepted(
        settings.agent_internal_token,
        settings.agent_internal_token_previous,
        settings.agent_internal_token_previous_until,
        x_agent_token,
        now=utc_now(),
    ):
        raise HTTPException(status_code=401, detail="未认证")
