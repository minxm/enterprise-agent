"""Day95: real Knowledge QA SSE cancellation against the day83 shadow.

The model node is replaced only when DAY95_QA_HOLD_SECONDS is set on the test
process. The graph, checkpointer, and both pools are the application ones.
Windows stop uses CTRL_BREAK_EVENT. SIGTERM is not used. No migrations.
"""

from __future__ import annotations

import json
import os
import secrets
import signal
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import shadow_budget

ROOT = Path(__file__).resolve().parents[2]
PYTHON = ROOT / "agent-python" / ".venv" / "Scripts" / "python.exe"
CONTAINER = "enterprise-agent-day83-auth-shadow"
REDIS_CONTAINER = "enterprise-agent-day83-redis-shadow"
DB = "day83_auth_shadow"
EXPECTED_SYSTEM = "7713836660027031590"
PRODUCTION_SYSTEM = "7706444388902686758"
PORT = 55540
REDIS_PORT = 56390
TOKEN = "day95-internal-token"
TENANT = "00000000-0000-4000-8000-00000000e095"
ACTOR = "00000000-0000-4000-8000-00000000a095"
QUESTION = "付款由谁审批？"


def psql(sql: str) -> str:
    completed = subprocess.run(
        ["docker", "exec", "-i", CONTAINER, "psql", "-U", "day83_admin", "-d", DB, "-v", "ON_ERROR_STOP=1", "-tA"],
        input=sql,
        capture_output=True,
        encoding="utf-8",  # SQL 里有中文；不依赖控制台代码页
        errors="replace",
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip().splitlines()[-1:] or ["shadow admin query failed"]
        raise RuntimeError(detail[0][:240])
    return completed.stdout.strip()


def ensure_shadow() -> None:
    for name in (CONTAINER, REDIS_CONTAINER):
        status = subprocess.check_output(["docker", "inspect", "-f", "{{.State.Status}}", name], text=True).strip()
        if status != "running":
            subprocess.check_call(["docker", "start", name])


def assert_shadow() -> dict[str, str]:
    ensure_shadow()
    inspected = json.loads(subprocess.check_output(["docker", "inspect", CONTAINER], text=True))
    bindings = inspected[0]["NetworkSettings"]["Ports"].get("5432/tcp") or []
    host_ports = [item.get("HostPort") for item in bindings]
    if host_ports != ["55540"]:
        raise RuntimeError("shadow port binding is not 55540")
    database, user, system = psql(
        "select current_database(), current_user, (select system_identifier::text from pg_control_system())"
    ).split("|")
    if database != DB or user != "day83_admin" or system != EXPECTED_SYSTEM or system == PRODUCTION_SYSTEM:
        raise RuntimeError("shadow identity does not match")
    redis = json.loads(subprocess.check_output(["docker", "inspect", REDIS_CONTAINER], text=True))
    command = redis[0]["Config"]["Cmd"] or []
    redis_ports = [item.get("HostPort") for item in (redis[0]["NetworkSettings"]["Ports"].get("6379/tcp") or [])]
    if redis_ports != [str(REDIS_PORT)]:
        raise RuntimeError("shadow redis port is not 56390")
    password = ""
    for index, item in enumerate(command):
        if item == "--requirepass" and index + 1 < len(command):
            password = command[index + 1]
    if not password:
        raise RuntimeError("shadow redis password is missing")
    return {"database": database, "system_identifier": system, "host_port": "55540", "redis_password": password}


def counts() -> dict[str, int]:
    text = psql(
        "select (select count(*) from agent.memory_item), "
        "(select count(*) from agent.memory_audit), "
        "(select count(*) from agent.schema_migrations), "
        "(select count(*) from agent.checkpoints), "
        "(select count(*) from agent.checkpoint_writes), "
        "(select count(*) from agent.thread_run)"
    )
    memory, audit, versions, checkpoints, writes, thread_run = text.split("|")
    return {
        "memory_item": int(memory),
        "memory_audit": int(audit),
        "schema_migrations": int(versions),
        "checkpoints": int(checkpoints),
        "checkpoint_writes": int(writes),
        "thread_run": int(thread_run),
    }


def activity() -> list[dict[str, str]]:
    text = psql(
        "select pid::text || '|' || coalesce(state, '') || '|' || usename || '|' || datname || '|' || "
        "application_name || '|' || left(regexp_replace(coalesce(query, ''), '\\s+', ' ', 'g'), 40) "
        "from pg_stat_activity where application_name like 'ea.py;%' order by application_name, pid"
    )
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        pid, state, user, database, name, query = line.split("|", 5)
        rows.append(
            {
                "pid": pid,
                "state": state,
                "usename": user,
                "datname": database,
                "application_name": name,
                "query": query,
                "pg_sleep": "pg_sleep" in query,
            }
        )
    return rows


def relevant(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    return [row for row in rows if "build=day95" in row["application_name"]]


def production_snapshot() -> dict[str, object]:
    """Container identity only. The production database is not opened.

    Day104 used to read the repository-root .env and SELECT the production
    database. docker inspect shows whether a container was restarted. It does
    not show whether rows inside the database changed, so the database
    observation stays unknown.
    """
    return shadow_budget.production_container_observation()


def child_env(app_password: str, redis_password: str, java_base: str, hold_seconds: float) -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "APP_ENV": "prod",
            "ENTERPRISE_INFRA_ENABLED": "true",
            "POSTGRES_HOST": "127.0.0.1",
            "POSTGRES_PORT": str(PORT),
            "POSTGRES_DB": DB,
            "AGENT_APP_USER": "agent_app",
            "AGENT_APP_PASSWORD": app_password,
            "REDIS_HOST": "127.0.0.1",
            "REDIS_PORT": str(REDIS_PORT),
            "REDIS_PASSWORD": redis_password,
            "AGENT_INTERNAL_TOKEN": TOKEN,
            "JAVA_BASE_URL": java_base,
            "BUILD_VERSION": "day95",
            "MEMORY_AUTHORIZATION_MODE": "legacy",
            "SILICONFLOW_API_KEY": "",
            "PYTHONUNBUFFERED": "1",
            "DAY94_DRAIN_PROBE": "0",
            "DAY95_QA_HOLD_SECONDS": str(hold_seconds),
            "EMBEDDING_TIMEOUT_SECONDS": "1",
            "CHAT_TIMEOUT_SECONDS": "1",
            "RERANKER_ENABLED": "false",
        }
    )
    shadow_budget.finalize_env(env)
    return env


