"""Day98: one-time ticket redeem has a wall-clock budget and stays isolated.

Java is the real Spring Boot process. Redis GETDEL is the real ticket store.
A local proxy only changes the bytes Python sees after Java has answered.
Windows stop is CTRL_BREAK_EVENT. This runner does not migrate or flush.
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
from uuid import uuid4

import shadow_budget
from run_day95_shutdown import (
    activity,
    assert_shadow,
    child_env,
    counts,
    process_gone,
    production_snapshot,
    psql,
    start_uvicorn,
    stop,
    wait_log,
)

ROOT = Path(__file__).resolve().parents[2]
MAVEN = Path(r"D:\Programs\maven\apache-maven-3.9.11\bin\mvn.cmd")
JAVA_HOME = Path(r"D:\Program Files\Java\jdk-25.0.4.1+1")
JAVA_PORT = 18141
PROXY_PORT = 18142
MODEL_PORT = 18145
PYTHON_PORT = 18146
TOKEN = "day98-internal-token"
TENANT = "00000000-0000-4000-8000-00000000e095"
ACTOR = "00000000-0000-4000-8000-00000000a095"
MODES: dict[str, str] = {}
EVENTS: list[dict[str, object]] = []
EVENT_LOCK = threading.Lock()


def remember(ticket: str, mode: str) -> None:
    MODES[hashlib.sha256(ticket.encode()).hexdigest()[:12]] = mode


def note(event: dict[str, object]) -> None:
    with EVENT_LOCK:
        EVENTS.append(event)


def snapshot_events() -> list[dict[str, object]]:
    with EVENT_LOCK:
        return [dict(item) for item in EVENTS]


class Proxy(threading.Thread):
    def __init__(self, java_port: int) -> None:
        super().__init__(daemon=True)
        self.java_port = java_port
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

    def _handle(self, client: socket.socket) -> None:
        label = ""
        started = time.time()
        try:
            head, body = _read_message(client, 5)
            label = _label(head)
            mode = MODES.get(label, "ok")
            upstream = socket.create_connection(("127.0.0.1", self.java_port), 5)
            try:
                upstream.sendall(head + b"\r\n\r\n" + body)
                raw = _read_raw_response(upstream)
            finally:
                upstream.close()
            answered = time.time()
            response_head, _, response_body = raw.partition(b"\r\n\r\n")
            note({"label": label, "mode": mode, "accepted": round(started, 3), "java_answered": round(answered, 3), "status": _status(response_head), "body_bytes": len(response_body)})
            if mode == "hang":
                _hold(client)
            elif mode == "drip":
                _drip(client)
            elif mode == "drop":
                client.close()
            else:
                client.sendall(raw)
            note({"label": label, "mode": mode, "client_closed": round(time.time(), 3), "held": round(time.time() - answered, 3)})
        except OSError:
            note({"label": label, "mode": MODES.get(label, ""), "client_closed": round(time.time(), 3), "error": "socket"})
        finally:
            try:
                client.close()
            except OSError:
                pass


def _read_message(connection: socket.socket, timeout: float) -> tuple[bytes, bytes]:
    connection.settimeout(timeout)
    data = b""
    while b"\r\n\r\n" not in data:
        piece = connection.recv(4096)
        if not piece:
            break
        data += piece
        if len(data) > 1024 * 1024:
            break
    head, _, rest = data.partition(b"\r\n\r\n")
    length = 0
    for line in head.split(b"\r\n"):
        if line.lower().startswith(b"content-length:"):
            length = int(line.split(b":", 1)[1].strip())
    while len(rest) < length:
        piece = connection.recv(4096)
        if not piece:
            break
        rest += piece
    return head, rest[:length]


def _label(head: bytes) -> str:
    for line in head.split(b"\r\n"):
        if line.lower().startswith(b"x-knowledge-qa-ticket:"):
            ticket = line.split(b":", 1)[1].strip().decode("ascii", "ignore")
            return hashlib.sha256(ticket.encode()).hexdigest()[:12]
    return ""


def _read_raw_response(connection: socket.socket) -> bytes:
    """Read one HTTP response, including a chunked body, and return the raw bytes.

    Java answers the ticket redeem with Transfer-Encoding: chunked and no
    Content-Length. Dropping the bytes that arrived with the headers would
    make Python see status 200 and an empty body.
    """
    connection.settimeout(5)
    data = bytearray()
    while b"\r\n\r\n" not in data:
        piece = connection.recv(4096)
        if not piece:
            return bytes(data)
        data.extend(piece)
    header, _, rest = bytes(data).partition(b"\r\n\r\n")
    body = bytearray(rest)
    lower = header.lower()
    if b"content-length:" in lower:
        length = 0
        for line in header.split(b"\r\n"):
            if line.lower().startswith(b"content-length:"):
                length = int(line.split(b":", 1)[1].strip())
        while len(body) < length:
            piece = connection.recv(4096)
            if not piece:
                break
            body.extend(piece)
        body = body[:length]
    elif b"transfer-encoding:" in lower and b"chunked" in lower:
        while not _chunked_complete(body):
            piece = connection.recv(4096)
            if not piece:
                break
            body.extend(piece)
    else:
        connection.settimeout(0.4)
        try:
            while True:
                piece = connection.recv(4096)
                if not piece:
                    break
                body.extend(piece)
        except TimeoutError:
            pass
    return header + b"\r\n\r\n" + bytes(body)


def _chunked_complete(body: bytes | bytearray) -> bool:
    index = 0
    raw = bytes(body)
    while True:
        end = raw.find(b"\r\n", index)
        if end < 0:
            return False
        size_token = raw[index:end].split(b";", 1)[0].strip()
        try:
            size = int(size_token, 16)
        except ValueError:
            return False
        index = end + 2
        if size == 0:
            return raw[index:].startswith(b"\r\n") or b"\r\n\r\n" in raw[index:]
        index += size + 2
        if index > len(raw):
            return False


def _status(head: bytes) -> int:
    parts = head.split(b" ", 2)
    if len(parts) < 2 or not parts[1].isdigit():
        return 0
    return int(parts[1])


def _hold(connection: socket.socket) -> None:
    connection.settimeout(0.3)
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            piece = connection.recv(1)
        except TimeoutError:
            continue
        except OSError:
            return
        if not piece:
            return


def _drip(connection: socket.socket) -> None:
    deadline = time.time() + 3
    try:
        while time.time() < deadline:
            connection.sendall(b"H")
            time.sleep(0.25)
    except OSError:
        return


def plant(redis, ticket: str, conversation: str) -> str:
    key = "knowledge-qa-ticket:v1:" + hashlib.sha256(ticket.encode()).hexdigest()
    expires = int((time.time() + 170) * 1000)
    value = f"v1|{TENANT}|{ACTOR}|{conversation}|knowledge_qa_stream|false|{expires}"
    redis.set(key, value, ex=170)
    return key


def call_python(port: int, ticket: str, conversation: str, timeout: float) -> tuple[int, str]:
    body = json.dumps(
        {"conversation_id": conversation, "question": "付款由谁审批？", "knowledge_qa_ticket": ticket}
    ).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/internal/v1/knowledge-qa/stream",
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
            return response.status, b"".join(chunks)[:800].decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(400).decode("utf-8", "replace")
    except (TimeoutError, OSError) as exc:
        return 0, exc.__class__.__name__


def start_model() -> socket.socket:
    # The model stub is only used after a successful redeem enters the graph.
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
    return server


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


def _stop_listener(port: int) -> None:
    completed = subprocess.run(["netstat", "-ano"], capture_output=True, text=True)
    for line in completed.stdout.splitlines():
        if f":{port} " in line and "LISTENING" in line:
            pid = int(line.split()[-1])
            subprocess.run(["taskkill", "/PID", str(pid), "/T"], capture_output=True, text=True)
            return


def java_answers() -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{JAVA_PORT}/internal/v1/knowledge-qa/tickets/redeem", timeout=2) as response:
            return response.status in {401, 400}
    except urllib.error.HTTPError as exc:
        return exc.code in {401, 400}
    except (TimeoutError, OSError, urllib.error.URLError):
        return False


def java_ready(process: subprocess.Popen[str], log_path: Path) -> bool:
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


def prefix_count(client) -> int:
    return sum(1 for _key in client.scan_iter(match="knowledge-qa-ticket:v1:*", count=200))


def relevant() -> list[dict[str, str]]:
    return [row for row in activity() if "build=day98" in row["application_name"]]


def public(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    return [
        {"pid": row["pid"], "state": row["state"], "pool": "checkpoint" if "pool=checkpoint" in row["application_name"] else "agent"}
        for row in rows
    ]


def borrowed(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    return [row for row in public(rows) if row["state"] in {"active", "idle in transaction"}]


def launch_python(env: dict[str, str], log: Path, graceful: int):
    return start_uvicorn(PYTHON_PORT, env, log, graceful)


def python_env(app_password: str, redis_password: str) -> dict[str, str]:
    env = child_env(app_password, redis_password, f"http://127.0.0.1:{PROXY_PORT}", 0)
    env.update(
        {
            "BUILD_VERSION": "day98",
            "DAY95_QA_HOLD_SECONDS": "0",
            "DAY94_DRAIN_PROBE": "0",
            "AGENT_INTERNAL_TOKEN": TOKEN,
            "JAVA_BASE_URL": f"http://127.0.0.1:{PROXY_PORT}",
            "JAVA_TIMEOUT_SECONDS": "2.5",
            "SILICONFLOW_API_KEY": "day98-local-key",
            "SILICONFLOW_BASE_URL": f"http://127.0.0.1:{MODEL_PORT}/v1",
            "EMBEDDING_TIMEOUT_SECONDS": "2",
            "CHAT_TIMEOUT_SECONDS": "2",
            "RERANKER_ENABLED": "false",
        }
    )
    shadow_budget.finalize_env(env)
    return env


def read_log(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""


def main() -> None:
    identity = assert_shadow()
    redis_password = identity.pop("redis_password")
    before = counts()
    production_before = production_snapshot()
    client = redis_client(redis_password)
    tickets_before = prefix_count(client)
    app_password = secrets.token_hex(18)
    business_password = secrets.token_hex(18)
    psql(f"ALTER ROLE agent_app PASSWORD '{app_password}'")
    java_already = java_answers()
    if not java_already:
        psql(f"ALTER ROLE business_app PASSWORD '{business_password}'")
    logs = ROOT / "agent-python" / "tests" / "_day98_logs"
    prior_java_log = (logs / "java.log").read_text(encoding="utf-8", errors="replace") if (logs / "java.log").exists() else ""
    if logs.exists():
        for child in logs.iterdir():
            if java_already and child.name == "java.log":
                continue
            child.unlink()
    logs.mkdir(exist_ok=True)
    if java_already and prior_java_log and not (logs / "java.log").exists():
        (logs / "java.log").write_text(prior_java_log, encoding="utf-8")
    java_env = os.environ.copy()
    java_env.update(
        {
            "POSTGRES_HOST": "127.0.0.1",
            "POSTGRES_PORT": "55540",
            "POSTGRES_DB": "day83_auth_shadow",
            "BUSINESS_APP_PASSWORD": business_password,
            "REDIS_HOST": "127.0.0.1",
            "REDIS_PORT": "56390",
            "REDIS_PASSWORD": redis_password,
            "JWT_SECRET": secrets.token_hex(32),
            "JWT_ISSUER": "enterprise-agent",
            "AGENT_INTERNAL_TOKEN": TOKEN,
            "AGENT_SERVICE_BASE_URL": f"http://127.0.0.1:{PYTHON_PORT}",
            "ENTERPRISE_MEMORY_AUTHORIZATION_MODE": "legacy",
            "MINIO_ENDPOINT": "http://127.0.0.1:9",
            "MINIO_ACCESS_KEY": "day98",
            "MINIO_SECRET_KEY": "day98",
            "SERVER_PORT": str(JAVA_PORT),
            "JAVA_HOME": str(JAVA_HOME),
            "Path": str(JAVA_HOME / "bin") + ";" + str(MAVEN.parent) + ";" + java_env.get("Path", ""),
        }
    )
    if java_env["POSTGRES_PORT"] == "5432" or java_env["POSTGRES_DB"] == "enterprise" or java_env["REDIS_PORT"] == "6379":
        raise RuntimeError("java environment points at production")
    java_log = logs / "java.log"
    java = None if java_already else start_java(java_env, java_log)
    model = start_model()
    proxy = Proxy(JAVA_PORT)
    proxy.start()
    results: dict[str, object] = {
        "identity": identity,
        "redis_port": 56390,
        "java_port": JAVA_PORT,
        "proxy_port": PROXY_PORT,
        "python_port": PYTHON_PORT,
        "app_env": "prod",
        "ticket_budget_seconds": 2.5,
        "stop_signal": "CTRL_BREAK_EVENT",
        "before": before,
        "tickets_before": tickets_before,
        "production_before": production_before,
    }
    python = None
    try:
        ready = java_already or java_ready(java, java_log)
        java_text = read_log(java_log)
        results["java_ready"] = ready
        results["java_pid"] = None if java is None else java.pid
        results["java_reused"] = java_already
        results["java_no_migration"] = "未执行迁移" in java_text
        if not ready:
            results["java_log_tail"] = java_text[-1200:]
            raise RuntimeError("java did not become ready")
        env = python_env(app_password, redis_password)
        log = logs / "python.log"
        python = launch_python(env, log, 1)
        if not wait_log(log, "Application startup complete.", python, 40):
            results["python_started"] = False
            results["python_log_tail"] = read_log(log)[-800:]
            raise RuntimeError("python did not start")
        results["python_started"] = True
        results["python_pid"] = python.pid
        results["migration_skipped"] = "未执行迁移" in read_log(log)
        results.update(run_requests(client, log, python))
    finally:
        if python is not None and python.poll() is None:
            stop(python)
            try:
                shadow_budget.await_exit(python, 50, "python")
            except Exception:
                python.kill()
        proxy.close()
        model.shutdown()
        if java is not None and java.poll() is None:
            stop(java)
            try:
                shadow_budget.await_exit(java, 20, "java")
            except Exception:
                java.kill()
        elif java_already:
            _stop_listener(JAVA_PORT)
        after = counts()
        production_after = production_snapshot()
        results["after"] = after
        results["tickets_after"] = prefix_count(client)
        results["production_after"] = production_after
        results["memory_unchanged"] = (
            before["memory_item"] == after["memory_item"]
            and before["memory_audit"] == after["memory_audit"]
            and before["schema_migrations"] == after["schema_migrations"]
        )
        results["production_container_stable"] = shadow_budget.apply_production_observation(
            results, production_before, production_after
        )
        results["budget"] = shadow_budget.budget_record(shadow_budget.budget_for_env(python_env(app_password, redis_password)))
        results["shutdown_exits"] = shadow_budget.take_exits()
        client.close()
        text = json.dumps(results, ensure_ascii=False, indent=2)
        for secret in (app_password, business_password, redis_password, java_env.get("JWT_SECRET", "")):
            if secret:
                text = text.replace(secret, "***")
        (ROOT / "database" / "postgres" / "migrations" / "authorization" / "day98_results.json").write_text(text, encoding="utf-8")
    required = [
        results.get("java_ready") is True,
        results.get("java_no_migration") is True,
        results.get("migration_skipped") is True,
        results.get("normal_status") == 200,
        results.get("normal_graph") is True,
        results.get("normal_consumed") is True,
        results.get("normal_replay_status") == 401,
        results.get("normal_replay_graph") is False,
        results.get("hang_status") == 503,
        results.get("hang_graph") is False,
        results.get("hang_consumed") is True,
        results.get("hang_java_calls") == 1,
        results.get("hang_elapsed") is not None and float(results["hang_elapsed"]) < 4.0,
        results.get("drip_status") == 503,
        results.get("drip_graph") is False,
        results.get("drip_consumed") is True,
        results.get("drip_closed") is True,
        results.get("drip_elapsed") is not None and float(results["drip_elapsed"]) < 4.0,
        results.get("drop_status") == 503,
        results.get("drop_graph") is False,
        results.get("drop_consumed") is True,
        results.get("drop_java_calls") == 1,
        results.get("fast_status") == 200,
        results.get("fast_graph") is True,
        results.get("slow_status") == 503,
        results.get("slow_graph") is False,
        results.get("fast_consumed") is True,
        results.get("slow_consumed") is True,
        results.get("fast_during_slow") is True,
        results.get("stop_asgi_cancelled") is True,
        results.get("stop_http_after_asgi") is True,
        results.get("stop_worker_before_pool") is True,
        results.get("stop_graph") is False,
        results.get("stop_pools_skipped") is False,
        results.get("stop_process_exited") is True,
        results.get("stop_pools_after") == [],
        results.get("memory_unchanged") is True,
        results.get("production_container_stable") is True,
        results.get("production_database_observation") == "unknown",
        (results.get("budget") or {}).get("worker_wait_source") == "derived",
    ]
    if not all(required):
        print(json.dumps({key: results.get(key) for key in results if key not in {"production_before", "production_after", "before", "after"}}, ensure_ascii=False, indent=2))
        raise SystemExit(1)


def run_requests(client, log: Path, process) -> dict[str, object]:
    outcome: dict[str, object] = {}
    normal_ticket = "day98normal" + secrets.token_hex(16)
    normal_conversation = str(uuid4())
    remember(normal_ticket, "ok")
    normal_key = plant(client, normal_ticket, normal_conversation)
    started = time.time()
    status, _body = call_python(PYTHON_PORT, normal_ticket, normal_conversation, 15)
    outcome["normal_status"] = status
    outcome["normal_elapsed"] = round(time.time() - started, 3)
    text = read_log(log)
    outcome["normal_graph"] = normal_conversation[:8] in text and "knowledge qa node returned" in text
    outcome["normal_consumed"] = client.get(normal_key) is None
    replay_status, _replay = call_python(PYTHON_PORT, normal_ticket, normal_conversation, 10)
    outcome["normal_replay_status"] = replay_status
    replay_text = read_log(log)
    outcome["normal_replay_graph"] = replay_text.count("knowledge qa node returned") > text.count("knowledge qa node returned")

    hang_ticket = "day98hang" + secrets.token_hex(16)
    hang_conversation = str(uuid4())
    remember(hang_ticket, "hang")
    hang_key = plant(client, hang_ticket, hang_conversation)
    before_events = len(snapshot_events())
    started = time.time()
    status, _body = call_python(PYTHON_PORT, hang_ticket, hang_conversation, 10)
    outcome["hang_status"] = status
    outcome["hang_elapsed"] = round(time.time() - started, 3)
    outcome["hang_graph"] = hang_conversation[:8] in read_log(log) and "knowledge qa node returned" in _slice(log, hang_conversation[:8])
    outcome["hang_consumed"] = client.get(hang_key) is None
    outcome["hang_java_calls"] = sum(1 for item in snapshot_events()[before_events:] if item.get("label") == hashlib.sha256(hang_ticket.encode()).hexdigest()[:12] and "java_answered" in item)

    drip_ticket = "day98drip" + secrets.token_hex(16)
    drip_conversation = str(uuid4())
    remember(drip_ticket, "drip")
    drip_key = plant(client, drip_ticket, drip_conversation)
    before_events = len(snapshot_events())
    started = time.time()
    status, _body = call_python(PYTHON_PORT, drip_ticket, drip_conversation, 10)
    outcome["drip_status"] = status
    outcome["drip_elapsed"] = round(time.time() - started, 3)
    outcome["drip_graph"] = "knowledge qa node returned" in _slice(log, drip_conversation[:8])
    outcome["drip_consumed"] = client.get(drip_key) is None
    drip_label = hashlib.sha256(drip_ticket.encode()).hexdigest()[:12]
    deadline = time.time() + 1
    drip_events = [item for item in snapshot_events()[before_events:] if item.get("label") == drip_label]
    while time.time() < deadline and not any(item.get("client_closed") for item in drip_events):
        time.sleep(0.05)
        drip_events = [item for item in snapshot_events()[before_events:] if item.get("label") == drip_label]
    outcome["drip_closed"] = any(item.get("client_closed") for item in drip_events)
    outcome["drip_held"] = next((item.get("held") for item in drip_events if "held" in item), None)

    drop_ticket = "day98drop" + secrets.token_hex(16)
    drop_conversation = str(uuid4())
    remember(drop_ticket, "drop")
    drop_key = plant(client, drop_ticket, drop_conversation)
    before_events = len(snapshot_events())
    status, _body = call_python(PYTHON_PORT, drop_ticket, drop_conversation, 10)
    outcome["drop_status"] = status
    outcome["drop_graph"] = "knowledge qa node returned" in _slice(log, drop_conversation[:8])
    outcome["drop_consumed"] = client.get(drop_key) is None
    drop_label = hashlib.sha256(drop_ticket.encode()).hexdigest()[:12]
    outcome["drop_java_calls"] = sum(1 for item in snapshot_events()[before_events:] if item.get("label") == drop_label and "java_answered" in item)

    fast_ticket = "day98fast" + secrets.token_hex(16)
    slow_ticket = "day98slow" + secrets.token_hex(16)
    fast_conversation = str(uuid4())
    slow_conversation = str(uuid4())
    remember(fast_ticket, "ok")
    remember(slow_ticket, "hang")
    fast_key = plant(client, fast_ticket, fast_conversation)
    slow_key = plant(client, slow_ticket, slow_conversation)
    box: dict[str, object] = {}

    def run_fast() -> None:
        box["fast_started"] = time.time()
        box["fast_status"], _body = call_python(PYTHON_PORT, fast_ticket, fast_conversation, 15)
        box["fast_finished"] = time.time()
        box["slow_still_blocked"] = slow_thread.is_alive()

    def run_slow() -> None:
        box["slow_started"] = time.time()
        box["slow_status"], _body = call_python(PYTHON_PORT, slow_ticket, slow_conversation, 10)
        box["slow_finished"] = time.time()

    slow_thread = threading.Thread(target=run_slow)
    fast_thread = threading.Thread(target=run_fast)
    slow_thread.start()
    time.sleep(0.3)
    fast_thread.start()
    fast_thread.join(15)
    slow_thread.join(15)
    outcome["fast_status"] = box.get("fast_status")
    outcome["slow_status"] = box.get("slow_status")
    outcome["fast_graph"] = "knowledge qa node returned" in _slice(log, fast_conversation[:8])
    outcome["slow_graph"] = "knowledge qa node returned" in _slice(log, slow_conversation[:8])
    outcome["fast_consumed"] = client.get(fast_key) is None
    outcome["slow_consumed"] = client.get(slow_key) is None
    outcome["fast_during_slow"] = box.get("slow_still_blocked") is True

    stop_ticket = "day98stop" + secrets.token_hex(16)
    stop_conversation = str(uuid4())
    remember(stop_ticket, "hang")
    stop_key = plant(client, stop_ticket, stop_conversation)
    holder: dict[str, object] = {}

    def run_stop() -> None:
        holder["status"], _body = call_python(PYTHON_PORT, stop_ticket, stop_conversation, 15)

    threading.Thread(target=run_stop, daemon=True).start()
    if not wait_log(log, "knowledge qa ticket redeem started", process, 10):
        outcome["stop_started"] = False
        return outcome
    # The newest redeem start is this request. Give the proxy time to reach Java.
    time.sleep(0.4)
    during = relevant()
    outcome["stop_borrowed_during"] = borrowed(during)
    stop(process)
    try:
        code = shadow_budget.await_exit(process, 50, "stop")
    except Exception:
        process.kill()
        code = shadow_budget.await_exit(process, 10, "stop-kill")
    text = read_log(log)
    asgi_at = text.find("knowledge qa asgi task cancelled during ticket redeem")
    http_at = text.rfind("票据兑换 HTTP 调用结束")
    worker_at = text.rfind("knowledge qa ticket redeem finished")
    pool_at = text.rfind("开始关闭基础设施")
    outcome["stop_asgi_cancelled"] = asgi_at != -1
    outcome["stop_http_after_asgi"] = http_at != -1 and asgi_at != -1 and asgi_at < http_at
    outcome["stop_worker_before_pool"] = worker_at != -1 and pool_at != -1 and worker_at < pool_at
    outcome["stop_graph"] = "knowledge qa node returned" in _slice_text(text, stop_conversation[:8])
    outcome["stop_pools_skipped"] = "连接池未关闭" in text
    outcome["stop_active_workers_zero"] = "active_workers=0" in text
    outcome["stop_exit_code"] = code
    outcome["stop_process_exited"] = process_gone(process.pid)
    outcome["stop_pools_after"] = public(relevant())
    outcome["stop_consumed"] = client.get(stop_key) is None
    outcome["events"] = snapshot_events()
    return outcome


def _slice(path: Path, request_id: str) -> str:
    return _slice_text(read_log(path), request_id)


def _slice_text(text: str, request_id: str) -> str:
    lines = [line for line in text.splitlines() if request_id in line]
    return "\n".join(lines)


if __name__ == "__main__":
    main()
