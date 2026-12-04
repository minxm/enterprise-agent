"""The model HTTP budget is a wall clock, not a per-read socket timeout."""

from __future__ import annotations

import socket
import threading
import time

import httpx
import pytest

from app.models.chat import ChatAPIError, ChatClient


def test_retry_backoff_cannot_outlive_the_budget() -> None:
    calls: list[float] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(time.monotonic())
        return httpx.Response(500, json={"message": "busy"})

    client = ChatClient(
        api_key="local-test-key",
        timeout_seconds=0.35,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleeper=time.sleep,
    )
    started = time.monotonic()
    with pytest.raises(ChatAPIError, match="HTTP 500"):
        client.complete(system="系统", user="问题")
    assert len(calls) >= 2
    assert calls[-1] - calls[0] < 0.5
    assert time.monotonic() - started < 0.8


def test_slow_drip_closes_the_socket_inside_the_budget() -> None:
    closed = threading.Event()
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    def serve() -> None:
        connection, _address = listener.accept()
        connection.settimeout(0.5)
        data = b""
        try:
            while b"\r\n\r\n" not in data:
                piece = connection.recv(4096)
                if not piece:
                    closed.set()
                    return
                data += piece
            header, _, rest = data.partition(b"\r\n\r\n")
            length = 0
            for line in header.split(b"\r\n"):
                if line.lower().startswith(b"content-length:"):
                    length = int(line.split(b":", 1)[1].strip())
            while len(rest) < length:
                piece = connection.recv(4096)
                if not piece:
                    closed.set()
                    return
                rest += piece
            deadline = time.time() + 3
            while time.time() < deadline:
                connection.sendall(b"H")
                time.sleep(0.25)
        except OSError:
            closed.set()
            return
        connection.close()

    threading.Thread(target=serve, daemon=True).start()
    client = ChatClient(
        api_key="local-test-key",
        base_url=f"http://127.0.0.1:{port}/v1",
        timeout_seconds=0.6,
        sleeper=time.sleep,
    )
    before = {thread.ident for thread in threading.enumerate()}
    started = time.monotonic()
    with pytest.raises(ChatAPIError, match="超时"):
        client.complete(system="系统", user="问题")
    elapsed = time.monotonic() - started
    after = {thread.ident for thread in threading.enumerate()}
    assert elapsed < 1.2
    assert closed.wait(1)
    assert after - before == set()
    listener.close()


def test_silent_hang_ends_the_calling_thread() -> None:
    closed = threading.Event()
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    def serve() -> None:
        connection, _address = listener.accept()
        connection.settimeout(0.2)
        data = b""
        try:
            while b"\r\n\r\n" not in data:
                piece = connection.recv(4096)
                if not piece:
                    closed.set()
                    return
                data += piece
            while True:
                try:
                    piece = connection.recv(1)
                except TimeoutError:
                    continue
                if not piece:
                    closed.set()
                    return
        except OSError:
            closed.set()

    threading.Thread(target=serve, daemon=True).start()
    caller = threading.get_ident()
    client = ChatClient(
        api_key="local-test-key",
        base_url=f"http://127.0.0.1:{port}/v1",
        timeout_seconds=0.4,
        sleeper=time.sleep,
    )
    started = time.monotonic()
    with pytest.raises(ChatAPIError, match="超时"):
        assert threading.get_ident() == caller
        client.complete(system="系统", user="问题")
    assert threading.get_ident() == caller
    assert time.monotonic() - started < 1.2
    assert closed.wait(1)
    listener.close()
