"""Day99: v2 ticket GETDEL and the PostgreSQL grant are separate.

Java issues the ticket through KnowledgeQaController in grant mode.
Python redeems it through the real internal endpoint and Redis GETDEL.
A local proxy can drop the redeem response after Java has produced it.
cleanup_expired_grants is rolled back because sixteen older issued grants
are already past the retry window. This runner does not migrate or flush.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from base64 import urlsafe_b64encode
from pathlib import Path
from uuid import uuid4

import psycopg

import shadow_budget
from run_day95_shutdown import (
    CONTAINER,
    DB,
    PORT,
    ROOT,
    assert_shadow,
    counts,
    production_snapshot,
    psql,
    start_uvicorn,
    stop,
)
from run_day98_shutdown import _read_message, _read_raw_response, _status

JAVA_HOME = Path(r"D:\Program Files\Java\jdk-25.0.4.1+1")
MAVEN = Path(r"D:\Programs\maven\apache-maven-3.9.11\bin\mvn.cmd")
JAVA_PORT = 18151
PROXY_PORT = 18152
MODEL_PORT = 18155
PYTHON_PORT = 18156
CAPTURE_PORT = 18157
TOKEN = "day99-internal-token"
TENANT = "22222222-2222-4222-8222-222222222222"
ACTOR = "66666666-6666-4666-8666-666666666661"
LOGS = ROOT / "agent-python" / "tests" / "_day99_logs"


def b64(raw: bytes) -> bytes:
    return urlsafe_b64encode(raw).rstrip(b"=")


def issue_jwt(secret: str) -> str:
    header = b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    now = int(time.time())
    payload = b64(
        json.dumps(
            {"sub": ACTOR, "tenantId": TENANT, "iss": "enterprise-agent", "iat": now, "exp": now + 3600},
            separators=(",", ":"),
        ).encode()
    )
    signature = b64(hmac.new(secret.encode(), header + b"." + payload, hashlib.sha256).digest())
    return (header + b"." + payload + b"." + signature).decode()


def _unchunk(body: bytes) -> bytes:
    index = 0
    out = bytearray()
    while index < len(body):
        end = body.find(b"\r\n", index)
        if end < 0:
            break
        size = int(body[index:end].split(b";", 1)[0].strip() or b"0", 16)
        index = end + 2
        if size == 0:
            break
        out += body[index : index + size]
        index += size + 2
    return bytes(out)


def ticket_key(ticket: str) -> str:
    return "knowledge-qa-ticket:v1:" + hashlib.sha256(ticket.encode()).hexdigest()


def grant_view(request_id: str) -> dict[str, object]:
    row = psql(
        "select r.status, r.grant_id::text, r.action, "
        "extract(epoch from r.created_at)::text, "
        "coalesce((select extract(epoch from g.expires_at)::text from auth.authorization_grant g where g.grant_id = r.grant_id), ''), "
        "coalesce((select count(*) from auth.authorization_grant g where g.grant_id = r.grant_id), 0)::text, "
        "coalesce((select count(*) from auth.transaction_context c where c.grant_id = r.grant_id), 0)::text "
        f"from auth.authorization_request r where r.request_id = '{request_id}'"
    )
    if not row:
        return {"present": False}
    status, grant_id, action, created, expires, grant_rows, contexts = row.split("|")
    return {
        "present": True,
        "status": status,
        "grant_id": grant_id,
        "action": action,
        "created_epoch": float(created),
        "expires_epoch": float(expires) if expires else None,
        "grant_row": int(grant_rows) == 1,
        "transaction_contexts": int(contexts),
    }


def connect(user: str, password: str, autocommit: bool = True) -> psycopg.Connection:
    return psycopg.connect(
        host="127.0.0.1",
        port=PORT,
        dbname=DB,
        user=user,
        password=password,
        connect_timeout=5,
        autocommit=autocommit,
    )


class Capture(threading.Thread):
    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.pending: dict[str, dict[str, object]] = {}
        self.lock = threading.Lock()
        self.socket = socket.socket()
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind(("127.0.0.1", CAPTURE_PORT))
        self.socket.listen(16)
        self.socket.settimeout(0.5)
        self._stop = threading.Event()

    def run(self) -> None:
        while not self._stop.is_set():
            try:
                connection, _address = self.socket.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            threading.Thread(target=self._handle, args=(connection,), daemon=True).start()

    def close(self) -> None:
        self._stop.set()
        self.socket.close()

    def wait_for(self, request_id: str, timeout: float) -> dict[str, object]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self.lock:
                found = self.pending.get(request_id)
            if found is not None:
                return found
            time.sleep(0.05)
        raise TimeoutError(request_id)

    def release(self, request_id: str) -> None:
        found = self.wait_for(request_id, 1)
        found["release"].set()

    def _handle(self, connection: socket.socket) -> None:
        try:
            raw = _read_raw_response(connection)
            head, _, body = raw.partition(b"\r\n\r\n")
            request_id = ""
            for line in head.split(b"\r\n"):
                if line.lower().startswith(b"x-request-id:"):
                    request_id = line.split(b":", 1)[1].strip().decode()
            if b"transfer-encoding:" in head.lower() and b"chunked" in head.lower():
                body = _unchunk(body)
            try:
                payload = json.loads(body or b"{}")
            except json.JSONDecodeError:
                with self.lock:
                    self.pending[request_id or "unparsed"] = {
                        "ticket": None,
                        "fields": ["invalid-json"],
                        "prefix": body[:48].decode("ascii", "replace"),
                        "release": threading.Event(),
                        "arrived": time.time(),
                    }
                connection.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            ticket = payload.get("knowledge_qa_ticket") or payload.get("knowledgeQaTicket")
            release = threading.Event()
            with self.lock:
                self.pending[request_id] = {
                    "ticket": ticket,
                    "fields": sorted(payload),
                    "conversation": payload.get("conversation_id"),
                    "release": release,
                    "arrived": time.time(),
                }
            release.wait(210)
            raw = b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            connection.sendall(raw)
        except OSError:
            return
        finally:
            connection.close()


class Proxy(threading.Thread):
    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.modes: dict[str, str] = {}
        self.events: list[dict[str, object]] = []
        self.lock = threading.Lock()
        self.socket = socket.socket()
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind(("127.0.0.1", PROXY_PORT))
        self.socket.listen(16)
        self.socket.settimeout(0.5)
        self._stop = threading.Event()

    def run(self) -> None:
        while not self._stop.is_set():
            try:
                connection, _address = self.socket.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            threading.Thread(target=self._handle, args=(connection,), daemon=True).start()

    def close(self) -> None:
        self._stop.set()
        self.socket.close()

    def remember(self, ticket: str, mode: str) -> None:
        with self.lock:
            self.modes[hashlib.sha256(ticket.encode()).hexdigest()[:12]] = mode

    def calls(self, ticket: str) -> list[dict[str, object]]:
        label = hashlib.sha256(ticket.encode()).hexdigest()[:12]
        with self.lock:
            return [item for item in self.events if item.get("label") == label and "status" in item]

    def _handle(self, client: socket.socket) -> None:
        label = ""
        mode = "ok"
        try:
            head, body = _read_message(client, 5)
            for line in head.split(b"\r\n"):
                if line.lower().startswith(b"x-knowledge-qa-ticket:"):
                    ticket = line.split(b":", 1)[1].strip().decode()
                    label = hashlib.sha256(ticket.encode()).hexdigest()[:12]
            with self.lock:
                mode = self.modes.get(label, "ok")
            upstream = socket.create_connection(("127.0.0.1", JAVA_PORT), 5)
            try:
                upstream.sendall(head + b"\r\n\r\n" + body)
                raw = _read_raw_response(upstream)
            finally:
                upstream.close()
            response_head, _, response_body = raw.partition(b"\r\n\r\n")
            with self.lock:
                self.events.append(
                    {
                        "label": label,
                        "mode": mode,
                        "status": _status(response_head),
                        "body_bytes": len(response_body),
                        "at": round(time.time(), 3),
                    }
                )
            if mode == "drop":
                client.close()
            else:
                client.sendall(raw)
        except OSError:
            with self.lock:
                self.events.append({"label": label, "mode": mode, "error": "socket"})
        finally:
            try:
                client.close()
            except OSError:
                pass


def ask_java(secret: str, request_id: str, conversation: str, holder: dict[str, object]) -> None:
    body = json.dumps({"conversationId": conversation, "question": "付款由谁审批？"}).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{JAVA_PORT}/api/v1/agent/knowledge-qa/stream",
        data=body,
        headers={
            "Authorization": f"Bearer {issue_jwt(secret)}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "X-Request-ID": request_id,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=220) as response:
            holder["java_status"] = response.status
    except urllib.error.HTTPError as exc:
        holder["java_status"] = exc.code
    except (TimeoutError, OSError) as exc:
        holder["java_status"] = exc.__class__.__name__


def call_python(ticket: str, conversation: str, timeout: float) -> tuple[int, str]:
    body = json.dumps(
        {"conversation_id": conversation, "question": "付款由谁审批？", "knowledge_qa_ticket": ticket}
    ).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{PYTHON_PORT}/internal/v1/knowledge-qa/stream",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "X-Agent-Token": TOKEN,
            "X-Request-ID": conversation[:8],
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            chunks: list[bytes] = []
            while sum(len(chunk) for chunk in chunks) < 8000:
                piece = response.read(800)
                if not piece:
                    break
                chunks.append(piece)
            return response.status, b"".join(chunks)[:400].decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(300).decode("utf-8", "replace")
    except (TimeoutError, OSError) as exc:
        return 0, exc.__class__.__name__


def node_entered(log: Path, conversation: str) -> bool:
    needle = f"requestId={conversation[:8]}"
    if not log.exists():
        return False
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        if needle in line and "knowledge qa node returned" in line:
            return True
    return False


def _stop_listener(port: int) -> None:
    completed = subprocess.run(["netstat", "-ano"], capture_output=True, text=True, errors="replace")
    for line in completed.stdout.splitlines():
        if f":{port} " in line and "LISTENING" in line:
            subprocess.run(["taskkill", "/PID", line.split()[-1], "/T", "/F"], capture_output=True, text=True, errors="replace")
            return


def java_answers() -> bool:
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{JAVA_PORT}/internal/v1/knowledge-qa/tickets/redeem", timeout=2)
    except urllib.error.HTTPError as exc:
        return exc.code in {400, 401}
    except (TimeoutError, OSError, urllib.error.URLError):
        return False
    return True


def start_java(env: dict[str, str], log_path: Path) -> subprocess.Popen[str]:
    log = log_path.open("w", encoding="utf-8")
    return subprocess.Popen(
        [str(MAVEN), "-q", "spring-boot:run", "-Dspring-boot.run.profiles=prod", f"-Dspring-boot.run.arguments=--server.port={JAVA_PORT}"],
        cwd=str(ROOT / "backend-java"),
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
        text=True,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
    )


def wait_java(process: subprocess.Popen[str]) -> bool:
    deadline = time.time() + 180
    while time.time() < deadline:
        if java_answers():
            return True
        if process.poll() is not None and not java_answers():
            time.sleep(1)
            return java_answers()
        time.sleep(1)
    return java_answers()


def redis_client(password: str):
    import redis

    return redis.Redis(host="127.0.0.1", port=56390, password=password, decode_responses=True, socket_timeout=3)


def start_model() -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b""
            model = "Qwen/Qwen2.5-7B-Instruct"
            try:
                found = json.loads(raw).get("model")
                if isinstance(found, str):
                    model = found
            except json.JSONDecodeError:
                pass
            if self.path.endswith("/embeddings"):
                payload = {"model": model, "data": [{"index": 0, "embedding": [0.01] * 1024}]}
            else:
                payload = {"model": model, "choices": [{"message": {"content": "ok"}}]}
            encoded = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = ThreadingHTTPServer(("127.0.0.1", MODEL_PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def issue(secret: str, capture: Capture, conversation: str) -> dict[str, object]:
    request_id = "day99" + secrets.token_hex(8)
    holder: dict[str, object] = {}
    worker = threading.Thread(target=ask_java, args=(secret, request_id, conversation, holder))
    worker.start()
    found = capture.wait_for(request_id, 30)
    if not found.get("ticket"):
        raise RuntimeError(
            "ticket field missing: " + ",".join(found.get("fields") or []) + " prefix=" + str(found.get("prefix", ""))
        )
    found["worker"] = worker
    found["holder"] = holder
    found["request_id"] = request_id
    return found


def finish(capture: Capture, opened: dict[str, object]) -> None:
    capture.release(str(opened["request_id"]))
    opened["worker"].join(30)


def read_v2(client, ticket: str) -> dict[str, str]:
    value = client.get(ticket_key(ticket))
    parts = str(value).split("|")
    if len(parts) != 12 or parts[0] != "v2":
        raise RuntimeError("redis value is not a v2 ticket")
    return {
        "tenant": parts[1],
        "actor": parts[2],
        "conversation": parts[3],
        "action": parts[4],
        "allow": parts[5],
        "grant_id": parts[7],
        "memory_action": parts[8],
        "scope": parts[9],
        "proof": parts[10],
        "request_id": parts[11],
    }


def main() -> None:
    identity = assert_shadow()
    redis_password = identity.pop("redis_password")
    if java_answers():
        raise RuntimeError("java test port is already in use")
    before = counts()
    production_before = production_snapshot()
    auth_before = psql(
        "select (select count(*) from auth.authorization_request), "
        "(select count(*) from auth.authorization_grant), "
        "(select count(*) from auth.authorization_request where status = 'issued'), "
        "(select count(*) from auth.authorization_request where status = 'issued' and created_at + interval '15 minutes' <= clock_timestamp())"
    )
    requests_before, grant_rows_before, issued_before, past_before = [int(item) for item in auth_before.split("|")]
    preserved_id = psql(
        "select grant_id::text from auth.authorization_request where status = 'issued' and created_at + interval '15 minutes' <= clock_timestamp() order by created_at limit 1"
    )
    app_password = secrets.token_hex(18)
    business_password = secrets.token_hex(18)
    authorizer_password = secrets.token_hex(18)
    psql(f"ALTER ROLE agent_app PASSWORD '{app_password}'")
    psql(f"ALTER ROLE business_app PASSWORD '{business_password}'")
    psql(f"ALTER ROLE agent_authorizer PASSWORD '{authorizer_password}'")
    conversations = {
        name: str(uuid4())
        for name in ("a", "b", "c", "d", "e_refresh", "e_race", "e_commit", "e_rollback", "control", "cross")
    }
    for conversation in conversations.values():
        psql(
            "insert into business.agent_conversation (id, tenant_id, owner_user_id) "
            f"values ('{conversation}', '{TENANT}', '{ACTOR}')"
        )
    jwt_secret = secrets.token_hex(32)
    if LOGS.exists():
        for child in LOGS.iterdir():
            child.unlink()
    LOGS.mkdir(exist_ok=True)
    java_env = os.environ.copy()
    java_env.update(
        {
            "POSTGRES_HOST": "127.0.0.1",
            "POSTGRES_PORT": str(PORT),
            "POSTGRES_DB": DB,
            "BUSINESS_APP_PASSWORD": business_password,
            "REDIS_HOST": "127.0.0.1",
            "REDIS_PORT": "56390",
            "REDIS_PASSWORD": redis_password,
            "JWT_SECRET": jwt_secret,
            "JWT_ISSUER": "enterprise-agent",
            "AGENT_INTERNAL_TOKEN": TOKEN,
            "AGENT_SERVICE_BASE_URL": f"http://127.0.0.1:{CAPTURE_PORT}",
            "AGENT_SERVICE_STREAM_READ_TIMEOUT": "210s",
            "ENTERPRISE_MEMORY_AUTHORIZATION_MODE": "grant",
            "ENTERPRISE_AUTHORIZATION_DATASOURCE_URL": f"jdbc:postgresql://127.0.0.1:{PORT}/{DB}",
            "ENTERPRISE_AUTHORIZATION_DATASOURCE_USERNAME": "agent_authorizer",
            "ENTERPRISE_AUTHORIZATION_DATASOURCE_PASSWORD": authorizer_password,
            "ENTERPRISE_AUTHORIZATION_SCHEMA": "auth",
            "MINIO_ENDPOINT": "http://127.0.0.1:9",
            "MINIO_ACCESS_KEY": "day99",
            "MINIO_SECRET_KEY": "day99",
            "SERVER_PORT": str(JAVA_PORT),
            "JAVA_HOME": str(JAVA_HOME),
            "Path": str(JAVA_HOME / "bin") + ";" + str(MAVEN.parent) + ";" + java_env.get("Path", ""),
        }
    )
    if java_env["POSTGRES_PORT"] == "5432" or java_env["POSTGRES_DB"] == "enterprise" or java_env["REDIS_PORT"] == "6379":
        raise RuntimeError("java environment points at production")
    java_log = LOGS / "java.log"
    python_log = LOGS / "python.log"
    java = start_java(java_env, java_log)
    capture = Capture()
    proxy = Proxy()
    capture.start()
    proxy.start()
    start_model()
    client = redis_client(redis_password)
    results: dict[str, object] = {
        "identity": identity,
        "redis_port": 56390,
        "java_port": JAVA_PORT,
        "python_port": PYTHON_PORT,
        "authorization_mode_process": "grant",
        "past_window_before": past_before,
        "issued_before": issued_before,
    }
    python = None
    try:
        results["java_ready"] = wait_java(java)
        java_text = java_log.read_text(encoding="utf-8", errors="replace") if java_log.exists() else ""
        results["java_no_migration"] = "未执行迁移" in java_text
        results["java_grant_mode"] = "memory authorization mode=grant" in java_text
        if not results["java_ready"]:
            raise RuntimeError("java did not become ready")
        python_env = os.environ.copy()
        python_env.update(
            {
                "APP_ENV": "prod",
                "ENTERPRISE_INFRA_ENABLED": "true",
                "POSTGRES_HOST": "127.0.0.1",
                "POSTGRES_PORT": str(PORT),
                "POSTGRES_DB": DB,
                "AGENT_APP_USER": "agent_app",
                "AGENT_APP_PASSWORD": app_password,
                "REDIS_HOST": "127.0.0.1",
                "REDIS_PORT": "56390",
                "REDIS_PASSWORD": redis_password,
                "AGENT_INTERNAL_TOKEN": TOKEN,
                "JAVA_BASE_URL": f"http://127.0.0.1:{PROXY_PORT}",
                "JAVA_TIMEOUT_SECONDS": "5",
                "BUILD_VERSION": "day99",
                "MEMORY_AUTHORIZATION_MODE": "grant",
                "SILICONFLOW_API_KEY": "day99-local-key",
                "SILICONFLOW_BASE_URL": f"http://127.0.0.1:{MODEL_PORT}/v1",
                "EMBEDDING_TIMEOUT_SECONDS": "2",
                "CHAT_TIMEOUT_SECONDS": "2",
                "RERANKER_ENABLED": "false",
                "DAY95_QA_HOLD_SECONDS": "0",
                "DAY94_DRAIN_PROBE": "0",
                "PYTHONUNBUFFERED": "1",
            }
        )
        results["budget"] = shadow_budget.budget_record(shadow_budget.finalize_env(python_env))
        python = start_uvicorn(PYTHON_PORT, python_env, python_log, None)
        deadline = time.time() + 40
        while time.time() < deadline and "Application startup complete" not in python_log.read_text(encoding="utf-8", errors="replace"):
            if python.poll() is not None:
                break
            time.sleep(0.2)
        results["python_started"] = "Application startup complete" in python_log.read_text(encoding="utf-8", errors="replace")
        results["python_grant_mode"] = "memory authorization mode=grant" in python_log.read_text(encoding="utf-8", errors="replace")

        opened_c = issue(jwt_secret, capture, conversations["c"])
        view_c = grant_view(str(opened_c["request_id"]))
        results["c_request_id"] = opened_c["request_id"]
        results["c_issued"] = view_c
        results["c_ticket_ttl"] = client.ttl(ticket_key(str(opened_c["ticket"])))
        results["c_early_terminate"] = int(
            psql(f"select auth.terminate_issued_request('{opened_c['request_id']}', false)")
        )

        opened_control = issue(jwt_secret, capture, conversations["control"])
        control_view = grant_view(str(opened_control["request_id"]))
        cleanup_script = psql(
            "begin;\n"
            "select auth.cleanup_expired_grants();\n"
            f"select status from auth.authorization_request where request_id = '{opened_control['request_id']}';\n"
            f"select status from auth.authorization_request where grant_id = '{preserved_id}';\n"
            "rollback;\n"
            f"select status from auth.authorization_request where grant_id = '{preserved_id}';\n"
            f"select status from auth.authorization_request where request_id = '{opened_control['request_id']}';\n"
            "select count(*) from auth.authorization_request where status = 'issued' "
            "and created_at + interval '15 minutes' <= clock_timestamp();"
        )
        cleanup_lines = [line for line in cleanup_script.splitlines() if line.strip()]
        results["cleanup_rolled_back"] = {
            "lines": cleanup_lines,
            "old_after_rollback": psql(f"select status from auth.authorization_request where grant_id = '{preserved_id}'"),
            "control_after_rollback": grant_view(str(opened_control["request_id"])).get("status"),
        }
        finish(capture, opened_control)
        results["control_revoked"] = psql(f"select auth.revoke_unconsumed_grant('{control_view['grant_id']}')")
        results["control_after_revoke"] = grant_view(str(opened_control["request_id"]))

        opened_a = issue(jwt_secret, capture, conversations["a"])
        proxy.remember(str(opened_a["ticket"]), "ok")
        status_a, _body_a = call_python(str(opened_a["ticket"]), conversations["a"], 20)
        replay_a, _replay_body = call_python(str(opened_a["ticket"]), conversations["a"], 10)
        results["a"] = {
            "status": status_a,
            "graph": node_entered(python_log, conversations["a"]),
            "replay_status": replay_a,
            "replay_graph": node_entered(python_log, conversations["a"]) and replay_a == 200,
            "java_calls": proxy.calls(str(opened_a["ticket"])),
            "redis_gone": client.get(ticket_key(str(opened_a["ticket"]))) is None,
            "grant": grant_view(str(opened_a["request_id"])),
        }
        finish(capture, opened_a)

        opened_b = issue(jwt_secret, capture, conversations["b"])
        counts_before_b = counts()
        proxy.remember(str(opened_b["ticket"]), "drop")
        before_calls = len(proxy.calls(str(opened_b["ticket"])))
        status_b, _body_b = call_python(str(opened_b["ticket"]), conversations["b"], 15)
        wrong = ""
        try:
            with connect( "agent_app", app_password, False) as connection:
                connection.execute(
                    "select auth.consume_grant(%s, %s)",
                    (grant_view(str(opened_b["request_id"]))["grant_id"], "a" * 43),
                )
                connection.commit()
                wrong = "committed"
        except psycopg.Error as exc:
            wrong = exc.sqlstate or exc.__class__.__name__
        replay_b, _replay_b = call_python(str(opened_b["ticket"]), conversations["b"], 10)
        results["b"] = {
            "status": status_b,
            "graph": node_entered(python_log, conversations["b"]),
            "redis_gone": client.get(ticket_key(str(opened_b["ticket"]))) is None,
            "java_calls": proxy.calls(str(opened_b["ticket"])),
            "calls_before": before_calls,
            "replay_status": replay_b,
            "wrong_proof": wrong,
            "grant": grant_view(str(opened_b["request_id"])),
            "counts_before": counts_before_b,
            "counts_after": counts(),
        }
        finish(capture, opened_b)

        opened_cross = issue(jwt_secret, capture, conversations["cross"])
        counts_before_cross = counts()
        other_conversation = str(uuid4())
        proxy.remember(str(opened_cross["ticket"]), "ok")
        status_cross, _body_cross = call_python(str(opened_cross["ticket"]), other_conversation, 20)
        replay_cross, _replay_body = call_python(str(opened_cross["ticket"]), conversations["a"], 10)
        results["cross_tenant"] = {
            "status": status_cross,
            "graph": node_entered(python_log, other_conversation),
            "owner_graph": node_entered(python_log, conversations["cross"]),
            "redis_gone": client.get(ticket_key(str(opened_cross["ticket"]))) is None,
            "replay_status": replay_cross,
            "grant": grant_view(str(opened_cross["request_id"])),
            "counts_before": counts_before_cross,
            "counts_after": counts(),
        }
        finish(capture, opened_cross)

        opened_d = issue(jwt_secret, capture, conversations["d"])
        revoked = psql(f"select auth.revoke_unconsumed_grant('{grant_view(str(opened_d['request_id']))['grant_id']}')")
        proxy.remember(str(opened_d["ticket"]), "ok")
        status_d, body_d = call_python(str(opened_d["ticket"]), conversations["d"], 20)
        results["d"] = {
            "revoked": revoked,
            "status": status_d,
            "body_has_forbidden": "无权" in body_d or "memory_forbidden" in body_d,
            "graph": node_entered(python_log, conversations["d"]),
            "redis_gone": client.get(ticket_key(str(opened_d["ticket"]))) is None,
            "java_calls": proxy.calls(str(opened_d["ticket"])),
            "grant": grant_view(str(opened_d["request_id"])),
        }
        finish(capture, opened_d)

        opened_refresh = issue(jwt_secret, capture, conversations["e_refresh"])
        material = read_v2(client, str(opened_refresh["ticket"]))
        with connect("agent_authorizer", authorizer_password) as connection:
            reused = connection.execute(
                """
                select grant_id::text, outcome
                from auth.issue_memory_grant(
                    %s, %s, %s, %s, %s, 'memory', null, %s, %s, false, null, null, null,
                    clock_timestamp() + interval '60 seconds', %s
                )
                """,
                (
                    str(uuid4()),
                    material["request_id"],
                    material["tenant"],
                    material["actor"],
                    material["memory_action"],
                    None if material["scope"] == "-" else material["scope"],
                    material["allow"] == "true",
                    material["proof"],
                ),
            ).fetchone()
        material["proof"] = ""
        proxy.remember(str(opened_refresh["ticket"]), "ok")
        status_refresh, _body_refresh = call_python(str(opened_refresh["ticket"]), conversations["e_refresh"], 20)
        replay_refresh, _replay_refresh = call_python(str(opened_refresh["ticket"]), conversations["e_refresh"], 10)
        results["e_refresh"] = {
            "outcome": None if reused is None else reused[1],
            "same_grant": None if reused is None else reused[0] == material["grant_id"],
            "status": status_refresh,
            "graph": node_entered(python_log, conversations["e_refresh"]),
            "replay_status": replay_refresh,
            "grant": grant_view(str(opened_refresh["request_id"])),
        }
        finish(capture, opened_refresh)

        opened_race = issue(jwt_secret, capture, conversations["e_race"])
        proxy.remember(str(opened_race["ticket"]), "ok")
        box: dict[str, object] = {}

        def once(name: str) -> None:
            box[name] = call_python(str(opened_race["ticket"]), conversations["e_race"], 20)[0]

        first = threading.Thread(target=once, args=("first",))
        second = threading.Thread(target=once, args=("second",))
        first.start()
        second.start()
        first.join(25)
        second.join(25)
        statuses = sorted(int(box[name]) for name in ("first", "second") if name in box)
        results["e_race"] = {
            "statuses": statuses,
            "java_calls": proxy.calls(str(opened_race["ticket"])),
            "graph": node_entered(python_log, conversations["e_race"]),
            "grant": grant_view(str(opened_race["request_id"])),
        }
        finish(capture, opened_race)

        opened_commit = issue(jwt_secret, capture, conversations["e_commit"])
        commit_material = read_v2(client, str(opened_commit["ticket"]))
        hold = threading.Event()
        state: dict[str, object] = {}

        def consume_and_commit() -> None:
            with connect("agent_app", app_password, False) as connection:
                connection.execute("select auth.consume_grant(%s, %s)", (commit_material["grant_id"], commit_material["proof"]))
                state["locked"] = time.time()
                hold.wait(5)
                connection.commit()
                state["committed"] = time.time()

        consumer = threading.Thread(target=consume_and_commit)
        consumer.start()
        deadline = time.time() + 5
        while time.time() < deadline and "locked" not in state:
            time.sleep(0.05)
        revoke_box: dict[str, object] = {}

        def revoke_commit() -> None:
            revoke_box["started"] = time.time()
            revoke_box["result"] = psql(f"select auth.revoke_unconsumed_grant('{commit_material['grant_id']}')")
            revoke_box["finished"] = time.time()

        revoker = threading.Thread(target=revoke_commit)
        revoker.start()
        time.sleep(0.4)
        revoke_box["blocked"] = revoker.is_alive()
        hold.set()
        consumer.join(10)
        revoker.join(10)
        commit_material["proof"] = ""
        results["e_commit"] = {
            "revoke_blocked": revoke_box.get("blocked"),
            "revoke_result": revoke_box.get("result"),
            "grant": grant_view(str(opened_commit["request_id"])),
        }
        finish(capture, opened_commit)

        opened_rollback = issue(jwt_secret, capture, conversations["e_rollback"])
        rollback_material = read_v2(client, str(opened_rollback["ticket"]))
        hold_rollback = threading.Event()
        rollback_state: dict[str, object] = {}

        def consume_and_rollback() -> None:
            with connect("agent_app", app_password, False) as connection:
                connection.execute(
                    "select auth.consume_grant(%s, %s)",
                    (rollback_material["grant_id"], rollback_material["proof"]),
                )
                rollback_state["locked"] = time.time()
                hold_rollback.wait(5)
                connection.rollback()

        rolling = threading.Thread(target=consume_and_rollback)
        rolling.start()
        deadline = time.time() + 5
        while time.time() < deadline and "locked" not in rollback_state:
            time.sleep(0.05)
        rollback_revoke: dict[str, object] = {}

        def revoke_after_rollback() -> None:
            rollback_revoke["result"] = psql(
                f"select auth.revoke_unconsumed_grant('{rollback_material['grant_id']}')"
            )

        waiter = threading.Thread(target=revoke_after_rollback)
        waiter.start()
        time.sleep(0.4)
        rollback_revoke["blocked"] = waiter.is_alive()
        hold_rollback.set()
        rolling.join(10)
        waiter.join(10)
        rollback_material["proof"] = ""
        results["e_rollback"] = {
            "revoke_blocked": rollback_revoke.get("blocked"),
            "revoke_result": rollback_revoke.get("result"),
            "grant": grant_view(str(opened_rollback["request_id"])),
        }
        finish(capture, opened_rollback)

        deadline = time.time() + 200
        while time.time() < deadline and client.get(ticket_key(str(opened_c["ticket"]))) is not None:
            time.sleep(1)
        results["c_after_ttl"] = {
            "redis_gone": client.get(ticket_key(str(opened_c["ticket"]))) is None,
            "grant": grant_view(str(opened_c["request_id"])),
            "elapsed": round(time.time() - float(view_c["created_epoch"]), 3),
        }
        finish(capture, opened_c)
        results["c_created_epoch"] = view_c.get("created_epoch")
    except Exception as exc:
        results["error"] = exc.__class__.__name__ + ": " + str(exc)[:400]
    finally:
        if python is not None and python.poll() is None:
            stop(python)
            try:
                shadow_budget.await_exit(python, 50, "python")
            except Exception:
                python.kill()
        if java.poll() is None:
            stop(java)
            try:
                shadow_budget.await_exit(java, 20, "java")
            except Exception:
                java.kill()
        capture.close()
        proxy.close()
        client.close()
        _stop_listener(JAVA_PORT)

    loss_grant = (results.get("b") or {}).get("grant") or {}
    loss_id = str(loss_grant.get("grant_id") or "")
    def sql_true(sql: str) -> bool:
        return psql(sql).strip().lower() in {"t", "true"}

    results["retry_window_is_15_minutes"] = sql_true("select auth.retry_window() = interval '15 minutes'")
    if loss_id:
        results["loss_inside_window"] = sql_true(
            "select created_at + auth.retry_window() > clock_timestamp() "
            f"from auth.authorization_request where grant_id = '{loss_id}'"
        )
        results["loss_terminate_inside_window"] = int(
            psql(
                "select auth.terminate_issued_request(request_id, false) "
                f"from auth.authorization_request where grant_id = '{loss_id}'"
            )
            or "0"
        )
        results["loss_status_after_terminate"] = psql(
            f"select status from auth.authorization_request where grant_id = '{loss_id}'"
        )
    results["preserved_past_window"] = sql_true(
        "select created_at + auth.retry_window() <= clock_timestamp() "
        f"from auth.authorization_request where grant_id = '{preserved_id}'"
    )
    completed = subprocess.run(
        [
            str(ROOT / "agent-python" / ".venv" / "Scripts" / "python.exe"),
            "-m",
            "pytest",
            "tests/test_ticket_http_budget.py",
            "tests/test_http_budget.py",
            "tests/test_internal_knowledge_qa.py",
            "-q",
            "--tb=line",
        ],
        cwd=str(ROOT / "agent-python"),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )
    results["python_directed"] = completed.returncode
    java_test = subprocess.run(
        [
            str(MAVEN),
            "-q",
            "-Dtest=InternalKnowledgeQaTicketControllerTest,KnowledgeQaTicketStoreTest,ActorTicketStoreTest",
            "test",
        ],
        cwd=str(ROOT / "backend-java"),
        env={**os.environ, "JAVA_HOME": str(JAVA_HOME), "Path": str(JAVA_HOME / "bin") + ";" + str(MAVEN.parent) + ";" + os.environ.get("Path", "")},
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )
    results["java_directed"] = java_test.returncode
    due = psql(
        "select string_agg(request_id, ',') from auth.authorization_request "
        "where request_id like 'day99%' and status = 'issued' "
        "and created_at + interval '15 minutes' <= clock_timestamp()"
    )
    terminated: list[str] = []
    for request_id in [item for item in due.split(",") if item]:
        count = int(psql(f"select auth.terminate_issued_request('{request_id}', false)"))
        terminated.append(f"{request_id}:{count}:{grant_view(request_id).get('status')}")
    results["day99_terminated_after_window"] = terminated
    results["preserved_issued"] = psql(f"select status from auth.authorization_request where grant_id = '{preserved_id}'")
    auth_after = psql(
        "select (select count(*) from auth.authorization_request), "
        "(select count(*) from auth.authorization_grant), "
        "(select count(*) from auth.authorization_request where status = 'issued' and created_at + interval '15 minutes' <= clock_timestamp())"
    )
    results["auth_after"] = [int(item) for item in auth_after.split("|")]
    results["auth_before"] = [requests_before, grant_rows_before, issued_before, past_before]
    after = counts()
    results["before"] = before
    results["after"] = after
    results["memory_unchanged"] = before["memory_item"] == after["memory_item"] and before["memory_audit"] == after["memory_audit"]
    results["schema_unchanged"] = before["schema_migrations"] == after["schema_migrations"]
    production_after = production_snapshot()
    results["production_container_stable"] = shadow_budget.apply_production_observation(
        results, production_before, production_after
    )
    results["shutdown_exits"] = shadow_budget.take_exits()
    results["production_before"] = production_before
    results["production_after"] = production_after
    text = json.dumps(results, ensure_ascii=False, indent=2)
    for secret in (app_password, business_password, authorizer_password, jwt_secret, redis_password):
        text = text.replace(secret, "***")
    (ROOT / "database" / "postgres" / "migrations" / "authorization" / "day99_results.json").write_text(text, encoding="utf-8")
    print(json.dumps({key: results.get(key) for key in results if key not in {"production_before", "production_after"}}, ensure_ascii=False, indent=2))
    business = ("memory_item", "memory_audit", "checkpoints", "checkpoint_writes", "thread_run")
    scenario_a = results.get("a") or {}
    scenario_b = results.get("b") or {}
    scenario_cross = results.get("cross_tenant") or {}
    scenario_race = results.get("e_race") or {}
    race_statuses = list(scenario_race.get("statuses") or [])

    def unchanged(item: dict[str, object]) -> bool:
        before_counts = item.get("counts_before") or {}
        after_counts = item.get("counts_after") or {}
        return bool(before_counts) and all(before_counts.get(key) == after_counts.get(key) for key in business)

    required = [
        results.get("error") is None,
        results.get("java_ready") is True,
        results.get("python_started") is True,
        results.get("java_grant_mode") is True,
        (results.get("budget") or {}).get("worker_wait_source") == "derived",
        scenario_a.get("status") == 200,
        scenario_a.get("graph") is True,
        scenario_a.get("redis_gone") is True,
        scenario_a.get("replay_status") not in (None, 200),
        (scenario_a.get("grant") or {}).get("status") == "consumed",
        scenario_b.get("graph") is False,
        scenario_b.get("redis_gone") is True,
        scenario_b.get("wrong_proof") == "28000",
        scenario_b.get("replay_status") not in (None, 200),
        (scenario_b.get("grant") or {}).get("status") == "issued",
        (scenario_b.get("grant") or {}).get("grant_row") is True,
        unchanged(scenario_b),
        scenario_cross.get("status") == 401,
        scenario_cross.get("graph") is False,
        scenario_cross.get("owner_graph") is False,
        scenario_cross.get("redis_gone") is True,
        scenario_cross.get("replay_status") not in (None, 200),
        (scenario_cross.get("grant") or {}).get("status") == "issued",
        unchanged(scenario_cross),
        len(race_statuses) == 2,
        race_statuses.count(200) == 1,
        results.get("retry_window_is_15_minutes") is True,
        results.get("loss_inside_window") is True,
        results.get("loss_terminate_inside_window") == 0,
        results.get("loss_status_after_terminate") == "issued",
        results.get("preserved_past_window") is True,
        results.get("preserved_issued") == "issued",
        results.get("memory_unchanged") is True,
        results.get("schema_unchanged") is True,
        results.get("production_container_stable") is True,
        results.get("production_database_observation") == "unknown",
    ]
    if not all(required):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