def start_uvicorn(port: int, env: dict[str, str], log_path: Path, graceful: int | None) -> subprocess.Popen[str]:
    command = [str(PYTHON), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port), "--workers", "1"]
    if graceful is not None:
        command.extend(["--timeout-graceful-shutdown", str(graceful)])
    log = log_path.open("w", encoding="utf-8")
    return subprocess.Popen(
        command,
        cwd=str(ROOT / "agent-python"),
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
        text=True,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
    )


def wait_log(path: Path, text: str, process: subprocess.Popen[str], timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if path.exists() and text in path.read_text(encoding="utf-8", errors="replace"):
            return True
        if process.poll() is not None:
            return False
        time.sleep(0.05)
    return False


def stop(process: subprocess.Popen[str]) -> None:
    os.kill(process.pid, signal.CTRL_BREAK_EVENT)


def process_gone(pid: int) -> bool:
    completed = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, errors="replace")
    return str(pid) not in completed.stdout


def wait_clear(timeout: float = 10) -> list[dict[str, str]]:
    deadline = time.time() + timeout
    rows = relevant(activity())
    while rows and time.time() < deadline:
        time.sleep(0.2)
        rows = relevant(activity())
    return rows


def before(text: str, earlier: str, later: str) -> bool:
    left = text.find(earlier)
    right = text.find(later)
    return left != -1 and right != -1 and left < right


def last_before(text: str, earlier: str, later: str) -> bool:
    """Order the last copy of each marker.

    One request starts a ticket worker and later a graph worker. They do not
    overlap, so the first ``worker finished`` line is the ticket worker and is
    not the graph worker the shutdown scenarios are watching.
    """
    left = text.rfind(earlier)
    right = text.rfind(later)
    return left != -1 and right != -1 and left < right


