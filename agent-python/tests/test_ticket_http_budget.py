"""Ticket redeem uses a private client and one wall-clock budget. It does not retry."""

from __future__ import annotations

import socket
import threading
import time

import httpx
import pytest

from app.clients.java_backend.client import JavaBackendClient, JavaBackendError


def _grant(ticket: str) -> dict[str, object]:
    return {
        "data": {
            "tenantId": "00000000-0000-4000-8000-00000000e098",
            "actorId": "00000000-0000-4000-8000-00000000a098",
            "conversationId": "00000000-0000-4000-8000-00000000c098",
            "action": "knowledge_qa_stream",
            "allowTenantRead": False,
            "expiresAt": "2026-12-01T08:00:00Z",
        }
    }


def test_a_lost_response_is_not_retried() -> None:
    calls = {"count": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(500, json={"message": "lost"})

    client = JavaBackendClient("http://java.test", "token", timeout=1, transport=httpx.MockTransport(handler))
    with pytest.raises(JavaBackendError, match="暂时不可用"):
        client.redeem_knowledge_qa_ticket("ticket-does-not-matter-0001")
    assert calls["count"] == 1
    client.close()


def test_slow_drip_ends_the_calling_thread_without_a_leftover_watcher() -> None:
    closed = threading.Event()
    calls = {"count": 0}
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    def serve() -> None:
        connection, _address = listener.accept()
        calls["count"] += 1
        connection.settimeout(0.5)
        data = b""
        try:
            while b"\r\n\r\n" not in data:
                piece = connection.recv(4096)
                if not piece:
                    closed.set()
                    return
                data += piece
            deadline = time.time() + 3
            while time.time() < deadline:
                connection.sendall(b"H")
                time.sleep(0.2)
        except OSError:
            closed.set()
            return
        connection.close()

    threading.Thread(target=serve, daemon=True).start()
    client = JavaBackendClient(f"http://127.0.0.1:{port}", "token", timeout=0.55)
    before = {thread.ident for thread in threading.enumerate()}
    caller = threading.get_ident()
    started = time.monotonic()
    with pytest.raises(JavaBackendError, match="暂时不可用"):
        assert threading.get_ident() == caller
        client.redeem_knowledge_qa_ticket("slow-ticket-abcdefghijklmnopqrst")
    elapsed = time.monotonic() - started
    after = {thread.ident for thread in threading.enumerate()}
    assert elapsed < 1.3
    assert calls["count"] == 1
    assert closed.wait(1)
    assert after - before == set()
    client.close()
    listener.close()


def test_one_timeout_does_not_close_another_request() -> None:
    ready = threading.Event()
    release = threading.Event()
    calls = {"fast": 0, "slow": 0}
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    port = listener.getsockname()[1]

    def serve() -> None:
        while True:
            try:
                connection, _address = listener.accept()
            except OSError:
                return
            threading.Thread(target=_handle, args=(connection,), daemon=True).start()

    def _handle(connection: socket.socket) -> None:
        connection.settimeout(2)
        data = b""
        try:
            while b"\r\n\r\n" not in data:
                piece = connection.recv(4096)
                if not piece:
                    return
                data += piece
            slow = b"slow-ticket" in data
            if slow:
                calls["slow"] += 1
                ready.set()
                deadline = time.time() + 3
                while time.time() < deadline:
                    connection.sendall(b"H")
                    time.sleep(0.15)
                return
            calls["fast"] += 1
            release.wait(2)
            body = (
                b'{"data":{"tenantId":"00000000-0000-4000-8000-00000000e098",'
                b'"actorId":"00000000-0000-4000-8000-00000000a098",'
                b'"conversationId":"00000000-0000-4000-8000-00000000c098",'
                b'"action":"knowledge_qa_stream","allowTenantRead":false,'
                b'"expiresAt":"2026-12-01T08:00:00Z"}}'
            )
            connection.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                + str(len(body)).encode()
                + b"\r\nConnection: close\r\n\r\n"
                + body
            )
        except OSError:
            return
        finally:
            try:
                connection.close()
            except OSError:
                pass

    threading.Thread(target=serve, daemon=True).start()
    client = JavaBackendClient(f"http://127.0.0.1:{port}", "token", timeout=0.6)
    outcome: dict[str, object] = {}

    def slow() -> None:
        try:
            client.redeem_knowledge_qa_ticket("slow-ticket-abcdefghijklmnopqrst")
            outcome["slow"] = "returned"
        except JavaBackendError as exc:
            outcome["slow"] = exc.code

    def fast() -> None:
        ready.wait(2)
        try:
            grant = client.redeem_knowledge_qa_ticket("fast-ticket-abcdefghijklmnopqrst")
            outcome["fast"] = grant.tenant_id
        except JavaBackendError as exc:
            outcome["fast"] = exc.code

    slow_thread = threading.Thread(target=slow)
    fast_thread = threading.Thread(target=fast)
    slow_thread.start()
    fast_thread.start()
    assert ready.wait(2)
    release.set()
    fast_thread.join(3)
    slow_thread.join(3)
    assert outcome.get("fast") is not None
    assert str(outcome["fast"]) == "00000000-0000-4000-8000-00000000e098"
    assert outcome.get("slow") == "unavailable"
    assert calls["fast"] == 1
    assert calls["slow"] == 1
    assert not slow_thread.is_alive()
    assert not fast_thread.is_alive()
    names = [thread.name for thread in threading.enumerate()]
    assert not any(name.endswith("-http-budget") for name in names)
    client.close()
    listener.close()
