"""Dual-token overlap for the internal service credential."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException

from app.clients.java_backend.approval_client import ContractApprovalClient
from app.clients.java_backend.client import JavaBackendClient
from app.clients.java_backend.file_client import FileFetchError, JavaFileClient
from app.core.config import Settings, settings
from app.core.internal_auth import require_gateway
from app.core.internal_tokens import (
    outbound_internal_token,
    request_accepted,
    utc_now,
    validate_internal_tokens,
)

NOW = datetime(2026, 12, 8, 0, 0, tzinfo=timezone.utc)
CURRENT = "current-token-value"
PREVIOUS = "previous-token-value"


def _until(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).replace(tzinfo=None).isoformat(timespec="microseconds") + "Z"


def _validate(current: str, previous: str = "", until: str = "", *, now: datetime = NOW, production: bool = False):
    return validate_internal_tokens(current, previous, until, now=now, production=production)


def test_current_token_is_accepted_and_previous_token_is_not_sent():
    _validate(CURRENT, PREVIOUS, _until(NOW + timedelta(hours=1)))
    assert request_accepted(CURRENT, PREVIOUS, _until(NOW + timedelta(hours=1)), CURRENT, now=NOW)
    assert outbound_internal_token(CURRENT) == CURRENT
    assert outbound_internal_token(CURRENT) != PREVIOUS


def test_previous_token_boundaries():
    until = NOW + timedelta(hours=2)
    text = _until(until)
    assert request_accepted(CURRENT, PREVIOUS, text, PREVIOUS, now=until - timedelta(microseconds=1))
    assert not request_accepted(CURRENT, PREVIOUS, text, PREVIOUS, now=until)
    assert not request_accepted(CURRENT, PREVIOUS, text, PREVIOUS, now=until + timedelta(microseconds=1))
    assert request_accepted(CURRENT, PREVIOUS, text, CURRENT, now=until + timedelta(hours=1))


def test_wrong_and_empty_tokens_are_rejected():
    text = _until(NOW + timedelta(hours=1))
    assert not request_accepted(CURRENT, PREVIOUS, text, "other-token-value", now=NOW)
    assert not request_accepted(CURRENT, PREVIOUS, text, "", now=NOW)
    assert not request_accepted(CURRENT, PREVIOUS, text, None, now=NOW)
    assert not request_accepted("", "", "", "", now=NOW)
    assert not request_accepted("", "", "", None, now=NOW)


def test_configuration_rejects_incomplete_or_illegal_material():
    with pytest.raises(ValueError, match="AGENT_INTERNAL_TOKEN 不能为空"):
        _validate("", production=True)
    with pytest.raises(ValueError, match="必须同时配置截止时间"):
        _validate(CURRENT, PREVIOUS, "")
    with pytest.raises(ValueError, match="必须同时配置截止时间"):
        _validate(CURRENT, "", _until(NOW + timedelta(hours=1)))
    with pytest.raises(ValueError, match="不能超过当前时间 24 小时"):
        _validate(CURRENT, PREVIOUS, _until(NOW + timedelta(hours=24, microseconds=1)))
    _validate(CURRENT, PREVIOUS, _until(NOW + timedelta(hours=24)))
    with pytest.raises(ValueError, match="必须晚于当前时间"):
        _validate(CURRENT, PREVIOUS, _until(NOW))
    with pytest.raises(ValueError, match="不能与当前 Token 相同"):
        _validate(CURRENT, CURRENT, _until(NOW + timedelta(hours=1)))
    for value in (CURRENT + "\n", " " + CURRENT, CURRENT + "\r", "line\nbreak"):
        with pytest.raises(ValueError, match="格式不合法") as rejected:
            _validate(value, production=True)
        assert value not in str(rejected.value)
        assert CURRENT not in str(rejected.value)
    with pytest.raises(ValueError, match="必须带时区"):
        _validate(CURRENT, PREVIOUS, "2026-12-08T01:00:00")
    with pytest.raises(ValueError, match="格式不合法"):
        _validate(CURRENT, PREVIOUS, "2026-12-08T01:00:00Z\n")


def test_prod_settings_refuse_a_missing_current_token():
    with pytest.raises(ValueError, match="AGENT_INTERNAL_TOKEN"):
        Settings(
            app_env="prod",
            enterprise_infra_enabled=True,
            postgres_host="127.0.0.1",
            postgres_db="enterprise",
            agent_app_user="agent_app",
            agent_app_password="app-secret",
            agent_migrator_user="agent_migrator",
            redis_host="127.0.0.1",
            redis_password="redis-secret",
            agent_internal_token="",
            java_base_url="http://127.0.0.1:8080",
        )


def test_dev_empty_token_still_rejects_internal_requests(monkeypatch):
    monkeypatch.setattr(settings, "agent_internal_token", "")
    monkeypatch.setattr(settings, "agent_internal_token_previous", "")
    monkeypatch.setattr(settings, "agent_internal_token_previous_until", "")
    with pytest.raises(HTTPException) as caught:
        require_gateway(None)
    assert caught.value.status_code == 401
    assert caught.value.detail == "未认证"


def test_gateway_accepts_current_and_unexpired_previous_only(monkeypatch):
    until = utc_now() + timedelta(minutes=30)
    monkeypatch.setattr(settings, "agent_internal_token", CURRENT)
    monkeypatch.setattr(settings, "agent_internal_token_previous", PREVIOUS)
    monkeypatch.setattr(settings, "agent_internal_token_previous_until", _until(until))
    require_gateway(CURRENT)
    require_gateway(PREVIOUS)
    monkeypatch.setattr("app.core.internal_auth.utc_now", lambda: until)
    require_gateway(CURRENT)
    with pytest.raises(HTTPException) as caught:
        require_gateway(PREVIOUS)
    assert caught.value.status_code == 401


def test_gateway_errors_do_not_echo_the_token(caplog, monkeypatch):
    monkeypatch.setattr(settings, "agent_internal_token", CURRENT)
    monkeypatch.setattr(settings, "agent_internal_token_previous", "")
    monkeypatch.setattr(settings, "agent_internal_token_previous_until", "")
    caplog.set_level(logging.DEBUG)
    with pytest.raises(HTTPException) as caught:
        require_gateway("wrong-token-value")
    assert caught.value.detail == "未认证"
    assert CURRENT not in caplog.text
    assert "wrong-token-value" not in caplog.text
    assert CURRENT not in str(caught.value.detail)


def test_callbacks_send_only_the_current_token(monkeypatch):
    seen: list[str] = []

    def file_get(url, headers, timeout):
        seen.append(headers["X-Agent-Token"])
        return httpx.Response(401, request=httpx.Request("GET", url))

    class ApprovalHttp:
        def __init__(self, *args, **kwargs):
            pass

        def get(self, url, headers):
            seen.append(headers["X-Agent-Token"])
            return httpx.Response(401, json={"message": "未认证"}, request=httpx.Request("GET", url))

        def close(self):
            return None

    def backend_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["X-Agent-Token"])
        return httpx.Response(401, json={"message": "未认证"})

    monkeypatch.setattr("app.clients.java_backend.file_client.httpx.get", file_get)
    token = outbound_internal_token(CURRENT)
    with pytest.raises(FileFetchError):
        JavaFileClient("http://java", token).fetch("t" * 24, uuid4(), uuid4())
    with monkeypatch.context() as approval_patch:
        approval_patch.setattr("app.clients.java_backend.approval_client.httpx.Client", ApprovalHttp)
        with pytest.raises(Exception):
            ContractApprovalClient("http://java", token).fetch(str(uuid4()), "t" * 24)
    with pytest.raises(Exception):
        JavaBackendClient("http://java", token, transport=httpx.MockTransport(backend_handler)).get_contract_by_number(
            "C-1", "t" * 24
        )
    assert seen == [CURRENT, CURRENT, CURRENT]
    assert PREVIOUS not in seen
