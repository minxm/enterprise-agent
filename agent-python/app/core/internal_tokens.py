"""Shared internal-token rules for Java and Python.

The current token is sent on every outbound call and accepted inbound.
The previous token is accepted inbound only until an absolute UTC instant.
Empty material never matches, so a missing token cannot become anonymous access.
"""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone

_MAX_TOKEN_LENGTH = 256
_MAX_PREVIOUS_AGE = timedelta(hours=24)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def outbound_internal_token(current: str) -> str:
    """Return the token placed on callbacks. The previous token is never sent."""
    if not isinstance(current, str):
        raise RuntimeError("AGENT_INTERNAL_TOKEN 格式不合法")
    try:
        return _token_material(current, "AGENT_INTERNAL_TOKEN", allow_empty=False)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from None


def request_accepted(current: str, previous: str, until_text: str, provided: str | None, *, now: datetime) -> bool:
    """Compare every still-valid candidate, then combine the results."""
    given = provided or ""
    current_match = _equals(current, given)
    previous_match = False
    active_previous = _active_previous(previous, until_text, now)
    if active_previous:
        previous_match = _equals(active_previous, given)
    return current_match or previous_match


def validate_internal_tokens(
    current: str,
    previous: str,
    until_text: str,
    *,
    now: datetime,
    production: bool,
) -> tuple[str, str, str]:
    """Normalize configuration once. Token bytes are not rewritten."""
    if not isinstance(current, str) or not isinstance(previous, str) or not isinstance(until_text, str):
        raise ValueError("AGENT_INTERNAL_TOKEN 格式不合法")
    if production and current == "":
        raise ValueError("AGENT_INTERNAL_TOKEN 不能为空")
    current_token = _token_material(current, "AGENT_INTERNAL_TOKEN", allow_empty=not production)
    previous_token = _token_material(previous, "AGENT_INTERNAL_TOKEN_PREVIOUS", allow_empty=True)
    if previous_token == "" and until_text == "":
        return current_token, "", ""
    if previous_token == "" or until_text == "":
        raise ValueError("AGENT_INTERNAL_TOKEN_PREVIOUS 必须同时配置截止时间")
    if current_token == "":
        raise ValueError("AGENT_INTERNAL_TOKEN 不能为空")
    if previous_token == current_token:
        raise ValueError("AGENT_INTERNAL_TOKEN_PREVIOUS 不能与当前 Token 相同")
    until = parse_until(until_text)
    if not until > now:
        raise ValueError("AGENT_INTERNAL_TOKEN_PREVIOUS_UNTIL 必须晚于当前时间")
    if until - now > _MAX_PREVIOUS_AGE:
        raise ValueError("AGENT_INTERNAL_TOKEN_PREVIOUS_UNTIL 不能超过当前时间 24 小时")
    return current_token, previous_token, _canonical_until(until)


def parse_until(value: str) -> datetime:
    if (
        not isinstance(value, str)
        or value == ""
        or any(char in value for char in "\r\n")
        or value != value.strip()
        or "T" not in value
        or len(value) > 64
    ):
        raise ValueError("AGENT_INTERNAL_TOKEN_PREVIOUS_UNTIL 格式不合法")
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise ValueError("AGENT_INTERNAL_TOKEN_PREVIOUS_UNTIL 格式不合法") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("AGENT_INTERNAL_TOKEN_PREVIOUS_UNTIL 必须带时区")
    return parsed.astimezone(timezone.utc)


def _token_material(value: str, name: str, *, allow_empty: bool) -> str:
    if value == "":
        if allow_empty:
            return ""
        raise ValueError(f"{name} 不能为空")
    if (
        any(char in value for char in "\r\n")
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
        or value != value.strip()
    ):
        raise ValueError(f"{name} 格式不合法")
    if len(value) > _MAX_TOKEN_LENGTH:
        raise ValueError(f"{name} 过长")
    return value


def _active_previous(previous: str, until_text: str, now: datetime) -> str:
    if not previous or not until_text:
        return ""
    try:
        until = parse_until(until_text)
    except ValueError:
        return ""
    if now < until:
        return previous
    return ""


def _canonical_until(until: datetime) -> str:
    utc_value = until.astimezone(timezone.utc).replace(tzinfo=None)
    timespec = "microseconds" if utc_value.microsecond else "seconds"
    return utc_value.isoformat(timespec=timespec) + "Z"


def _equals(expected: str, provided: str) -> bool:
    if not expected:
        return False
    if len(expected) != len(provided):
        secrets.compare_digest(expected, expected)
        return False
    return secrets.compare_digest(expected, provided)
