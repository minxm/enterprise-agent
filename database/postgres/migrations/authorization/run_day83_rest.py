"""Finish the Day83 cases that need an issued grant while Python is down."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import psycopg
from psycopg.rows import tuple_row

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
import sys
sys.path.insert(0, str(ROOT / "agent-python"))
from app.persistence.authorization_transaction import AuthorizationTransactionFailed, FailClosedConnection  # noqa: E402

JAVA = os.environ["DAY83_JAVA_PORT"]
PYTHON_PORT = os.environ["DAY83_PYTHON_PORT"]
TOKEN = os.environ["AGENT_INTERNAL_TOKEN"]
REDIS_PORT = int(os.environ["REDIS_PORT"])
REDIS_PASSWORD = os.environ["REDIS_PASSWORD"]
PG_PORT = int(os.environ["POSTGRES_PORT"])
APP_PASSWORD = os.environ["AGENT_APP_PASSWORD"]
DB = "day83_auth_shadow"
TA = "11111111-1111-4111-8111-111111111111"
UA = "33333333-3333-4333-8333-333333333331"
RESULTS: list[dict[str, object]] = []


def http(method: str, url: str, body: object | None = None, headers: dict[str, str] | None = None) -> tuple[int, object]:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method=method)
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    if body is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        status = exc.code
    except urllib.error.URLError:
        return 0, None
    if not raw:
        return status, None
    try:
        return status, json.loads(raw.decode())
    except json.JSONDecodeError:
        return status, None


def psql(sql: str) -> str:
    completed = subprocess.run(
        ["docker", "exec", "enterprise-agent-day83-auth-shadow", "psql", "-U", "day83_admin", "-d", DB, "-tA", "-c", sql],
        capture_output=True, text=True, check=True,
    )
    return completed.stdout.strip()


def status_of(request_id: str) -> str:
    return psql(f"select coalesce(status,'absent') from auth.authorization_request where request_id = '{request_id}'") or "absent"


def redis_call(*args: str) -> object:
    if args[0].upper() in {"FLUSHDB", "FLUSHALL"} or REDIS_PORT == 6379:
        raise RuntimeError("refusing redis operation")
    def read_value(sock: socket.socket, pending: bytearray) -> object:
        while not pending:
            chunk = sock.recv(4096)
            if not chunk:
                raise RuntimeError("redis closed")
            pending.extend(chunk)
        prefix = chr(pending.pop(0))
        def line() -> str:
            while b"\r\n" not in pending:
                pending.extend(sock.recv(4096))
            text, _, rest = pending.partition(b"\r\n")
            pending[:] = rest
            return text.decode()
        if prefix == "+":
            return line()
        if prefix == "-":
            raise RuntimeError(line())
        if prefix == ":":
            return int(line())
        if prefix == "$":
            size = int(line())
            if size < 0:
                return None
            while len(pending) < size + 2:
                pending.extend(sock.recv(4096))
            value = bytes(pending[:size])
            del pending[: size + 2]
            return value.decode()
        if prefix == "*":
            return [read_value(sock, pending) for _ in range(int(line()))]
        raise RuntimeError("bad redis reply")
    parts = []
    def pack(items: tuple[str, ...]) -> bytes:
        out = [f"*{len(items)}\r\n".encode()]
        for item in items:
            raw = item.encode()
            out.append(f"${len(raw)}\r\n".encode() + raw + b"\r\n")
        return b"".join(out)
    with socket.create_connection(("127.0.0.1", REDIS_PORT), 5) as sock:
        sock.sendall(pack(("AUTH", REDIS_PASSWORD)))
        if read_value(sock, bytearray()) != "OK":
            raise RuntimeError("redis auth failed")
        sock.sendall(pack(args))
        return read_value(sock, bytearray())


def issuer(request_id: str) -> tuple[str, str, str]:
    raw = redis_call("GET", f"memory-grant-secret:v1:{request_id}")
    if not isinstance(raw, str):
        raise RuntimeError("issuer record missing")
    kind, grant_id, proof, digest = raw.split("|", 3)
    if kind != "v1":
        raise RuntimeError("issuer record malformed")
    return grant_id, proof, digest


def login() -> str:
    status, payload = http("POST", f"http://127.0.0.1:{JAVA}/api/auth/login", {
        "tenantCode": "day83a", "username": "ada", "password": "day83-password",
    })
    if status != 200 or not isinstance(payload, dict):
        raise RuntimeError(f"login {status}")
    return str(payload["data"]["token"])


def create(token: str, request_id: str, content: str) -> int:
    status, _payload = http(
        "POST", f"http://127.0.0.1:{JAVA}/api/v1/agent/memories",
        {"scope": "user", "memoryType": "preference", "content": content},
        {"Authorization": f"Bearer {token}", "X-Request-ID": request_id},
    )
    return status


def plant(request_id: str, material: tuple[str, str, str], expires_ms: int) -> str:
    grant_id, _proof, digest = material
    raw = secrets.token_urlsafe(32)
    body = f"v2|{TA}|{UA}|memory_create_user|user|false|false|-|0|{expires_ms}|{request_id}|{grant_id}|{digest}"
    redis_call("SET", "memory-ticket:v2:" + hashlib.sha256(raw.encode()).hexdigest(), body, "EX", "180")
    return raw


def redeem(ticket: str) -> int:
    status, _payload = http(
        "GET", f"http://127.0.0.1:{JAVA}/internal/v1/memory/tickets/redeem",
        headers={"X-Agent-Token": TOKEN, "X-Memory-Ticket": ticket},
    )
    return status


def main() -> int:
    if int(os.environ["POSTGRES_PORT"]) == 5432 or os.environ.get("POSTGRES_DB") != DB:
        raise RuntimeError("not the day83 shadow")
    token = login()
    issued_http = create(token, "day83-rest-issued", "left issued")
    material = issuer("day83-rest-issued")
    connection = psycopg.connect(host="127.0.0.1", port=PG_PORT, dbname=DB, user="agent_app", password=APP_PASSWORD, autocommit=False)
    try:
        connection.execute("select auth.consume_grant(%s, %s)", (material[0], "b" * 43))
        connection.commit()
        wrong = "committed"
    except psycopg.Error as exc:
        connection.rollback()
        wrong = exc.sqlstate
    finally:
        connection.close()
    RESULTS.append({"id": "K-wrong-proof", "passed": issued_http >= 500 and wrong == "28000" and status_of("day83-rest-issued") == "issued",
                    "detail": {"http": issued_http, "sqlstate": wrong}, "grant": status_of("day83-rest-issued"),
                    "transport": "real-http-issue-then-direct-consume", "stores": "real-postgresql+real-redis", "processes": "java-process-python-down"})
    expired = redeem(plant("day83-rest-issued", material, 1))
    RESULTS.append({"id": "L-expired-ticket", "passed": expired == 401 and status_of("day83-rest-issued") == "issued",
                    "detail": {"http": expired}, "grant": status_of("day83-rest-issued"),
                    "transport": "real-http", "stores": "real-redis+real-postgresql", "processes": "java-process"})
    ticket = plant("day83-rest-issued", material, int(time.time() * 1000) + 60_000)
    winners: list[int] = []
    def once() -> None:
        winners.append(redeem(ticket))
    threads = [threading.Thread(target=once) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    RESULTS.append({"id": "Q-concurrent-redeem", "passed": sorted(winners) == [200, 401] and status_of("day83-rest-issued") == "issued",
                    "detail": {"redeem": sorted(winners)}, "grant": status_of("day83-rest-issued"),
                    "transport": "real-http", "stores": "real-redis+real-postgresql", "processes": "java-process"})
    again = redeem(ticket)
    RESULTS.append({"id": "I-ticket-replay", "passed": again == 401 and 200 in winners and status_of("day83-rest-issued") == "issued",
                    "detail": {"repeat": again, "first": sorted(winners)}, "grant": status_of("day83-rest-issued"),
                    "transport": "real-http", "stores": "real-redis", "processes": "java-process"})
    closed = FailClosedConnection.connect(host="127.0.0.1", port=PG_PORT, dbname=DB, user="agent_app", password=APP_PASSWORD, autocommit=False, row_factory=tuple_row)
    sqlstate = None
    followed = None
    try:
        closed.execute("select set_config('app.tenant_id', %s, true)", (TA,))
        try:
            with closed.transaction():
                closed.execute("select auth.consume_grant(%s, %s)", (material[0], "c" * 43))
        except psycopg.Error as exc:
            sqlstate = exc.sqlstate
        try:
            closed.execute("select current_setting('app.tenant_id', true)")
            followed = "continued"
        except AuthorizationTransactionFailed:
            followed = "AuthorizationTransactionFailed"
    finally:
        closed.close()
    fresh = psycopg.connect(host="127.0.0.1", port=PG_PORT, dbname=DB, user="agent_app", password=APP_PASSWORD, autocommit=True)
    try:
        fresh_ok = fresh.execute("select 1").fetchone()[0] == 1
    finally:
        fresh.close()
    RESULTS.append({"id": "T-savepoint-fail-closed", "passed": sqlstate == "28000" and followed == "AuthorizationTransactionFailed" and fresh_ok and status_of("day83-rest-issued") == "issued",
                    "detail": {"sqlstate": sqlstate, "follow": followed, "fresh_connection": fresh_ok}, "grant": status_of("day83-rest-issued"),
                    "transport": "direct-function", "stores": "real-postgresql", "processes": "none"})
    recover_http = create(token, "day83-rest-recover", "recover me")
    recover = issuer("day83-rest-recover")
    recover_ticket = plant("day83-rest-recover", recover, int(time.time() * 1000) + 60_000)
    redeemed = redeem(recover_ticket)
    after = status_of("day83-rest-recover")
    child = subprocess.Popen(
        [str(ROOT / "agent-python" / ".venv" / "Scripts" / "python.exe"), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", PYTHON_PORT],
        cwd=ROOT / "agent-python", env=os.environ.copy(),
    )
    ready = False
    for _ in range(60):
        code, _payload = http("GET", f"http://127.0.0.1:{PYTHON_PORT}/api/v1/health")
        if code == 200:
            ready = True
            break
        time.sleep(0.5)
    retry, payload = http(
        "POST", f"http://127.0.0.1:{JAVA}/api/v1/agent/memories",
        {"scope": "user", "memoryType": "preference", "content": "recovered"},
        {"Authorization": f"Bearer {token}", "X-Request-ID": "day83-rest-recover"},
    )
    version = None
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        version = payload["data"].get("version")
    RESULTS.append({"id": "S-getdel-then-recover", "passed": recover_http >= 500 and redeemed == 200 and after == "issued" and ready and retry == 200 and status_of("day83-rest-recover") == "consumed",
                    "detail": {"while_down": recover_http, "redeem": redeemed, "after_getdel": after, "retry": retry, "version": version, "python_ready": ready},
                    "grant": status_of("day83-rest-recover"), "transport": "real-http", "stores": "real-postgresql+real-redis",
                    "processes": "java-process-python-down-then-restarted"})
    # R uses a separate issued grant so it does not consume the recovered one.
    child.terminate()
    time.sleep(1)
    race_http = create(token, "day83-rest-race", "race")
    race = issuer("day83-rest-race")
    outcomes: list[str] = []
    def consume() -> None:
        conn = psycopg.connect(host="127.0.0.1", port=PG_PORT, dbname=DB, user="agent_app", password=APP_PASSWORD, autocommit=False)
        try:
            conn.execute("select auth.consume_grant(%s, %s)", (race[0], race[1]))
            conn.commit()
            outcomes.append("ok")
        except psycopg.Error as exc:
            conn.rollback()
            outcomes.append(exc.sqlstate or "error")
        finally:
            conn.close()
    workers = [threading.Thread(target=consume) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    RESULTS.append({"id": "R-concurrent-consume", "passed": race_http >= 500 and outcomes.count("ok") == 1 and status_of("day83-rest-race") == "consumed",
                    "detail": {"http": race_http, "outcomes": outcomes}, "grant": status_of("day83-rest-race"),
                    "transport": "real-http-issue-then-direct-consume", "stores": "real-postgresql", "processes": "java-process-python-down"})
    child.kill()
    (HERE / "day83_rest_results.json").write_text(json.dumps(RESULTS, indent=2), encoding="utf-8")
    print(json.dumps({"passed": sum(1 for item in RESULTS if item["passed"]), "failed": [item["id"] for item in RESULTS if not item["passed"]], "detail": [item["detail"] for item in RESULTS if not item["passed"]]}))
    return 0 if all(item["passed"] for item in RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
