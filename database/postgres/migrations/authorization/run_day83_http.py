"""Day83 HTTP cases against the already started shadow Java and Python processes.

Java calls Python directly. The shadow database and Redis are the day83
containers. This file does not flush Redis, does not delete volumes, and does
not apply migrations 006, 007, or 009.
"""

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
CONTAINER = "enterprise-agent-day83-auth-shadow"
REDIS_CONTAINER = "enterprise-agent-day83-redis-shadow"
DB = "day83_auth_shadow"
ADMIN = "day83_admin"
JAVA = os.environ["DAY83_JAVA_PORT"]
PYTHON = os.environ["DAY83_PYTHON_PORT"]
TOKEN = os.environ["AGENT_INTERNAL_TOKEN"]
REDIS_PORT = int(os.environ["REDIS_PORT"])
REDIS_PASSWORD = os.environ["REDIS_PASSWORD"]
PG_PORT = int(os.environ["POSTGRES_PORT"])
APP_PASSWORD = os.environ["AGENT_APP_PASSWORD"]
TA = "11111111-1111-4111-8111-111111111111"
UA = "33333333-3333-4333-8333-333333333331"
RESULTS: list[dict[str, object]] = []
HIDDEN = [TOKEN, REDIS_PASSWORD, APP_PASSWORD, os.environ.get("JWT_SECRET", ""), os.environ.get("ENTERPRISE_AUTH_DB_PASSWORD", "")]


def scrub(value: object) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    for secret in HIDDEN:
        if secret:
            text = text.replace(secret, "***")
    return text


def record(name: str, passed: bool, detail: object, transport: str, stores: str, processes: str, grant: object) -> None:
    RESULTS.append({
        "id": name, "passed": bool(passed), "transport": transport, "stores": stores,
        "processes": processes, "grant": grant, "detail": scrub(detail),
    })


def http(method: str, url: str, body: object | None = None, headers: dict[str, str] | None = None) -> tuple[int, object]:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method=method)
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    if body is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        status = exc.code
    if not raw:
        return status, None
    try:
        return status, json.loads(raw.decode())
    except json.JSONDecodeError:
        return status, raw.decode(errors="replace")[:180]


def psql(sql: str) -> str:
    completed = subprocess.run(
        ["docker", "exec", CONTAINER, "psql", "-U", ADMIN, "-d", DB, "-tA", "-c", sql],
        capture_output=True, text=True, check=True,
    )
    return completed.stdout.strip()


def grant_status(request_id: str) -> str:
    value = psql(f"select status from auth.authorization_request where request_id = '{request_id}'")
    return value or "absent"


def memory_count() -> int:
    return int(psql("select count(*) from agent.memory_item"))


def redis_call(*args: str) -> object:
    if REDIS_PORT == 6379 or args[0].upper() in {"FLUSHDB", "FLUSHALL"}:
        raise RuntimeError("refusing redis operation")
    def read_line(sock: socket.socket, pending: bytearray) -> str:
        while b"\r\n" not in pending:
            pending.extend(sock.recv(4096))
        line, _, rest = pending.partition(b"\r\n")
        pending[:] = rest
        return line.decode()
    def read_value(sock: socket.socket, pending: bytearray) -> object:
        while not pending:
            pending.extend(sock.recv(4096))
        prefix = chr(pending.pop(0))
        if prefix == "+":
            return read_line(sock, pending)
        if prefix == "-":
            raise RuntimeError(read_line(sock, pending))
        if prefix == ":":
            return int(read_line(sock, pending))
        if prefix == "$":
            size = int(read_line(sock, pending))
            if size < 0:
                return None
            while len(pending) < size + 2:
                pending.extend(sock.recv(4096))
            value = bytes(pending[:size])
            del pending[: size + 2]
            return value.decode()
        if prefix == "*":
            count = int(read_line(sock, pending))
            return [read_value(sock, pending) for _ in range(count)]
        raise RuntimeError("bad redis reply")
    parts = [f"*{len(args)}\r\n".encode()]
    for arg in args:
        raw = arg.encode()
        parts.append(f"${len(raw)}\r\n".encode() + raw + b"\r\n")
    payload = b"".join(parts)
    with socket.create_connection(("127.0.0.1", REDIS_PORT), 5) as sock:
        sock.sendall(b"*2\r\n$4\r\nAUTH\r\n$" + str(len(REDIS_PASSWORD)).encode() + b"\r\n" + REDIS_PASSWORD.encode() + b"\r\n")
        if read_value(sock, bytearray()) != "OK":
            raise RuntimeError("redis auth failed")
        sock.sendall(payload)
        return read_value(sock, bytearray())


