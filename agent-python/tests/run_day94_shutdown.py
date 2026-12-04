"""Start the real Uvicorn application against the day83 shadow and stop it.

Windows delivers CTRL_BREAK_EVENT to a new process group. That is the signal
Uvicorn 0.54 handles as SIGBREAK. os.kill(SIGTERM) on Windows terminates the
process and is not used. This runner does not apply migrations or write memory.
"""

from __future__ import annotations

import json
import os
import secrets
import signal
import subprocess
import sys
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
TOKEN = "day94-internal-token"


def psql(sql: str) -> str:
    completed = subprocess.run(
        ["docker", "exec", "-i", CONTAINER, "psql", "-U", "day83_admin", "-d", DB, "-v", "ON_ERROR_STOP=1", "-tA"],
        input=sql,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip().splitlines()[-1:] or ["shadow admin query failed"]
        raise RuntimeError(detail[0][:240])
    return completed.stdout.strip()


def assert_shadow() -> dict[str, str]:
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
    memory, audit, versions = psql(
        "select (select count(*) from agent.memory_item), "
        "(select count(*) from agent.memory_audit), "
        "(select count(*) from agent.schema_migrations)"
    ).split("|")
    return {"memory_item": int(memory), "memory_audit": int(audit), "schema_migrations": int(versions)}


def activity() -> list[dict[str, str]]:
    text = psql(
        "select pid::text || '|' || usename || '|' || datname || '|' || application_name "
        "from pg_stat_activity where application_name like 'ea.py;%' order by application_name, pid"
    )
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        pid, user, database, name = line.split("|", 3)
        rows.append({"pid": pid, "usename": user, "datname": database, "application_name": name})
    return rows


def production_snapshot() -> dict[str, object]:
    """Container identity only. The production database is not opened."""
    return shadow_budget.production_container_observation()


def child_env(app_password: str, redis_password: str, *, probe: bool, java_base: str) -> dict[str, str]:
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
            "BUILD_VERSION": "day94",
            "MEMORY_AUTHORIZATION_MODE": "legacy",
            "SILICONFLOW_API_KEY": "",
            "PYTHONUNBUFFERED": "1",
            "DAY94_DRAIN_PROBE": "1" if probe else "0",
            "EMBEDDING_TIMEOUT_SECONDS": "1",
            "CHAT_TIMEOUT_SECONDS": "1",
            "RERANKER_ENABLED": "false",
        }
    )
    shadow_budget.finalize_env(env)
    return env


def start_uvicorn(port: int, env: dict[str, str], log_path: Path, graceful: int | None) -> subprocess.Popen[str]:
    command = [
        str(PYTHON),
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--workers",
        "1",
    ]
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
        time.sleep(0.1)
    return False


def http_json(port: int, path: str, method: str = "GET", body: dict | None = None, timeout: float = 5) -> tuple[int, str]:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method)
    request.add_header("X-Agent-Token", TOKEN)
    if body is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode(errors="replace")[:500]
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode(errors="replace")[:500]
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
        return 0, exc.__class__.__name__


def stop(process: subprocess.Popen[str]) -> None:
    os.kill(process.pid, signal.CTRL_BREAK_EVENT)


def process_gone(pid: int) -> bool:
    completed = subprocess.run(
        ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
        capture_output=True,
        text=True,
    )
    return str(pid) not in completed.stdout


def scrub(text: str, secrets_to_hide: list[str]) -> str:
    cleaned = text
    for secret in secrets_to_hide:
        if secret:
            cleaned = cleaned.replace(secret, "***")
    return cleaned