def event_names(raw: bytes) -> list[str]:
    return [line[7:].decode(errors="replace") for line in raw.splitlines() if line.startswith(b"event: ")]


def ticket_for(conversation: str) -> str:
    return "d95" + conversation.replace("-", "")


class RedeemHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path != "/internal/v1/knowledge-qa/tickets/redeem":
            self.send_response(404)
            self.end_headers()
            return
        ticket = self.headers.get("X-Knowledge-Qa-Ticket", "")
        hex_id = ticket[3:35]
        if len(hex_id) != 32:
            self.send_response(401)
            self.end_headers()
            return
        conversation = f"{hex_id[0:8]}-{hex_id[8:12]}-{hex_id[12:16]}-{hex_id[16:20]}-{hex_id[20:32]}"
        payload = {
            "code": 0,
            "message": "ok",
            "data": {
                "tenantId": TENANT,
                "actorId": ACTOR,
                "conversationId": conversation,
                "action": "knowledge_qa_stream",
                "allowTenantRead": False,
                "expiresAt": "2099-01-01T00:00:00Z",
            },
        }
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args: object) -> None:
        return


def start_stub() -> tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), RedeemHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def stream_request(port: int, conversation: str, timeout: float):
    import http.client

    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    body = json.dumps(
        {
            "conversation_id": conversation,
            "question": QUESTION,
            "knowledge_qa_ticket": ticket_for(conversation),
        }
    ).encode()
    connection.request(
        "POST",
        "/internal/v1/knowledge-qa/stream",
        body,
        {
            "X-Agent-Token": TOKEN,
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        },
    )
    return connection, connection.getresponse()


def read_until(response: object, token: bytes, seconds: float) -> bytes:
    import socket

    deadline = time.time() + seconds
    chunks: list[bytes] = []
    while time.time() < deadline and token not in b"".join(chunks):
        try:
            chunk = response.read(512)  # type: ignore[attr-defined]
        except (TimeoutError, socket.timeout, OSError, Exception):
            break
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks)


def read_available(response: object, seconds: float) -> bytes:
    import socket

    deadline = time.time() + seconds
    chunks: list[bytes] = []
    while time.time() < deadline:
        try:
            chunk = response.read(256)  # type: ignore[attr-defined]
        except (TimeoutError, socket.timeout, OSError, Exception):
            break
        if not chunk:
            break
        chunks.append(chunk)
        if b"event: run_completed" in b"".join(chunks) or b"event: run_failed" in b"".join(chunks):
            break
    return b"".join(chunks)


def http_ready(port: int) -> int:
    request = urllib.request.Request(f"http://127.0.0.1:{port}/api/v1/ready")
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status
    except (urllib.error.URLError, TimeoutError, OSError):
        return 0


def wait_sleep_rows(timeout: float = 5) -> list[dict[str, str]]:
    deadline = time.time() + timeout
    rows = relevant(activity())
    while time.time() < deadline:
        if any(row["pg_sleep"] for row in rows):
            return rows
        time.sleep(0.1)
        rows = relevant(activity())
    return rows


def scrub(text: str, secrets_to_hide: list[str]) -> str:
    cleaned = text
    for secret in secrets_to_hide:
        if secret:
            cleaned = cleaned.replace(secret, "***")
    return cleaned


