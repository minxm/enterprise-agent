"""Day85: real Redis GETDEL races, revoked tickets, and a killed Python process.

Uses the day83 shadow containers. Does not delete volumes, flush Redis, or
touch production Postgres or Redis.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psycopg
from psycopg.rows import tuple_row

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
DB = "day83_auth_shadow"
PG_PORT = 55540
REDIS_PORT = 56390
JAVA = 18085
PYTHON = 18095
PROXY = 18096
PG_CONTAINER = "enterprise-agent-day83-auth-shadow"
REDIS_CONTAINER = "enterprise-agent-day83-redis-shadow"
MARKER = HERE / "day85_redeem_marker.txt"
RESULTS: list[dict[str, object]] = []
SEVERE = False


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def record(name: str, passed: bool, detail: object, transport: str) -> None:
    RESULTS.append({"id": name, "passed": bool(passed), "transport": transport, "detail": detail, "at": now()})


def psql(sql: str) -> str:
    completed = subprocess.run(
        ["docker", "exec", PG_CONTAINER, "psql", "-U", "day83_admin", "-d", DB, "-tA", "-v", "ON_ERROR_STOP=1", "-c", sql],
        capture_output=True, text=True, check=True,
    )
    return completed.stdout.strip()


def status_of(request_id: str) -> str:
    safe = request_id.replace("'", "")
    return psql(
        "select coalesce(max(status), 'absent') from auth.authorization_request where request_id = "
        + "'" + safe + "'"
    )


def grant_of(request_id: str) -> str:
    safe = request_id.replace("'", "")
    return psql(
        "select coalesce(max(grant_id::text), '') from auth.authorization_request where request_id = "
        + "'" + safe + "'"
    )


def audits(request_id: str) -> str:
    safe = request_id.replace("'", "")
    return psql("select count(*) from agent.memory_audit where request_id = '" + safe + "'")


def memory_count() -> str:
    return psql("select count(*) from agent.memory_item")


def reset_day85_rows() -> None:
    psql(
        "delete from auth.transaction_context where grant_id in "
        "(select grant_id from auth.authorization_request where request_id like 'day85-%'); "
        "delete from auth.authorization_grant where request_id like 'day85-%'; "
        "delete from auth.authorization_request where request_id like 'day85-%'"
    )


def connect(user: str, password: str, *, autocommit: bool) -> psycopg.Connection:
    if PG_PORT == 5432:
        raise RuntimeError("refusing production postgres")
    return psycopg.connect(
        host="127.0.0.1", port=PG_PORT, dbname=DB, user=user, password=password,
        autocommit=autocommit, connect_timeout=5, row_factory=tuple_row,
    )


def http(method: str, url: str, body: object | None = None, headers: dict[str, str] | None = None, timeout: float = 20) -> tuple[int, object]:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method=method)
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    if body is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        status = exc.code
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
        return 0, None
    if not raw:
        return status, None
    try:
        return status, json.loads(raw.decode())
    except json.JSONDecodeError:
        return status, None


def public_body(payload: object) -> dict[str, object]:
    if not isinstance(payload, dict):
        return {}
    data = payload.get("data")
    view: dict[str, object] = {"message": payload.get("message")}
    if isinstance(data, dict):
        view["grant_id"] = data.get("grantId")
        view["request_id"] = data.get("requestId")
        view["has_proof"] = bool(data.get("callerProof"))
        view["version"] = data.get("version")
        view["id"] = data.get("id")
    return view


def bootstrap_shadow() -> dict[str, str]:
    if PG_PORT == 5432 or REDIS_PORT == 6379:
        raise RuntimeError("refusing production ports")
    import secrets
    passwords = {
        "agent_authorizer": secrets.token_urlsafe(24),
        "agent_app": secrets.token_urlsafe(18),
        "agent_migrator": secrets.token_urlsafe(18),
        "business_app": secrets.token_urlsafe(18),
        "business_migrator": secrets.token_urlsafe(18),
    }
    statements = [f"ALTER ROLE {role} PASSWORD '{password}'" for role, password in passwords.items()]
    completed = subprocess.run(
        ["docker", "exec", PG_CONTAINER, "psql", "-U", "day83_admin", "-d", DB, "-v", "ON_ERROR_STOP=1", "-c", "; ".join(statements)],
        capture_output=True, text=True,
    )
    if completed.returncode != 0:
        raise RuntimeError("shadow role password rotation failed")
    inspected = subprocess.run(["docker", "inspect", REDIS_CONTAINER], capture_output=True, text=True, check=True)
    command = json.loads(inspected.stdout)[0]["Config"]["Cmd"]
    redis_password = ""
    for index, item in enumerate(command):
        if item == "--requirepass" and index + 1 < len(command):
            redis_password = command[index + 1]
    if not redis_password:
        raise RuntimeError("shadow redis password is missing")
    passwords["redis"] = redis_password
    return passwords


def production_snapshot() -> dict[str, object]:
    env: dict[str, str] = {}
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.strip().startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        env[key.strip()] = value.strip().strip('"').strip("'")
    connection = psycopg.connect(
        host=env.get("POSTGRES_HOST", "127.0.0.1"), port=int(env.get("POSTGRES_PORT", "5432")),
        dbname=env["POSTGRES_DB"], user=env["POSTGRES_USER"], password=env["POSTGRES_PASSWORD"],
        autocommit=True, connect_timeout=5,
    )
    if int(connection.info.port) != 5432 or connection.info.dbname != "enterprise":
        connection.close()
        raise RuntimeError("production snapshot is not the enterprise database")
    connection.execute("set default_transaction_read_only = on")
    tables = (
        "agent.memory_item", "agent.memory_audit", "agent.checkpoints", "agent.checkpoint_blobs",
        "agent.checkpoint_writes", "agent.thread_run", "agent.knowledge_document", "agent.knowledge_chunk",
        "agent.schema_migrations", "business.contract", "business.flyway_schema_history",
    )
    counts = {table: connection.execute(f"select count(*) from {table}").fetchone()[0] for table in tables}
    identity = connection.execute("select system_identifier::text from pg_control_system()").fetchone()[0]
    policies = connection.execute(
        "select count(*) from pg_policy p join pg_class c on c.oid=p.polrelid join pg_namespace n on n.oid=c.relnamespace where n.nspname in ('agent','business')"
    ).fetchone()[0]
    auth = connection.execute("select to_regnamespace('auth')").fetchone()[0]
    connection.close()
    return {"system_identifier": identity, "counts": counts, "policy_count": policies, "auth": auth}


class Redis:
    def __init__(self, password: str) -> None:
        self.password = password

    def call(self, *args: str) -> str:
        if REDIS_PORT == 6379:
            raise RuntimeError("refusing production redis")
        completed = subprocess.run(
            ["docker", "exec", "-e", "REDISCLI_AUTH=" + self.password, REDIS_CONTAINER, "redis-cli", *args],
            capture_output=True, text=True, check=True,
        )
        return completed.stdout.strip()

    def exists(self, key: str) -> bool:
        return self.call("EXISTS", key) == "1"

    def ticket_keys(self) -> set[str]:
        text = self.call("--scan", "--pattern", "memory-ticket:v2:*")
        return {line for line in text.splitlines() if line}


def ticket_key(ticket: str) -> str:
    return "memory-ticket:v2:" + hashlib.sha256(ticket.encode()).hexdigest()


def issuer_key(request_id: str) -> str:
    return "memory-grant-secret:v1:" + request_id


def listener_pid(port: int) -> int | None:
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         f"(Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty OwningProcess)"],
        capture_output=True, text=True,
    )
    text = completed.stdout.strip()
    return int(text) if text.isdigit() else None


def unpause(container: str) -> None:
    subprocess.run(["docker", "unpause", container], capture_output=True, text=True)


def pause(container: str) -> None:
    completed = subprocess.run(["docker", "pause", container], capture_output=True, text=True)
    if completed.returncode != 0:
        raise RuntimeError(container + " pause failed")


class Gate:
    def __init__(self) -> None:
        self.cv = threading.Condition()
        self.mode = "forward"
        self.tickets: list[str] = []
        self.released = False

    def hold(self) -> None:
        with self.cv:
            self.mode = "hold"
            self.tickets = []
            self.released = False

    def wait_ticket(self, timeout: float) -> str | None:
        with self.cv:
            if not self.cv.wait_for(lambda: bool(self.tickets), timeout):
                return None
            return self.tickets[-1]

    def release(self) -> None:
        with self.cv:
            self.released = True
            self.mode = "forward"
            self.cv.notify_all()


def serve_proxy(gate: Gate) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            self._handle()

        def do_POST(self) -> None:
            self._handle()

        def do_PUT(self) -> None:
            self._handle()

        def do_DELETE(self) -> None:
            self._handle()

        def _handle(self) -> None:
            try:
                body = self._read_body()
                ticket = self.headers.get("X-Memory-Ticket")
                with gate.cv:
                    holding = gate.mode == "hold" and bool(ticket)
                    if holding:
                        gate.tickets.append(ticket or "")
                        gate.cv.notify_all()
                        gate.cv.wait_for(lambda: gate.released, 25)
                if holding:
                    self._send(503, b"")
                    return
                self._forward(body)
            except (ConnectionError, TimeoutError, OSError):
                return

        def _read_body(self) -> bytes:
            expect = (self.headers.get("Expect") or "").lower()
            if "100-continue" in expect:
                self.wfile.write(b"HTTP/1.1 100 Continue\r\n\r\n")
                self.wfile.flush()
            if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
                chunks: list[bytes] = []
                while True:
                    line = self.rfile.readline()
                    if not line:
                        break
                    size = int(line.split(b";", 1)[0], 16)
                    if size == 0:
                        self.rfile.readline()
                        break
                    chunks.append(self.rfile.read(size))
                    self.rfile.readline()
                return b"".join(chunks)
            length = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(length) if length else b""

        def _send(self, status: int, payload: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Content-Type", "application/json")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(payload)

        def _forward(self, body: bytes) -> None:
            headers = {
                key: value for key, value in self.headers.items()
                if key.lower() not in {"host", "content-length", "expect", "transfer-encoding", "connection"}
            }
            request = urllib.request.Request(
                f"http://127.0.0.1:{PYTHON}{self.path}", data=body if body else None, headers=headers, method=self.command,
            )
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    payload = response.read()
                    status = response.status
            except urllib.error.HTTPError as exc:
                payload = exc.read()
                status = exc.code
            except (urllib.error.URLError, TimeoutError, OSError):
                payload = b""
                status = 502
            self._send(status, payload)

    server = ThreadingHTTPServer(("127.0.0.1", PROXY), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def java_env(shadow: dict[str, str], token: str) -> dict[str, str]:
    env = os.environ.copy()
    env.update({
        "JAVA_HOME": r"D:\Program Files\Java\jdk-25.0.4.1+1",
        "ENTERPRISE_MEMORY_AUTHORIZATION_MODE": "grant",
        "POSTGRES_HOST": "127.0.0.1",
        "POSTGRES_PORT": str(PG_PORT),
        "POSTGRES_DB": DB,
        "BUSINESS_APP_PASSWORD": shadow["business_app"],
        "BUSINESS_MIGRATOR_PASSWORD": shadow["business_migrator"],
        "REDIS_HOST": "127.0.0.1",
        "REDIS_PORT": str(REDIS_PORT),
        "REDIS_PASSWORD": shadow["redis"],
        "JWT_SECRET": "day85-jwt-secret-must-be-at-least-32b",
        "JWT_ISSUER": "enterprise-agent",
        "AGENT_INTERNAL_TOKEN": token,
        "ENTERPRISE_AUTH_DB_URL": f"jdbc:postgresql://127.0.0.1:{PG_PORT}/{DB}",
        "ENTERPRISE_AUTH_DB_USERNAME": "agent_authorizer",
        "ENTERPRISE_AUTH_DB_PASSWORD": shadow["agent_authorizer"],
        "ENTERPRISE_AUTH_DB_SCHEMA": "auth",
        "SERVER_PORT": str(JAVA),
        "AGENT_SERVICE_BASE_URL": f"http://127.0.0.1:{PROXY}",
        "AGENT_SERVICE_READ_TIMEOUT": "30s",
        "LOGGING_FILE_NAME": str(HERE / "day85_java_app.log"),
    })
    env["Path"] = r"D:\Program Files\Java\jdk-25.0.4.1+1\bin;D:\Programs\maven\apache-maven-3.9.11\bin;" + env.get("Path", "")
    return env


def start_java(shadow: dict[str, str], token: str) -> subprocess.Popen[bytes]:
    app_log = HERE / "day85_java_app.log"
    if app_log.exists():
        app_log.unlink()
    log = open(HERE / "day85_java.log", "w", encoding="utf-8")
    return subprocess.Popen(
        [r"D:\Programs\maven\apache-maven-3.9.11\bin\mvn.cmd", "-q", "spring-boot:run", "-Dspring-boot.run.profiles=dev"],
        cwd=ROOT / "backend-java", env=java_env(shadow, token), stdout=log, stderr=subprocess.STDOUT,
    )


def start_python(shadow: dict[str, str], token: str, *, pause_seconds: float) -> subprocess.Popen[bytes]:
    if MARKER.exists():
        MARKER.unlink()
    log = open(HERE / "day85_python.log", "a", encoding="utf-8")
    env = os.environ.copy()
    env.update({
        "APP_ENV": "dev", "ENTERPRISE_INFRA_ENABLED": "true", "MEMORY_AUTHORIZATION_MODE": "grant",
        "JAVA_BASE_URL": f"http://127.0.0.1:{JAVA}", "POSTGRES_HOST": "127.0.0.1", "POSTGRES_PORT": str(PG_PORT),
        "POSTGRES_DB": DB, "AGENT_APP_USER": "agent_app", "AGENT_APP_PASSWORD": shadow["agent_app"],
        "AGENT_MIGRATOR_USER": "agent_migrator", "AGENT_MIGRATOR_PASSWORD": shadow["agent_migrator"],
        "REDIS_HOST": "127.0.0.1", "REDIS_PORT": str(REDIS_PORT), "REDIS_PASSWORD": shadow["redis"],
        "AGENT_INTERNAL_TOKEN": token,
    })
    if pause_seconds > 0:
        env["MEMORY_PAUSE_AFTER_REDEEM_SECONDS"] = str(pause_seconds)
        env["MEMORY_REDEEM_MARKER"] = str(MARKER)
    else:
        env.pop("MEMORY_PAUSE_AFTER_REDEEM_SECONDS", None)
        env.pop("MEMORY_REDEEM_MARKER", None)
    return subprocess.Popen(
        [str(ROOT / "agent-python" / ".venv" / "Scripts" / "python.exe"), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(PYTHON)],
        cwd=ROOT / "agent-python", env=env, stdout=log, stderr=subprocess.STDOUT,
    )


def stop(process: subprocess.Popen[bytes] | None) -> None:
    if process is None or process.poll() is not None:
        return
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True)


def wait_ready(java: subprocess.Popen[bytes], python: subprocess.Popen[bytes]) -> bool:
    java_up = False
    python_up = False
    for _ in range(180):
        if java.poll() is not None:
            break
        java_text = (HERE / "day85_java_app.log").read_text(encoding="utf-8", errors="replace") if (HERE / "day85_java_app.log").exists() else ""
        python_text = (HERE / "day85_python.log").read_text(encoding="utf-8", errors="replace") if (HERE / "day85_python.log").exists() else ""
        if "memory authorization mode=grant" in java_text and http("GET", f"http://127.0.0.1:{JAVA}/api/auth/login")[0] in {200, 401, 403, 404, 405}:
            java_up = True
        if "memory authorization mode=grant" in python_text and http("GET", f"http://127.0.0.1:{PYTHON}/api/v1/health")[0] == 200:
            python_up = True
        if java_up and python_up:
            return True
        time.sleep(1)
    return False


def login() -> str:
    status, payload = http("POST", f"http://127.0.0.1:{JAVA}/api/auth/login",
                           {"tenantCode": "day83a", "username": "ada", "password": "day83-password"})
    if status != 200 or not isinstance(payload, dict):
        raise RuntimeError("login failed")
    return str(payload["data"]["token"])


def api(token: str, request_id: str, content: str, timeout: float = 35) -> tuple[int, object]:
    return http(
        "POST", f"http://127.0.0.1:{JAVA}/api/v1/agent/memories",
        {"scope": "user", "memoryType": "preference", "content": content},
        {"Authorization": "Bearer " + token, "X-Request-ID": request_id},
        timeout=timeout,
    )


def python_write(internal: str, ticket: str, content: str) -> tuple[int, object]:
    return http(
        "POST", f"http://127.0.0.1:{PYTHON}/internal/v1/memories",
        {"scope": "user", "memory_type": "preference", "content": content},
        {"X-Agent-Token": internal, "X-Memory-Ticket": ticket},
        timeout=20,
    )


def redeem(internal: str, ticket: str) -> tuple[int, object]:
    return http(
        "GET", f"http://127.0.0.1:{JAVA}/internal/v1/memory/tickets/redeem",
        headers={"X-Agent-Token": internal, "X-Memory-Ticket": ticket, "Accept": "application/json"},
        timeout=10,
    )


def revoke(authorizer_password: str, grant_id: str) -> bool:
    connection = connect("agent_authorizer", authorizer_password, autocommit=True)
    try:
        row = connection.execute("select auth.revoke_unconsumed_grant(%s)", (grant_id,)).fetchone()
        return bool(row and row[0])
    finally:
        connection.close()


def capture(gate: Gate, token: str, request_id: str, content: str) -> tuple[str | None, tuple[int, object]]:
    gate.hold()
    box: dict[str, tuple[int, object]] = {}

    def call() -> None:
        box["result"] = api(token, request_id, content)

    worker = threading.Thread(target=call)
    worker.start()
    ticket = gate.wait_ticket(20)
    return ticket, (box.get("result") or (0, None))


def finish_capture(gate: Gate, worker_started: bool = True) -> None:
    gate.release()
    time.sleep(0.2)


def run_control(token: str) -> None:
    before = audits("day85-control")
    status, payload = api(token, "day85-control", "day85 control")
    view = public_body(payload)
    record(
        "revoke-before-write-succeeds",
        status == 200 and status_of("day85-control") == "consumed" and audits("day85-control") == str(int(before) + 1),
        {"http": status, "grant": status_of("day85-control"), "version": view.get("version"), "audits": audits("day85-control")},
        "real-http",
    )


def run_concurrent_redeem(gate: Gate, token: str, internal: str, redis: Redis) -> None:
    request_id = "day85-getdel"
    before_audits = audits(request_id)
    ticket, _pending = capture(gate, token, request_id, "day85 getdel")
    try:
        if ticket is None:
            record("redis-getdel-concurrency", False, {"error": "ticket-not-captured"}, "real-http")
            return
        key = ticket_key(ticket)
        issuer = issuer_key(request_id)
        present = redis.exists(key)
        issued = status_of(request_id) == "issued"
        barrier = threading.Barrier(8)
        responses: list[tuple[int, object]] = []
        lock = threading.Lock()

        def once() -> None:
            barrier.wait(5)
            result = redeem(internal, ticket)
            with lock:
                responses.append(result)

        threads = [threading.Thread(target=once) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(15)
        winners = []
        public = []
        for status, payload in responses:
            view = public_body(payload)
            proof = ""
            if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
                proof = str(payload["data"].get("callerProof") or "")
            if status == 200 and proof:
                winners.append(hashlib.sha256(proof.encode()).hexdigest())
            public.append({"http": status, "has_proof": bool(proof), "grant_id": view.get("grant_id")})
        record(
            "redis-getdel-concurrency",
            present and issued and len(responses) == 8 and len(winners) == 1 and len(set(winners)) == 1
            and sum(1 for item in public if item["http"] == 200) == 1
            and all(item["http"] == 401 for item in public if item["http"] != 200)
            and not redis.exists(key) and redis.exists(issuer)
            and status_of(request_id) == "issued" and audits(request_id) == before_audits,
            {
                "responses": public,
                "winner_count": len(winners),
                "ticket_existed_before": present,
                "ticket_exists_after": redis.exists(key),
                "issuer_exists_after": redis.exists(issuer),
                "grant": status_of(request_id),
                "audits": audits(request_id),
            },
            "real-http-redis",
        )
    finally:
        finish_capture(gate)


def run_revoke_redeem(gate: Gate, token: str, internal: str, redis: Redis, authorizer_password: str) -> None:
    request_id = "day85-revoke-redeem"
    before = memory_count()
    ticket, _pending = capture(gate, token, request_id, "day85 revoke redeem")
    try:
        if ticket is None:
            record("revoked-ticket-redeem", False, {"error": "ticket-not-captured"}, "real-http")
            return
        grant_id = grant_of(request_id)
        revoked = revoke(authorizer_password, grant_id)
        first_status, first_payload = redeem(internal, ticket)
        second_status, _second = redeem(internal, ticket)
        record(
            "revoked-ticket-redeem",
            revoked and status_of(request_id) == "revoked" and first_status == 200 and public_body(first_payload).get("has_proof") is True
            and second_status == 401 and not redis.exists(ticket_key(ticket)) and memory_count() == before,
            {
                "redeem_http": first_status,
                "replay_http": second_status,
                "grant": status_of(request_id),
                "memory_unchanged": memory_count() == before,
                "ticket_exists_after": redis.exists(ticket_key(ticket)),
            },
            "real-http",
        )
    finally:
        finish_capture(gate)
    retry_status, retry_payload = api(token, request_id, "day85 revoke redeem again")
    record(
        "revoked-request-stays-revoked",
        retry_status == 403 and status_of(request_id) == "revoked" and memory_count() == before,
        {"http": retry_status, "message": public_body(retry_payload).get("message"), "grant": status_of(request_id)},
        "real-http",
    )


def run_revoke_write(gate: Gate, token: str, internal: str, redis: Redis, authorizer_password: str) -> None:
    global SEVERE
    request_id = "day85-revoke-write"
    before = memory_count()
    before_audits = audits(request_id)
    ticket, _pending = capture(gate, token, request_id, "day85 revoke write")
    try:
        if ticket is None:
            record("revoked-ticket-cannot-write", False, {"error": "ticket-not-captured"}, "real-http")
            return
        key = ticket_key(ticket)
        existed = redis.exists(key)
        revoked = revoke(authorizer_password, grant_of(request_id))
        status, payload = python_write(internal, ticket, "day85 revoked write")
        replay, _replay_body = python_write(internal, ticket, "day85 revoked replay")
        wrote = memory_count() != before or audits(request_id) != before_audits
        if wrote:
            SEVERE = True
        record(
            "revoked-ticket-cannot-write",
            existed and revoked and status != 200 and replay == 401 and not redis.exists(key)
            and status_of(request_id) == "revoked" and not wrote,
            {
                "ticket_existed": existed,
                "python_http": status,
                "message": public_body(payload).get("message"),
                "replay_http": replay,
                "ticket_exists_after": redis.exists(key),
                "grant": status_of(request_id),
                "memory_unchanged": not wrote,
                "severe": wrote,
            },
            "real-http",
        )
    finally:
        finish_capture(gate)


def run_terminated(gate: Gate, token: str, internal: str, redis: Redis) -> None:
    global SEVERE
    request_id = "day85-terminated"
    before = memory_count()
    ticket, _pending = capture(gate, token, request_id, "day85 terminated")
    try:
        if ticket is None:
            record("terminated-ticket-cannot-write", False, {"error": "ticket-not-captured"}, "real-http")
            return
        psql("update auth.authorization_request set created_at = clock_timestamp() - interval '15 minutes' where request_id = 'day85-terminated'")
        status, payload = api(token, request_id, "day85 terminated retry")
        write_status, _body = python_write(internal, ticket, "day85 terminated write")
        replay, _replay = python_write(internal, ticket, "day85 terminated replay")
        wrote = memory_count() != before
        if wrote:
            SEVERE = True
        record(
            "terminated-ticket-cannot-write",
            status == 403 and status_of(request_id) == "terminated" and write_status != 200 and replay == 401
            and not wrote and not redis.exists(ticket_key(ticket)),
            {
                "reissue_http": status,
                "message": public_body(payload).get("message"),
                "python_http": write_status,
                "replay_http": replay,
                "grant": status_of(request_id),
                "memory_unchanged": not wrote,
                "ticket_exists_after": redis.exists(ticket_key(ticket)),
            },
            "real-http-and-db-clock",
        )
    finally:
        finish_capture(gate)


def run_window(gate: Gate, token: str, python_box: dict[str, subprocess.Popen[bytes]], shadow: dict[str, str], internal: str) -> None:
    request_id = "day85-window"
    stop(python_box.get("process"))
    python_box["process"] = start_python(shadow, internal, pause_seconds=8)
    if not wait_python():
        record("retry-window-cap", False, {"error": "python-restart"}, "real-process")
        return
    before = audits(request_id)
    ticket, _pending = capture(gate, token, request_id, "day85 window")
    try:
        if ticket is None:
            record("retry-window-cap", False, {"error": "ticket-not-captured"}, "real-http")
            return
        psql(
            "update auth.authorization_request set created_at = clock_timestamp() - interval '14 minutes 50 seconds' "
            "where request_id = 'day85-window'; "
            "update auth.authorization_grant set expires_at = clock_timestamp() - interval '1 second' "
            "where request_id = 'day85-window'"
        )
        gate.release()
        box: dict[str, tuple[int, object]] = {}

        def call() -> None:
            box["result"] = api(token, request_id, "day85 window retry", timeout=30)

        worker = threading.Thread(target=call)
        worker.start()
        seen = ""
        deadline = time.time() + 15
        while time.time() < deadline and not MARKER.exists():
            time.sleep(0.05)
        if MARKER.exists():
            seen = psql(
                "select r.status, coalesce(g.expires_at::text, ''), "
                "coalesce((g.expires_at <= r.created_at + interval '15 minutes')::text, ''), "
                "coalesce((g.expires_at > clock_timestamp())::text, '') "
                "from auth.authorization_request r "
                "left join auth.authorization_grant g on g.request_id = r.request_id "
                "where r.request_id = 'day85-window'"
            )
        worker.join(30)
        status, payload = box.get("result", (0, None))
        parts = seen.split("|")
        capped = len(parts) >= 4 and parts[-2] == "true" and parts[-1] == "true"
        record(
            "retry-window-cap",
            status == 200 and status_of(request_id) == "consumed" and audits(request_id) == str(int(before) + 1) and capped,
            {"http": status, "version": public_body(payload).get("version"), "observed": seen, "grant": status_of(request_id)},
            "real-http-and-db-clock",
        )
    finally:
        gate.release()


def wait_python() -> bool:
    for _ in range(40):
        if http("GET", f"http://127.0.0.1:{PYTHON}/api/v1/health")[0] == 200:
            return True
        time.sleep(0.5)
    return False


def run_crash(python_box: dict[str, subprocess.Popen[bytes]], shadow: dict[str, str], internal: str, token: str, redis: Redis) -> None:
    request_id = "day85-crash"
    stop(python_box.get("process"))
    if MARKER.exists():
        MARKER.unlink()
    process = start_python(shadow, internal, pause_seconds=12)
    python_box["process"] = process
    if not wait_python():
        record("process-crash-recovery", False, {"error": "python-restart"}, "real-process")
        return
    python_pid = listener_pid(PYTHON) or process.pid
    before = memory_count()
    before_audits = audits(request_id)
    baseline = redis.ticket_keys()
    box: dict[str, tuple[int, object]] = {}

    def call() -> None:
        box["result"] = api(token, request_id, "day85 crash", timeout=25)

    worker = threading.Thread(target=call)
    worker.start()
    seen_at = ""
    gone_at = ""
    deadline = time.time() + 20
    while time.time() < deadline and not MARKER.exists():
        new_keys = redis.ticket_keys() - baseline
        if new_keys and not seen_at:
            seen_at = now()
        if seen_at and not (redis.ticket_keys() - baseline):
            gone_at = now()
        time.sleep(0.05)
    marker_at = MARKER.read_text(encoding="utf-8").strip() if MARKER.exists() else ""
    grant_during = status_of(request_id)
    issuer_during = redis.exists(issuer_key(request_id))
    ticket_during = bool(redis.ticket_keys() - baseline)
    kill_at = now()
    stop(process)
    worker.join(10)
    failed_status, _failed_payload = box.get("result", (0, None))
    grant_after_kill = status_of(request_id)
    memory_after_kill = memory_count()
    replacement = start_python(shadow, internal, pause_seconds=0)
    python_box["process"] = replacement
    restarted = wait_python()
    replacement_pid = listener_pid(PYTHON) or replacement.pid
    recovery_status, recovery_payload = api(token, request_id, "day85 crash recovered") if restarted else (0, None)
    replay_status, _replay_payload = api(token, request_id, "day85 crash replay") if recovery_status == 200 else (0, None)
    record(
        "process-crash-recovery",
        bool(marker_at) and grant_during == "issued" and issuer_during and not ticket_during
        and grant_after_kill == "issued" and memory_after_kill == before
        and restarted and recovery_status == 200 and status_of(request_id) == "consumed"
        and audits(request_id) == str(int(before_audits) + 1)
        and replay_status == 409 and audits(request_id) == str(int(before_audits) + 1)
        and public_body(recovery_payload).get("version") == 1,
        {
            "python_pid": python_pid,
            "maven_pid": process.pid,
            "ticket_seen_at": seen_at,
            "ticket_gone_at": gone_at,
            "getdel_marker_at": marker_at,
            "killed_at": kill_at,
            "grant_at_getdel": grant_during,
            "issuer_at_getdel": issuer_during,
            "ticket_still_present_at_getdel": ticket_during,
            "grant_after_kill": grant_after_kill,
            "memory_after_kill": memory_after_kill,
            "first_http": failed_status,
            "restarted_python_pid": replacement_pid,
            "recovery_http": recovery_status,
            "recovery_version": public_body(recovery_payload).get("version"),
            "replay_http": replay_status,
            "audits": audits(request_id),
            "grant_after_recovery": status_of(request_id),
        },
        "real-process-http",
    )


def run_two_tickets(python_box: dict[str, subprocess.Popen[bytes]], shadow: dict[str, str], internal: str, token: str) -> None:
    request_id = "day85-two-tickets"
    stop(python_box.get("process"))
    if MARKER.exists():
        MARKER.unlink()
    process = start_python(shadow, internal, pause_seconds=8)
    python_box["process"] = process
    if not wait_python():
        record("two-tickets-one-grant", False, {"error": "python-restart"}, "real-process")
        return
    before = audits(request_id)
    first: dict[str, tuple[int, object]] = {}
    second: dict[str, tuple[int, object]] = {}

    def call(box: dict[str, tuple[int, object]], content: str) -> None:
        box["result"] = api(token, request_id, content, timeout=30)

    first_thread = threading.Thread(target=call, args=(first, "day85 two first"))
    first_thread.start()
    deadline = time.time() + 12
    while time.time() < deadline and not MARKER.exists():
        time.sleep(0.05)
    second_thread = threading.Thread(target=call, args=(second, "day85 two second"))
    second_thread.start()
    first_thread.join(30)
    second_thread.join(30)
    statuses = [first.get("result", (0, None))[0], second.get("result", (0, None))[0]]
    record(
        "two-tickets-one-grant",
        statuses.count(200) == 1 and status_of(request_id) == "consumed" and audits(request_id) == str(int(before) + 1),
        {"http": statuses, "grant": status_of(request_id), "audits": audits(request_id)},
        "real-http",
    )
    replay, _payload = api(token, request_id, "day85 two replay")
    record(
        "consumed-retry-does-not-rewrite",
        replay == 409 and audits(request_id) == str(int(before) + 1) and status_of(request_id) == "consumed",
        {"http": replay, "audits": audits(request_id)},
        "real-http",
    )


def run_redis_outage(python_box: dict[str, subprocess.Popen[bytes]], shadow: dict[str, str], internal: str, token: str, gate: Gate) -> None:
    request_id = "day85-redis-outage"
    stop(python_box.get("process"))
    process = start_python(shadow, internal, pause_seconds=0)
    python_box["process"] = process
    if not wait_python():
        record("redis-outage-retry", False, {"error": "python-restart"}, "real-process")
        return
    before = audits(request_id)
    ticket, _pending = capture(gate, token, request_id, "day85 redis outage")
    try:
        if ticket is None:
            record("redis-outage-retry", False, {"error": "ticket-not-captured"}, "real-http")
            return
    finally:
        finish_capture(gate)
    time.sleep(0.5)
    if status_of(request_id) != "issued":
        record("redis-outage-retry", False, {"grant": status_of(request_id)}, "real-http")
        return
    try:
        pause(REDIS_CONTAINER)
        outage_status, outage_payload = api(token, request_id, "day85 redis paused", timeout=12)
        outage_grant = "unknown"
    finally:
        unpause(REDIS_CONTAINER)
    time.sleep(1)
    outage_grant = status_of(request_id)
    recovery_status, recovery_payload = api(token, request_id, "day85 redis recovered")
    replay_status, _replay = api(token, request_id, "day85 redis replay")
    record(
        "redis-outage-retry",
        outage_status == 503 and outage_grant == "issued" and recovery_status == 200
        and status_of(request_id) == "consumed" and audits(request_id) == str(int(before) + 1)
        and replay_status == 409,
        {
            "outage_http": outage_status,
            "outage_message": public_body(outage_payload).get("message"),
            "grant_during_outage": outage_grant,
            "recovery_http": recovery_status,
            "version": public_body(recovery_payload).get("version"),
            "replay_http": replay_status,
            "audits": audits(request_id),
        },
        "real-http-shadow-redis-paused",
    )


def run_postgres_outage(token: str) -> None:
    request_id = "day85-postgres-outage"
    before = audits(request_id)
    box: dict[str, tuple[int, object]] = {}
    worker: threading.Thread | None = None

    def call() -> None:
        box["result"] = api(token, request_id, "day85 postgres outage", timeout=25)

    try:
        pause(PG_CONTAINER)
        worker = threading.Thread(target=call)
        worker.start()
        time.sleep(2)
        during = "paused"
        worker.join(1)
        paused_done = "result" in box
    finally:
        unpause(PG_CONTAINER)
    if worker is not None:
        worker.join(30)
    status, _payload = box.get("result", (0, None))
    time.sleep(0.5)
    after_grant = status_of(request_id)
    if status != 200:
        status, payload = api(token, request_id, "day85 postgres recovered")
    else:
        payload = box["result"][1]
    replay, _replay = api(token, request_id, "day85 postgres replay")
    record(
        "postgres-outage-retry",
        during == "paused" and not paused_done and audits(request_id) == str(int(before) + 1)
        and replay == 409 and status_of(request_id) == "consumed",
        {
            "completed_while_paused": paused_done,
            "first_or_recovery_http": status,
            "grant_after_unpause": after_grant,
            "final_grant": status_of(request_id),
            "replay_http": replay,
            "audits": audits(request_id),
            "version": public_body(payload).get("version"),
        },
        "real-http-shadow-postgres-paused",
    )


def main() -> int:
    if os.environ.get("POSTGRES_PORT") == "5432" or os.environ.get("POSTGRES_DB") == "enterprise":
        raise RuntimeError("day85 runner is not pointed at the day83 shadow")
    unpause(PG_CONTAINER)
    unpause(REDIS_CONTAINER)
    shadow = bootstrap_shadow()
    before = production_snapshot()
    reset_day85_rows()
    internal = __import__("secrets").token_urlsafe(32)
    gate = Gate()
    proxy = serve_proxy(gate)
    java = start_java(shadow, internal)
    python_box: dict[str, subprocess.Popen[bytes]] = {"process": start_python(shadow, internal, pause_seconds=0)}
    redis = Redis(shadow["redis"])
    try:
        ready = wait_ready(java, python_box["process"])
        record(
            "processes-started",
            ready,
            {
                "java_maven_pid": java.pid,
                "java_listen_pid": listener_pid(JAVA),
                "python_pid": python_box["process"].pid,
                "python_listen_pid": listener_pid(PYTHON),
                "proxy_pid": os.getpid(),
            },
            "real-process",
        )
        if not ready:
            raise RuntimeError("processes did not start")
        token = login()
        run_control(token)
        run_concurrent_redeem(gate, token, internal, redis)
        run_revoke_redeem(gate, token, internal, redis, shadow["agent_authorizer"])
        if not SEVERE:
            run_revoke_write(gate, token, internal, redis, shadow["agent_authorizer"])
        if not SEVERE:
            run_terminated(gate, token, internal, redis)
        if not SEVERE:
            run_window(gate, token, python_box, shadow, internal)
        if not SEVERE:
            run_crash(python_box, shadow, internal, token, redis)
        if not SEVERE:
            run_two_tickets(python_box, shadow, internal, token)
        if not SEVERE:
            run_redis_outage(python_box, shadow, internal, token, gate)
        if not SEVERE:
            run_postgres_outage(token)
    except Exception as exc:
        record("runner-error", False, {"error": type(exc).__name__}, "real-process")
    finally:
        gate.release()
        stop(python_box.get("process"))
        stop(java)
        proxy.shutdown()
        unpause(PG_CONTAINER)
        unpause(REDIS_CONTAINER)
    after = production_snapshot()
    report = {
        "shadow_postgres": {"container": PG_CONTAINER, "port": PG_PORT, "database": DB},
        "shadow_redis": {"container": REDIS_CONTAINER, "port": REDIS_PORT},
        "java_port": JAVA,
        "python_port": PYTHON,
        "proxy_port": PROXY,
        "production_before": before,
        "production_after": after,
        "production_unchanged": before == after,
        "severe": SEVERE,
        "results": RESULTS,
    }
    (HERE / "day85_results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps({
        "passed": sum(1 for item in RESULTS if item["passed"]),
        "failed": [item["id"] for item in RESULTS if not item["passed"]],
        "severe": SEVERE,
        "production_unchanged": before == after,
    }, ensure_ascii=False))
    return 0 if before == after and not SEVERE and all(item["passed"] for item in RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