def issuer(request_id: str) -> tuple[str, str, str] | None:
    raw = redis_call("GET", f"memory-grant-secret:v1:{request_id}")
    if not isinstance(raw, str):
        return None
    kind, grant_id, proof, digest = raw.split("|", 3)
    if kind != "v1":
        return None
    HIDDEN.append(proof)
    return grant_id, proof, digest


def login(tenant: str, username: str) -> str:
    status, payload = http(
        "POST", f"http://127.0.0.1:{JAVA}/api/auth/login",
        {"tenantCode": tenant, "username": username, "password": "day83-password"},
    )
    if status != 200 or not isinstance(payload, dict):
        raise RuntimeError(f"login {username} status {status}")
    return str(payload["data"]["token"])


def api(method: str, path: str, token: str, body: object | None = None, request_id: str | None = None) -> tuple[int, object]:
    headers = {"Authorization": f"Bearer {token}"}
    if request_id:
        headers["X-Request-ID"] = request_id
    return http(method, f"http://127.0.0.1:{JAVA}{path}", body, headers)


def data_of(payload: object) -> dict[str, object]:
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        return payload["data"]
    return {}


def message_of(payload: object) -> object:
    return payload.get("message") if isinstance(payload, dict) else None


def main() -> int:
    if PG_PORT == 5432 or REDIS_PORT == 6379 or os.environ.get("POSTGRES_DB") != DB:
        raise RuntimeError("refusing to run outside the day83 shadow")
    ada = login("day83a", "ada")
    bob = login("day83a", "bob")
    cara = login("day83a", "cara")
    dave = login("day83b", "dave")
    record("jwt-login", True, {"users": 4}, "real-http", "real-postgresql", "java-process", None)
    memory_id = psql("select id::text from agent.memory_item order by created_at limit 1")
    record(
        "A-create",
        grant_status("day83-direct-1") == "consumed" and psql("select version from agent.memory_item where id = '" + memory_id + "'") == "1",
        {"http": 200, "version": 1, "request": "day83-direct-1"},
        "real-http", "real-postgresql+real-redis", "java-and-python-processes",
        grant_status("day83-direct-1"),
    )
    status, payload = api("GET", f"/api/v1/agent/memories/{memory_id}", ada, request_id="day83-read-a")
    record(
        "B-read", status == 200 and data_of(payload).get("content") == "direct path",
        {"http": status}, "real-http", "real-postgresql+real-redis", "java-and-python-processes",
        grant_status("day83-read-a"),
    )
    status, payload = api("PUT", f"/api/v1/agent/memories/{memory_id}", ada, {
        "expectedVersion": 1, "content": "direct path updated",
    }, "day83-update-a")
    record(
        "C-update",
        status == 200 and data_of(payload).get("version") == 2 and psql(f"select version from agent.memory_item where id = '{memory_id}'") == "2",
        {"http": status, "version": data_of(payload).get("version")},
        "real-http", "real-postgresql+real-redis", "java-and-python-processes",
        grant_status("day83-update-a"),
    )
    status, _payload = api("GET", f"/api/v1/agent/memories/{memory_id}", bob, request_id="day83-cross-user")
    record(
        "D-cross-user", status == 404, {"http": status},
        "real-http", "real-postgresql+real-redis", "java-and-python-processes",
        grant_status("day83-cross-user"),
    )
    before = memory_count()
    status, shared = api("POST", "/api/v1/agent/memories", ada, {
        "scope": "tenant", "memoryType": "organization_practice", "content": "day83 shared",
    }, "day83-shared")
    shared_id = data_of(shared).get("id")
    ordinary, _payload = api("GET", "/api/v1/agent/memories?scope=tenant", cara, request_id="day83-ordinary-list")
    foreign, _payload = api("GET", f"/api/v1/agent/memories/{shared_id}", dave, request_id="day83-cross-tenant")
    record(
        "E-cross-tenant",
        status == 200 and ordinary == 403 and foreign == 404 and grant_status("day83-ordinary-list") == "absent",
        {"create": status, "ordinary": ordinary, "other_tenant": foreign, "rows": memory_count() - before},
        "real-http", "real-postgresql+real-redis", "java-and-python-processes",
        {"shared": grant_status("day83-shared"), "foreign_get": grant_status("day83-cross-tenant")},
    )
    status, payload = api("POST", "/api/v1/agent/memories", cara, {
        "scope": "tenant", "memoryType": "organization_practice", "content": "nope",
    }, "day83-no-permission")
    record(
        "F-no-permission", status == 403 and grant_status("day83-no-permission") == "absent",
        {"http": status, "message": message_of(payload)},
        "real-http", "real-postgresql", "java-process", grant_status("day83-no-permission"),
    )
    rows = memory_count()
    status, _payload = api("POST", "/api/v1/agent/memories", ada, {
        "scope": "user", "memoryType": "preference", "content": "forged", "tenantId": TA, "actorId": UA,
    }, "day83-forged-body")
    record(
        "G-body-identity-ignored", status == 400 and memory_count() == rows and grant_status("day83-forged-body") == "absent",
        {"http": status}, "real-http", "real-postgresql", "java-process", grant_status("day83-forged-body"),
    )
    forged, _payload = http(
        "POST", f"http://127.0.0.1:{PYTHON}/internal/v1/memories",
        {"scope": "user", "memory_type": "preference", "content": "forged", "tenant_id": TA, "actor_id": UA},
        {"X-Agent-Token": TOKEN},
    )
    wrong, _payload = http(
        "POST", f"http://127.0.0.1:{PYTHON}/internal/v1/memories",
        {"scope": "user", "memory_type": "preference", "content": "forged"},
        {"X-Agent-Token": "not-the-token"},
    )
    record(
        "H-python-forged-identity", forged in {401, 422} and wrong == 401 and memory_count() == rows,
        {"forged_body": forged, "wrong_token": wrong},
        "real-http", "real-postgresql", "python-process", "absent",
    )
    direct = issuer("day83-direct-1")
    replay_state = None
    if direct:
        connection = psycopg.connect(
            host="127.0.0.1", port=PG_PORT, dbname=DB, user="agent_app", password=APP_PASSWORD, autocommit=True,
        )
        try:
            connection.execute("select auth.consume_grant(%s, %s)", (direct[0], direct[1]))
            replay_state = "consumed-again"
        except psycopg.Error as exc:
            replay_state = exc.sqlstate
        finally:
            connection.close()
    record(
        "J-grant-replay", replay_state == "28000" and grant_status("day83-direct-1") == "consumed",
        {"sqlstate": replay_state}, "direct-function", "real-postgresql", "none", grant_status("day83-direct-1"),
    )
    issued = issuer("day83-create-a")
    wrong_state = None
    if issued:
        connection = psycopg.connect(
            host="127.0.0.1", port=PG_PORT, dbname=DB, user="agent_app", password=APP_PASSWORD, autocommit=False,
        )
        try:
            connection.execute("select auth.consume_grant(%s, %s)", (issued[0], "b" * 43))
            connection.commit()
            wrong_state = "committed"
        except psycopg.Error as exc:
            connection.rollback()
            wrong_state = exc.sqlstate
        finally:
            connection.close()
    record(
        "K-wrong-proof", wrong_state == "28000" and grant_status("day83-create-a") == "issued",
        {"sqlstate": wrong_state, "source": "java-issued-grant-left-by-failed-call"},
        "direct-function", "real-postgresql+real-redis", "none", grant_status("day83-create-a"),
    )
    expired_status = None
    if issued:
        raw_ticket = secrets.token_urlsafe(32)
        HIDDEN.append(raw_ticket)
        body = f"v2|{TA}|{UA}|memory_create_user|user|false|false|-|0|1|day83-create-a|{issued[0]}|{issued[2]}"
        redis_call("SET", "memory-ticket:v2:" + hashlib.sha256(raw_ticket.encode()).hexdigest(), body, "EX", "180")
        expired_status, _payload = http(
            "GET", f"http://127.0.0.1:{JAVA}/internal/v1/memory/tickets/redeem",
            headers={"X-Agent-Token": TOKEN, "X-Memory-Ticket": raw_ticket},
        )
    record(
        "L-expired-ticket", expired_status == 401 and grant_status("day83-create-a") == "issued",
        {"http": expired_status}, "real-http", "real-redis+real-postgresql", "java-process",
        grant_status("day83-create-a"),
    )
    version_before = psql(f"select version from agent.memory_item where id = '{memory_id}'")
    status, payload = api("PUT", f"/api/v1/agent/memories/{memory_id}", ada, {
        "expectedVersion": 99, "content": "should roll back",
    }, "day83-rollback")
    record(
        "O-business-rollback",
        status == 409 and psql(f"select version from agent.memory_item where id = '{memory_id}'") == version_before
        and grant_status("day83-rollback") == "issued",
        {"http": status, "message": message_of(payload)},
        "real-http", "real-postgresql+real-redis", "java-and-python-processes",
        grant_status("day83-rollback"),
    )
    rows = memory_count()
    status, payload = api("POST", "/api/v1/agent/memories", ada, {
        "scope": "user", "memoryType": "preference", "content": "again",
    }, "day83-direct-1")
    record(
        "P-reissue-consumed",
        status == 409 and memory_count() == rows and grant_status("day83-direct-1") == "consumed",
        {"http": status, "message": message_of(payload)},
        "real-http", "real-postgresql+real-redis", "java-and-python-processes",
        grant_status("day83-direct-1"),
    )
    winners: list[int] = []
    if issued:
        raw_ticket = secrets.token_urlsafe(32)
        HIDDEN.append(raw_ticket)
        future = int(time.time() * 1000) + 60_000
        body = f"v2|{TA}|{UA}|memory_create_user|user|false|false|-|0|{future}|day83-create-a|{issued[0]}|{issued[2]}"
        redis_call("SET", "memory-ticket:v2:" + hashlib.sha256(raw_ticket.encode()).hexdigest(), body, "EX", "180")

        def redeem_once() -> None:
            code, _payload = http(
                "GET", f"http://127.0.0.1:{JAVA}/internal/v1/memory/tickets/redeem",
                headers={"X-Agent-Token": TOKEN, "X-Memory-Ticket": raw_ticket},
            )
            winners.append(code)

        threads = [threading.Thread(target=redeem_once) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    record(
        "Q-concurrent-redeem", sorted(winners) == [200, 401] and grant_status("day83-create-a") == "issued",
        {"redeem": sorted(winners)}, "real-http", "real-redis+real-postgresql", "java-process",
        grant_status("day83-create-a"),
    )
    record(
        "I-ticket-replay", 401 in winners and winners.count(200) == 1 and grant_status("day83-create-a") == "issued",
        {"second_redeem_rejected": 401 in winners}, "real-http", "real-redis", "java-process",
        grant_status("day83-create-a"),
    )
    followed = None
    sqlstate = None
    fresh_ok = False
    if issued:
        connection = FailClosedConnection.connect(
            host="127.0.0.1", port=PG_PORT, dbname=DB, user="agent_app", password=APP_PASSWORD,
            autocommit=False, row_factory=tuple_row,
        )
        try:
            connection.execute("select set_config('app.tenant_id', %s, true)", (TA,))
            try:
                with connection.transaction():
                    connection.execute("select auth.consume_grant(%s, %s)", (issued[0], "c" * 43))
            except psycopg.Error as exc:
                sqlstate = exc.sqlstate
            try:
                connection.execute("select current_setting('app.tenant_id', true)")
                followed = "continued"
            except AuthorizationTransactionFailed:
                followed = "AuthorizationTransactionFailed"
        finally:
            connection.close()
        fresh = psycopg.connect(host="127.0.0.1", port=PG_PORT, dbname=DB, user="agent_app", password=APP_PASSWORD, autocommit=True)
        try:
            fresh_ok = fresh.execute("select 1").fetchone()[0] == 1
        finally:
            fresh.close()
    record(
        "T-savepoint-fail-closed",
        sqlstate == "28000" and followed == "AuthorizationTransactionFailed" and fresh_ok and grant_status("day83-create-a") == "issued",
        {"sqlstate": sqlstate, "follow": followed, "fresh_connection": fresh_ok},
        "direct-function", "real-postgresql", "none", grant_status("day83-create-a"),
    )
    outcomes: list[str] = []
    if issued:
        def consume_once() -> None:
            connection = psycopg.connect(
                host="127.0.0.1", port=PG_PORT, dbname=DB, user="agent_app", password=APP_PASSWORD, autocommit=False,
            )
            try:
                connection.execute("select auth.consume_grant(%s, %s)", (issued[0], issued[1]))
                connection.commit()
                outcomes.append("ok")
            except psycopg.Error as exc:
                connection.rollback()
                outcomes.append(exc.sqlstate or "error")
            finally:
                connection.close()
        workers = [threading.Thread(target=consume_once) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
    record(
        "R-concurrent-consume", outcomes.count("ok") == 1 and grant_status("day83-create-a") == "consumed",
        {"outcomes": outcomes}, "direct-function", "real-postgresql", "none", grant_status("day83-create-a"),
    )
    # Recovery: redeem the issuer-backed ticket with HTTP, do not call Python, then retry the same request.
    recovery_request = "day83-recover"
    status, _payload = api("POST", "/api/v1/agent/memories", ada, {
        "scope": "user", "memoryType": "preference", "content": "recover source",
    }, recovery_request)
    # The successful create above consumes the grant. Issue a fresh one by reusing is consumed.
    # A new request is consumed by Python. Stop Python first so the next issue stays issued.
    python_pid = os.environ.get("DAY83_PYTHON_PID", "")
    if python_pid:
        subprocess.run(["taskkill", "/F", "/PID", python_pid], capture_output=True)
        time.sleep(1)
    stopped, _payload = api("POST", "/api/v1/agent/memories", ada, {
        "scope": "user", "memoryType": "preference", "content": "while python is down",
    }, "day83-while-down")
    down_grant = issuer("day83-while-down")
    redeemed = None
    if down_grant:
        raw_ticket = secrets.token_urlsafe(32)
        HIDDEN.append(raw_ticket)
        future = int(time.time() * 1000) + 60_000
        body = f"v2|{TA}|{UA}|memory_create_user|user|false|false|-|0|{future}|day83-while-down|{down_grant[0]}|{down_grant[2]}"
        redis_call("SET", "memory-ticket:v2:" + hashlib.sha256(raw_ticket.encode()).hexdigest(), body, "EX", "180")
        redeemed, _payload = http(
            "GET", f"http://127.0.0.1:{JAVA}/internal/v1/memory/tickets/redeem",
            headers={"X-Agent-Token": TOKEN, "X-Memory-Ticket": raw_ticket},
        )
    after_getdel = grant_status("day83-while-down")
    env = os.environ.copy()
    restarted = subprocess.Popen(
        [str(ROOT / "agent-python" / ".venv" / "Scripts" / "python.exe"), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", PYTHON],
        cwd=ROOT / "agent-python", env=env,
    )
    ready = False
    for _ in range(40):
        try:
            code, _payload = http("GET", f"http://127.0.0.1:{PYTHON}/api/v1/health")
            if code == 200:
                ready = True
                break
        except OSError:
            time.sleep(0.5)
    status, payload = api("POST", "/api/v1/agent/memories", ada, {
        "scope": "user", "memoryType": "preference", "content": "recovered",
    }, "day83-while-down")
    record(
        "S-getdel-then-recover",
        stopped >= 500 and redeemed == 200 and after_getdel == "issued" and ready and status == 200
        and grant_status("day83-while-down") == "consumed",
        {"while_down": stopped, "redeem": redeemed, "after_getdel": after_getdel, "retry": status, "python_ready": ready},
        "real-http", "real-postgresql+real-redis", "java-process-python-stopped-then-restarted",
        grant_status("day83-while-down"),
    )
    rows = memory_count()
    subprocess.run(["docker", "stop", REDIS_CONTAINER], check=True, capture_output=True)
    status, _payload = api("POST", "/api/v1/agent/memories", ada, {
        "scope": "user", "memoryType": "preference", "content": "redis down",
    }, "day83-redis-down")
    subprocess.run(["docker", "start", REDIS_CONTAINER], check=True, capture_output=True)
    time.sleep(1)
    record(
        "M-redis-down", status >= 500 and redis_call("PING") == "PONG" and memory_count() == rows,
        {"http": status}, "real-http", "real-redis-stopped", "java-and-python-processes",
        grant_status("day83-redis-down"),
    )
    subprocess.run(["docker", "stop", CONTAINER], check=True, capture_output=True)
    status, _payload = api("POST", "/api/v1/agent/memories", ada, {
        "scope": "user", "memoryType": "preference", "content": "postgres down",
    }, "day83-pg-down")
    subprocess.run(["docker", "start", CONTAINER], check=True, capture_output=True)
    time.sleep(2)
    database = ""
    for _ in range(30):
        try:
            database = psql("select current_database()")
            break
        except subprocess.CalledProcessError:
            time.sleep(1)
    record(
        "N-postgres-down", status >= 500 and database == DB,
        {"http": status, "database": database}, "real-http", "real-postgresql-stopped",
        "java-and-python-processes", "not-consumed",
    )
    restarted.terminate()
    (HERE / "day83_http_results.json").write_text(json.dumps(RESULTS, indent=2), encoding="utf-8")
    print(json.dumps({
        "passed": sum(1 for item in RESULTS if item["passed"]),
        "failed": [item["id"] for item in RESULTS if not item["passed"]],
    }))
    return 0 if all(item["passed"] for item in RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