def relevant(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    return [row for row in rows if "build=day94" in row["application_name"]]


def wait_clear(timeout: float = 10) -> list[dict[str, str]]:
    deadline = time.time() + timeout
    rows = relevant(activity())
    while rows and time.time() < deadline:
        time.sleep(0.2)
        rows = relevant(activity())
    return rows


def main() -> None:
    identity = assert_shadow()
    redis_password = identity.pop("redis_password")
    before = counts()
    production_before = production_snapshot()
    app_password = secrets.token_urlsafe(18)
    psql(f"ALTER ROLE agent_app PASSWORD '{app_password}'")
    logs = ROOT / "agent-python" / "tests" / "_day94_logs"
    if logs.exists():
        for child in logs.iterdir():
            child.unlink()
    logs.mkdir(exist_ok=True)
    results: dict[str, object] = {"identity": identity, "before": before, "production_before": production_before}
    secrets_to_hide = [app_password, redis_password]
    try:
        results["normal"] = run_normal(app_password, redis_password, logs)
        results["inflight_http"] = run_inflight(app_password, redis_password, logs, graceful=None, seconds=4, name="http")
        results["graceful_timeout"] = run_inflight(app_password, redis_password, logs, graceful=1, seconds=8, name="timeout")
        results["sse"] = run_sse(app_password, redis_password, logs)
        results["real_qa"] = run_real_qa(app_password, redis_password, logs)
        results["two_processes"] = run_two(app_password, redis_password, logs)
    finally:
        after = counts()
        production_after = production_snapshot()
        results["after"] = after
        results["production_after"] = production_after
        results["memory_unchanged"] = before == after
        results["production_container_stable"] = shadow_budget.apply_production_observation(
            results, production_before, production_after
        )
        results["budget"] = shadow_budget.budget_record(
            shadow_budget.budget_for_env(child_env(app_password, redis_password, probe=False, java_base="http://127.0.0.1:9"))
        )
        results["shutdown_exits"] = shadow_budget.take_exits()
        text = scrub(json.dumps(results, ensure_ascii=False, indent=2), secrets_to_hide)
        (ROOT / "database" / "postgres" / "migrations" / "authorization" / "day94_results.json").write_text(
            text, encoding="utf-8"
        )
    required = [
        results["normal"]["ready"] is True,
        results["normal"]["startup_log"] is True,
        results["normal"]["shutdown_log"] is True,
        results["normal"]["pools_before"] is True,
        results["normal"]["pools_after"] is True,
        results["normal"]["process_exited"] is True,
        results["inflight_http"]["request_finished"] is True,
        results["inflight_http"]["shutdown_after_request"] is True,
        results["inflight_http"]["pools_after"] is True,
        results["inflight_http"]["process_exited"] is True,
        results["graceful_timeout"]["request_finished"] is False,
        results["graceful_timeout"]["timeout_log"] is True,
        results["graceful_timeout"]["pools_after"] is True,
        results["graceful_timeout"]["process_exited"] is True,
        results["sse"]["saw_start"] is True,
        results["sse"]["pools_after"] is True,
        results["sse"]["process_exited"] is True,
        results["two_processes"]["stopped_gone"] is True,
        results["two_processes"]["other_remained"] is True,
        results["two_processes"]["other_ready"] is True,
        results["memory_unchanged"] is True,
        results["production_container_stable"] is True,
        results["production_database_observation"] == "unknown",
        results["budget"]["worker_wait_source"] == "derived",
    ]
    if not all(required):
        raise SystemExit(1)


def run_normal(app_password: str, redis_password: str, logs: Path) -> dict[str, object]:
    wait_clear()
    log = logs / "normal.log"
    process = start_uvicorn(18094, child_env(app_password, redis_password, probe=False, java_base="http://127.0.0.1:9"), log, None)
    try:
        started = wait_log(log, "Application startup complete.", process, 30)
        status, _body = http_json(18094, "/api/v1/ready")
        rows = relevant(activity())
        names = {row["application_name"] for row in rows}
        stop(process)
        code = shadow_budget.await_exit(process, 45, "normal")
        gone = process_gone(process.pid)
        text = log.read_text(encoding="utf-8", errors="replace")
        return {
            "ready": status == 200,
            "startup_log": started and "Application startup complete." in text,
            "shutdown_log": "Application shutdown complete." in text and "开始执行 lifespan shutdown" in text and "基础设施关闭调用已结束" in text,
            "pools_before": any(name.endswith("pool=agent") for name in names) and any(name.endswith("pool=checkpoint") for name in names),
            "activity_before": rows,
            "pools_after": wait_clear() == [],
            "process_exited": gone and code is not None,
            "exit_code": code,
            "os_pid": process.pid,
        }
    finally:
        if process.poll() is None:
            process.kill()


def run_inflight(app_password: str, redis_password: str, logs: Path, graceful: int | None, seconds: float, name: str) -> dict[str, object]:
    wait_clear()
    log = logs / f"{name}.log"
    process = start_uvicorn(
        18095,
        child_env(app_password, redis_password, probe=True, java_base="http://127.0.0.1:9"),
        log,
        graceful,
    )
    outcome: dict[str, object] = {"status": 0, "body": ""}

    def call() -> None:
        outcome["status"], outcome["body"] = http_json(18095, f"/internal/v1/day94/hold?seconds={seconds}", "POST", timeout=seconds + 15)

    try:
        if not wait_log(log, "Application startup complete.", process, 30):
            return {"request_finished": False, "shutdown_after_request": False, "pools_after": False, "process_exited": False, "timeout_log": False, "startup_failed": True}
        worker = threading.Thread(target=call)
        worker.start()
        if not wait_log(log, "day94 hold started", process, 10):
            worker.join(timeout=2)
            return {"request_finished": False, "shutdown_after_request": False, "pools_after": False, "process_exited": False, "timeout_log": False, "hold_started": False}
        stop(process)
        worker.join(timeout=seconds + 15)
        code = shadow_budget.await_exit(process, 45, f"hold-{seconds}")
        text = log.read_text(encoding="utf-8", errors="replace")
        finished_at = text.find("day94 hold finished")
        shutdown_at = text.find("开始执行 lifespan shutdown")
        return {
            "request_finished": outcome["status"] == 200 and "finished" in str(outcome["body"]),
            "client_status": outcome["status"],
            "shutdown_after_request": finished_at != -1 and shutdown_at != -1 and finished_at < shutdown_at,
            "timeout_log": "timeout graceful shutdown exceeded" in text,
            "pools_after": wait_clear() == [],
            "process_exited": process_gone(process.pid),
            "exit_code": code,
            "os_pid": process.pid,
        }
    finally:
        if process.poll() is None:
            process.kill()


def run_sse(app_password: str, redis_password: str, logs: Path) -> dict[str, object]:
    wait_clear()
    log = logs / "sse.log"
    process = start_uvicorn(
        18096,
        child_env(app_password, redis_password, probe=True, java_base="http://127.0.0.1:9"),
        log,
        None,
    )
    seen = {"start": False, "error": ""}

    def read_stream() -> None:
        request = urllib.request.Request("http://127.0.0.1:18096/internal/v1/day94/stream?seconds=6")
        request.add_header("X-Agent-Token", TOKEN)
        request.add_header("Accept", "text/event-stream")
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                chunk = response.read(64)
                seen["start"] = b"event: start" in chunk
                response.read()
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            seen["error"] = exc.__class__.__name__

    try:
        if not wait_log(log, "Application startup complete.", process, 30):
            return {"saw_start": False, "pools_after": False, "process_exited": False}
        worker = threading.Thread(target=read_stream)
        worker.start()
        started = wait_log(log, "day94 sse started", process, 10)
        stop(process)
        worker.join(timeout=20)
        code = shadow_budget.await_exit(process, 45, "sse")
        text = log.read_text(encoding="utf-8", errors="replace")
        return {
            "saw_start": seen["start"] and started,
            "client_error": seen["error"],
            "shutdown_log": "Application shutdown complete." in text,
            "pools_after": wait_clear() == [],
            "process_exited": process_gone(process.pid),
            "exit_code": code,
            "completed_before_shutdown": text.find("day94 sse finished") != -1 and text.find("day94 sse finished") < text.find("开始执行 lifespan shutdown"),
        }
    finally:
        if process.poll() is None:
            process.kill()


def run_real_qa(app_password: str, redis_password: str, logs: Path) -> dict[str, object]:
    wait_clear()
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path != "/internal/v1/knowledge-qa/tickets/redeem":
                self.send_response(404)
                self.end_headers()
                return
            payload = {
                "code": 0,
                "message": "ok",
                "data": {
                    "tenantId": "00000000-0000-4000-8000-00000000e094",
                    "actorId": "00000000-0000-4000-8000-00000000a094",
                    "conversationId": "00000000-0000-4000-8000-00000000c094",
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

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    java_base = f"http://127.0.0.1:{server.server_address[1]}"
    log = logs / "qa.log"
    process = start_uvicorn(18097, child_env(app_password, redis_password, probe=False, java_base=java_base), log, None)
    try:
        if not wait_log(log, "Application startup complete.", process, 30):
            return {"started": False}
        started = time.monotonic()
        status, body = http_json(
            18097,
            "/internal/v1/knowledge-qa/stream",
            "POST",
            {
                "conversation_id": "00000000-0000-4000-8000-00000000c094",
                "question": "付款由谁审批？",
                "knowledge_qa_ticket": "day94" + uuid4().hex,
            },
            timeout=20,
        )
        elapsed = round(time.monotonic() - started, 3)
        return {"started": True, "status": status, "elapsed_seconds": elapsed, "body_prefix": body[:180], "held_open": elapsed >= 2}
    finally:
        if process.poll() is None:
            process.kill()
            shadow_budget.await_exit(process, 10, "real-qa-kill")
        server.shutdown()


def run_two(app_password: str, redis_password: str, logs: Path) -> dict[str, object]:
    wait_clear()
    env = child_env(app_password, redis_password, probe=False, java_base="http://127.0.0.1:9")
    first = start_uvicorn(18098, env, logs / "two-a.log", None)
    second = start_uvicorn(18099, env, logs / "two-b.log", None)
    try:
        if not wait_log(logs / "two-a.log", "Application startup complete.", first, 30):
            return {"stopped_gone": False, "other_remained": False, "other_ready": False}
        if not wait_log(logs / "two-b.log", "Application startup complete.", second, 30):
            return {"stopped_gone": False, "other_remained": False, "other_ready": False}
        rows = relevant(activity())
        instances = {row["application_name"].split(";id=", 1)[1].split(";", 1)[0] for row in rows}
        stop(first)
        shadow_budget.await_exit(first, 45, "two-first")
        remaining = relevant(activity())
        remaining_instances = {row["application_name"].split(";id=", 1)[1].split(";", 1)[0] for row in remaining}
        status, _body = http_json(18099, "/api/v1/ready")
        return {
            "instances_before": sorted(instances),
            "stopped_gone": process_gone(first.pid) and len(remaining_instances) == 1,
            "other_remained": len(remaining) >= 2 and all(row["datname"] == DB for row in remaining),
            "other_ready": status == 200,
            "remaining": remaining,
        }
    finally:
        for process in (first, second):
            if process.poll() is None:
                stop(process)
                try:
                    shadow_budget.await_exit(process, 45, "two-remaining")
                except subprocess.TimeoutExpired:
                    process.kill()


if __name__ == "__main__":
    main()