def public_rows(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    return [
        {
            "pid": row["pid"],
            "state": row["state"],
            "usename": row["usename"],
            "datname": row["datname"],
            "pool": "checkpoint" if "pool=checkpoint" in row["application_name"] else "agent",
            "pg_sleep": row["pg_sleep"],
        }
        for row in rows
    ]


def run_complete(app_password: str, redis_password: str, java_base: str, logs: Path) -> dict[str, object]:
    wait_clear()
    conversation = str(uuid4())
    log = logs / "complete.log"
    process = start_uvicorn(18101, child_env(app_password, redis_password, java_base, 0.4), log, None)
    body = b""
    try:
        if not wait_log(log, "Application startup complete.", process, 30):
            return {"started": False}
        connection, response = stream_request(18101, conversation, 20)
        try:
            body = read_available(response, 15)
        finally:
            connection.close()
        text = log.read_text(encoding="utf-8", errors="replace")
        stop(process)
        code = shadow_budget.await_exit(process, 45, "complete")
        text = log.read_text(encoding="utf-8", errors="replace")
        names = event_names(body)
        return {
            "model_node_replaced": "day95 model node replaced" in text,
            "entered_knowledge_qa": "node_started" in names and b'"node":"knowledge_qa"' in body,
            "run_completed": names[-1:] == ["run_completed"] and "未调用模型".encode() in body,
            "worker_before_pool_close": before(text, "knowledge qa worker finished", "开始关闭基础设施"),
            "node_finished_before_shutdown": before(text, "day95 qa node finished", "开始执行 lifespan shutdown"),
            "asgi_cancelled": "knowledge qa asgi task cancelled" in text,
            "pools_after": wait_clear() == [],
            "process_exited": process_gone(process.pid),
            "exit_code": code,
            "os_pid": process.pid,
            "events": names,
        }
    finally:
        if process.poll() is None:
            process.kill()


def run_disconnect(app_password: str, redis_password: str, java_base: str, logs: Path) -> dict[str, object]:
    wait_clear()
    conversation = str(uuid4())
    log = logs / "disconnect.log"
    process = start_uvicorn(18102, child_env(app_password, redis_password, java_base, 4), log, None)
    try:
        if not wait_log(log, "Application startup complete.", process, 30):
            return {"started": False}
        holder: dict[str, object] = {"connection": None, "body": b""}

        def reader() -> None:
            connection, response = stream_request(18102, conversation, 20)
            holder["connection"] = connection
            if connection.sock is not None:
                connection.sock.settimeout(8)
            holder["body"] = read_until(response, b'"node":"knowledge_qa"', 8)

        thread = threading.Thread(target=reader)
        thread.start()
        if not wait_log(log, "day95 qa node holding", process, 10):
            connection = holder.get("connection")
            if connection is not None:
                connection.close()  # type: ignore[attr-defined]
            thread.join(2)
            return {"holding": False}
        thread.join(3)
        during = wait_sleep_rows()
        connection = holder.get("connection")
        if connection is not None:
            connection.close()  # type: ignore[attr-defined]
        partial = holder.get("body") if isinstance(holder.get("body"), bytes) else b""
        finished = wait_log(log, "knowledge qa drain observed", process, 20)
        text = log.read_text(encoding="utf-8", errors="replace")
        after = relevant(activity())
        ready = http_ready(18102)
        still_alive = process.poll() is None
        stop(process)
        code = shadow_budget.await_exit(process, 45, "disconnect")
        return {
            "model_node_replaced": "day95 model node replaced" in text,
            "http_disconnect": "knowledge qa http disconnect" in text,
            "asgi_cancelled_before_worker": before(text, "knowledge qa asgi task cancelled", "knowledge qa worker finished"),
            "drain_observed": "knowledge qa drain observed" in text,
            "worker_finished_while_server_up": finished and still_alive,
            "pg_sleep_during": any(row["pg_sleep"] for row in during),
            "pg_sleep_after": any(row["pg_sleep"] for row in after),
            "activity_during": public_rows(during),
            "activity_after_worker": public_rows(after),
            "server_ready_after_disconnect": ready == 200,
            "client_events": event_names(partial),
            "saw_knowledge_qa_event": b'"node":"knowledge_qa"' in partial,
            "client_saw_run_completed": b"event: run_completed" in partial,
            "process_exited": process_gone(process.pid),
            "exit_code": code,
            "os_pid": process.pid,
        }
    finally:
        if process.poll() is None:
            process.kill()


def run_normal_stop(app_password: str, redis_password: str, java_base: str, logs: Path) -> dict[str, object]:
    wait_clear()
    conversation = str(uuid4())
    log = logs / "normal-stop.log"
    process = start_uvicorn(18103, child_env(app_password, redis_password, java_base, 3), log, None)
    captured = {"body": b"", "error": ""}

    def reader() -> None:
        try:
            connection, response = stream_request(18103, conversation, 20)
            try:
                captured["body"] = read_available(response, 15)
            finally:
                connection.close()
        except Exception as exc:
            captured["error"] = exc.__class__.__name__

    try:
        if not wait_log(log, "Application startup complete.", process, 30):
            return {"started": False}
        thread = threading.Thread(target=reader)
        thread.start()
        if not wait_log(log, "day95 qa node holding", process, 10):
            thread.join(2)
            return {"holding": False}
        during = wait_sleep_rows()
        stop(process)
        thread.join(20)
        code = shadow_budget.await_exit(process, 45, "normal-stop")
        text = log.read_text(encoding="utf-8", errors="replace")
        names = event_names(captured["body"])
        return {
            "model_node_replaced": "day95 model node replaced" in text,
            "pg_sleep_during": any(row["pg_sleep"] for row in during),
            "activity_during": public_rows(during),
            "client_events": names,
            "run_completed": "run_completed" in names,
            "asgi_cancelled": "knowledge qa asgi task cancelled" in text,
            "node_before_shutdown": before(text, "day95 qa node finished", "开始执行 lifespan shutdown"),
            "worker_before_pool_close": before(text, "knowledge qa worker finished", "开始关闭基础设施"),
            "pools_after": wait_clear() == [],
            "process_exited": process_gone(process.pid),
            "exit_code": code,
            "os_pid": process.pid,
            "client_error": captured["error"],
        }
    finally:
        if process.poll() is None:
            process.kill()


def run_timeout(app_password: str, redis_password: str, java_base: str, logs: Path) -> dict[str, object]:
    wait_clear()
    conversation = str(uuid4())
    log = logs / "timeout.log"
    process = start_uvicorn(18104, child_env(app_password, redis_password, java_base, 6), log, 1)
    captured = {"body": b"", "error": ""}

    def reader() -> None:
        try:
            connection, response = stream_request(18104, conversation, 20)
            try:
                captured["body"] = read_available(response, 15)
            finally:
                connection.close()
        except Exception as exc:
            captured["error"] = exc.__class__.__name__

    try:
        if not wait_log(log, "Application startup complete.", process, 30):
            return {"started": False}
        thread = threading.Thread(target=reader)
        thread.start()
        if not wait_log(log, "day95 qa node holding", process, 10):
            thread.join(2)
            return {"holding": False}
        during = wait_sleep_rows()
        stop(process)
        thread.join(20)
        code = shadow_budget.await_exit(process, 45, "timeout-stop")
        text = log.read_text(encoding="utf-8", errors="replace")
        return {
            "model_node_replaced": "day95 model node replaced" in text,
            "pg_sleep_during": any(row["pg_sleep"] for row in during),
            "activity_during": public_rows(during),
            "asgi_cancelled": "knowledge qa asgi task cancelled" in text,
            "timeout_log": "timeout graceful shutdown exceeded" in text,
            "node_after_asgi_cancel": before(text, "knowledge qa asgi task cancelled", "day95 qa node finished"),
            "worker_after_node": last_before(text, "day95 qa node finished", "knowledge qa worker finished"),
            "pool_close_after_worker": before(text, "knowledge qa worker finished", "开始关闭基础设施"),
            "pool_close_refused": "拒绝关闭连接池" in text,
            "pool_closed_error": "PoolClosed" in text,
            "drain_observed": "knowledge qa drain observed" in text,
            "client_events": event_names(captured["body"]),
            "client_error": captured["error"],
            "client_saw_run_completed": b"event: run_completed" in captured["body"],
            "pools_after": wait_clear() == [],
            "process_exited": process_gone(process.pid),
            "exit_code": code,
            "os_pid": process.pid,
        }
    finally:
        if process.poll() is None:
            process.kill()


def main() -> None:
    identity = assert_shadow()
    redis_password = identity.pop("redis_password")
    before_counts = counts()
    production_before = production_snapshot()
    app_password = secrets.token_urlsafe(18)
    psql(f"ALTER ROLE agent_app PASSWORD '{app_password}'")
    logs = ROOT / "agent-python" / "tests" / "_day95_logs"
    if logs.exists():
        for child in logs.iterdir():
            child.unlink()
    logs.mkdir(exist_ok=True)
    server, java_base = start_stub()
    results: dict[str, object] = {
        "identity": identity,
        "model_node": "replaced_by_controlled_hold",
        "stop_signal": "CTRL_BREAK_EVENT",
        "before": before_counts,
        "production_before": production_before,
    }
    try:
        results["complete"] = run_complete(app_password, redis_password, java_base, logs)
        results["disconnect"] = run_disconnect(app_password, redis_password, java_base, logs)
        results["normal_stop"] = run_normal_stop(app_password, redis_password, java_base, logs)
        results["timeout_stop"] = run_timeout(app_password, redis_password, java_base, logs)
    finally:
        server.shutdown()
        after_counts = counts()
        production_after = production_snapshot()
        results["after"] = after_counts
        results["production_after"] = production_after
        results["memory_unchanged"] = (
            before_counts["memory_item"] == after_counts["memory_item"]
            and before_counts["memory_audit"] == after_counts["memory_audit"]
            and before_counts["schema_migrations"] == after_counts["schema_migrations"]
        )
        results["production_container_stable"] = shadow_budget.apply_production_observation(
            results, production_before, production_after
        )
        results["budget"] = shadow_budget.budget_record(
            shadow_budget.budget_for_env(child_env("x", "y", "http://127.0.0.1:9", 0))
        )
        results["shutdown_exits"] = shadow_budget.take_exits()
        text = scrub(json.dumps(results, ensure_ascii=False, indent=2), [app_password, redis_password])
        (ROOT / "database" / "postgres" / "migrations" / "authorization" / "day95_results.json").write_text(
            text,
            encoding="utf-8",
        )
    required = [
        results["complete"].get("run_completed") is True,
        results["complete"].get("entered_knowledge_qa") is True,
        results["complete"].get("model_node_replaced") is True,
        results["complete"].get("worker_before_pool_close") is True,
        results["complete"].get("asgi_cancelled") is False,
        results["complete"].get("pools_after") is True,
        results["complete"].get("process_exited") is True,
        results["disconnect"].get("http_disconnect") is True,
        results["disconnect"].get("drain_observed") is True,
        results["disconnect"].get("worker_finished_while_server_up") is True,
        results["disconnect"].get("asgi_cancelled_before_worker") is False,
        results["disconnect"].get("pg_sleep_during") is True,
        results["disconnect"].get("pg_sleep_after") is False,
        results["disconnect"].get("server_ready_after_disconnect") is True,
        results["disconnect"].get("client_events", [None])[0] == "run_started",
        results["disconnect"].get("client_saw_run_completed") is False,
        results["normal_stop"].get("run_completed") is True,
        results["normal_stop"].get("asgi_cancelled") is False,
        results["normal_stop"].get("node_before_shutdown") is True,
        results["normal_stop"].get("worker_before_pool_close") is True,
        results["normal_stop"].get("pg_sleep_during") is True,
        results["normal_stop"].get("pools_after") is True,
        results["normal_stop"].get("process_exited") is True,
        results["timeout_stop"].get("asgi_cancelled") is True,
        results["timeout_stop"].get("timeout_log") is True,
        results["timeout_stop"].get("node_after_asgi_cancel") is True,
        results["timeout_stop"].get("worker_after_node") is True,
        results["timeout_stop"].get("pool_close_after_worker") is True,
        results["timeout_stop"].get("pool_close_refused") is False,
        results["timeout_stop"].get("pool_closed_error") is False,
        results["timeout_stop"].get("drain_observed") is True,
        results["timeout_stop"].get("client_saw_run_completed") is False,
        results["timeout_stop"].get("pools_after") is True,
        results["timeout_stop"].get("process_exited") is True,
        results["memory_unchanged"] is True,
        results["production_container_stable"] is True,
        results["production_database_observation"] == "unknown",
        results["budget"]["worker_wait_source"] == "derived",
    ]
    if not all(required):
        print(json.dumps({key: results.get(key) for key in ("complete", "disconnect", "normal_stop", "timeout_stop")}, ensure_ascii=False, indent=2))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
