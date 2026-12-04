"""Day100: Knowledge QA grant-mode request path and shutdown drain.

Uses the shadow database, shadow Redis, a real Java grant-mode process, and a
real Python grant-mode process. Ticket redemption, GETDEL, the grant, the
graph, the checkpointer, and the pools are not mocked. The local model server
is reached through the project HTTP client. This runner does not migrate,
flush, or delete existing rows.
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from base64 import urlsafe_b64encode
from pathlib import Path

import run_day99_grant_loss as day99
import shadow_budget
from run_day95_shutdown import (
    DB,
    PORT,
    ROOT,
    activity,
    assert_shadow,
    counts,
    process_gone,
    production_snapshot,
    psql,
    scrub,
    start_uvicorn,
    stop,
)

JAVA_PORT = 18161
PROXY_PORT = 18162
MODEL_PORT = 18165
PYTHON_PORT = 18166
CAPTURE_PORT = 18167
TOKEN = "day100-internal-token"
LOGS = ROOT / "agent-python" / "tests" / "_day100_logs"
HANG_CHAT = threading.Event()
MARKERS = (
    "ticket redeem",
    "票据兑换",
    "模型 HTTP",
    "day100 pre-consume",
    "day95",
    "asgi task cancelled",
    "worker started",
    "worker finished",
    "开始等待知识问答",
    "工作线程已结束",
    "开始关闭基础设施",
    "拒绝关闭连接池",
    "基础设施关闭",
    "开始执行 lifespan",
    "memory recall",
    "node returned",
    "drain",
    "没有可取消",
    "已请求取消",
    "连接池未关闭",
    "memory authorization mode",
)


def b64(raw: bytes) -> bytes:
    return urlsafe_b64encode(raw).rstrip(b"=")


def jwt_for(secret: str, tenant: str, actor: str) -> str:
    header = b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    now = int(time.time())
    payload = b64(
        json.dumps(
            {"sub": actor, "tenantId": tenant, "iss": "enterprise-agent", "iat": now, "exp": now + 3600},
            separators=(",", ":"),
        ).encode()
    )
    signature = b64(hmac.new(secret.encode(), header + b"." + payload, hashlib.sha256).digest())
    return (header + b"." + payload + b"." + signature).decode()


def patch_day99_ports() -> None:
    day99.JAVA_PORT = JAVA_PORT
    day99.PROXY_PORT = PROXY_PORT
    day99.MODEL_PORT = MODEL_PORT
    day99.PYTHON_PORT = PYTHON_PORT
    day99.CAPTURE_PORT = CAPTURE_PORT
    day99.TOKEN = TOKEN


def port_busy(port: int) -> bool:
    probe = socket.socket()
    try:
        probe.bind(("127.0.0.1", port))
    except OSError:
        return True
    finally:
        probe.close()
    return False


def grant_state(request_id: str) -> dict[str, object]:
    view = day99.grant_view(request_id)
    if not view.get("present"):
        return view
    extra = psql(
        "select tenant_id::text || '|' || actor_id::text || '|' || status "
        f"from auth.authorization_request where request_id = '{request_id}'"
    )
    tenant, actor, status = extra.split("|")
    view["tenant_id"] = tenant
    view["actor_id"] = actor
    view["status"] = status
    return view


def session_settings() -> str:
    return psql("select current_setting('statement_timeout') || '|' || current_setting('idle_in_transaction_session_timeout') || '|' || current_setting('lock_timeout')")


def relevant_activity() -> list[dict[str, str]]:
    return [row for row in activity() if "build=day100" in row["application_name"]]


def matching_lines(path: Path) -> list[str]:
    if not path.exists():
        return []
    lines = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if any(marker in line for marker in MARKERS):
            lines.append(line[:400])
    return lines


def count_marker(path: Path, text: str) -> int:
    if not path.exists():
        return 0
    return path.read_text(encoding="utf-8", errors="replace").count(text)


def order_after(path: Path, first: str, second: str) -> bool | None:
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8", errors="replace")
    left = text.rfind(first)
    right = text.rfind(second)
    if left < 0 or right < 0:
        return None
    return right > left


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
            head, body = day99._read_message(client, 5)
            for line in head.split(b"\r\n"):
                if line.lower().startswith(b"x-knowledge-qa-ticket:"):
                    ticket = line.split(b":", 1)[1].strip().decode()
                    label = hashlib.sha256(ticket.encode()).hexdigest()[:12]
            with self.lock:
                mode = self.modes.get(label, "ok")
            upstream = socket.create_connection(("127.0.0.1", JAVA_PORT), 5)
            try:
                upstream.sendall(head + b"\r\n\r\n" + body)
                raw = day99._read_raw_response(upstream)
            finally:
                upstream.close()
            response_head, _, response_body = raw.partition(b"\r\n\r\n")
            with self.lock:
                self.events.append(
                    {
                        "label": label,
                        "mode": mode,
                        "status": day99._status(response_head),
                        "body_bytes": len(response_body),
                        "at": round(time.time(), 3),
                    }
                )
            if mode == "hang":
                time.sleep(25)
                return
            client.sendall(raw)
        except OSError:
            with self.lock:
                self.events.append({"label": label, "mode": mode, "error": "socket"})
        finally:
            try:
                client.close()
            except OSError:
                pass


def start_model() -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length else b""
            if self.path.endswith("/chat/completions") and HANG_CHAT.is_set():
                time.sleep(30)
                return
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


def issue(secret: str, capture: day99.Capture, conversation: str, tenant: str, actor: str) -> dict[str, object]:
    request_id = "day100" + secrets.token_hex(8)
    holder: dict[str, object] = {}

    def run() -> None:
        body = json.dumps({"conversationId": conversation, "question": "付款由谁审批？"}).encode()
        request = urllib.request.Request(
            f"http://127.0.0.1:{JAVA_PORT}/api/v1/agent/knowledge-qa/stream",
            data=body,
            headers={
                "Authorization": f"Bearer {jwt_for(secret, tenant, actor)}",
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

    worker = threading.Thread(target=run)
    worker.start()
    found = capture.wait_for(request_id, 30)
    if not found.get("ticket"):
        raise RuntimeError("ticket field missing request=" + request_id)
    found["worker"] = worker
    found["holder"] = holder
    found["request_id"] = request_id
    return found


def finish(capture: day99.Capture, opened: dict[str, object]) -> None:
    capture.release(str(opened["request_id"]))
    opened["worker"].join(30)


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
            while sum(len(chunk) for chunk in chunks) < 12000:
                try:
                    piece = response.read(800)
                except http.client.IncompleteRead as exc:
                    # 停机会把还没读完的流截断。保留已收到的部分，记录状态，不让线程带着异常退出。
                    chunks.append(exc.partial)
                    chunks.append(b"\n[stream cut: IncompleteRead]")
                    break
                if not piece:
                    break
                chunks.append(piece)
            text = b"".join(chunks).decode("utf-8", "replace")
            return response.status, text[:500]
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(300).decode("utf-8", "replace")
    except (TimeoutError, OSError) as exc:
        return 0, exc.__class__.__name__


def redeem_status(ticket: str) -> int:
    request = urllib.request.Request(
        f"http://127.0.0.1:{JAVA_PORT}/internal/v1/knowledge-qa/tickets/redeem",
        headers={"X-Agent-Token": TOKEN, "X-Knowledge-Qa-Ticket": ticket, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except (TimeoutError, OSError):
        return 0


def python_env(
    app_password: str,
    redis_password: str,
    *,
    java_timeout: str,
    chat_timeout: str,
    pre_consume: str,
    hold: str,
    join_seconds: str | None = None,
) -> dict[str, str]:
    """Environment for one Python process.

    Since Day104 the shutdown wait is not chosen here. It is left unset so the
    application derives it from the request budget (Day103). ``join_seconds`` is
    kept only so an explicit value can still be requested; it must pass the same
    validation as application startup, so a fixed 8 or 12 that Day103 refuses
    raises ``IncompatibleWait`` here instead of failing later inside uvicorn.
    """
    env = os.environ.copy()
    env.update(
        {
            "AGENT_DISABLE_DOTENV": "1",
            # 子进程日志按 UTF-8 写入，脚本按 UTF-8 读取并匹配中文标记，不依赖外层 shell 的代码页设置。
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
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
            "JAVA_TIMEOUT_SECONDS": java_timeout,
            "BUILD_VERSION": "day100",
            "MEMORY_AUTHORIZATION_MODE": "grant",
            "SILICONFLOW_API_KEY": "day100-local-key",
            "SILICONFLOW_BASE_URL": f"http://127.0.0.1:{MODEL_PORT}/v1",
            "EMBEDDING_TIMEOUT_SECONDS": "4",
            "CHAT_TIMEOUT_SECONDS": chat_timeout,
            "RERANKER_ENABLED": "false",
            "DAY95_QA_HOLD_SECONDS": hold,
            "DAY96_HOLD_MODE": "sleep",
            "DAY100_PRE_CONSUME_HOLD_SECONDS": pre_consume,
            "DAY94_DRAIN_PROBE": "0",
            "PYTHONUNBUFFERED": "1",
        }
    )
    if env["POSTGRES_PORT"] == "5432" or env["POSTGRES_DB"] == "enterprise" or env["REDIS_PORT"] == "6379":
        raise RuntimeError("python environment points at production")
    env.pop(shadow_budget.JOIN_KEY, None)  # 不继承外部环境里的固定等待值
    if join_seconds is not None:
        shadow_budget.explicit_worker_wait(env, float(join_seconds))
    else:
        shadow_budget.derive_worker_wait(env)
    return env


def wait_ready(process: subprocess.Popen[str], log: Path, timeout: float = 40) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if log.exists() and "Application startup complete" in log.read_text(encoding="utf-8", errors="replace"):
            return True
        if process.poll() is not None:
            return False
        time.sleep(0.2)
    return False


def wait_text(log: Path, text: str, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if log.exists() and text in log.read_text(encoding="utf-8", errors="replace"):
            return True
        time.sleep(0.05)
    return False


def drain(process: subprocess.Popen[str], timeout: float) -> dict[str, object]:
    started = time.time()
    stop(process)
    exited = wait_server_exit(process, started + timeout)
    ended = time.time()
    report = shutdown_report(process, started, ended, exited)
    info = RUNTIME.get(process.pid)
    if info is not None and isinstance(info.get("log"), Path):
        # 调用方马上读日志统计关闭顺序，先等最后一行落盘，最多 3 秒。耗时已经在上面取过。
        wait_text(info["log"], "Finished server process", 3)
    return {
        "returncode": process.poll(),
        "gone": exited,
        "pid": process.pid,
        "budget": report,
    }


def active_users() -> list[tuple[str, str]]:
    text = psql(
        "select u.id::text || '|' || u.tenant_id::text from business.app_user u "
        "join business.tenant t on t.id = u.tenant_id "
        "where u.status = 'active' and t.status = 'active' order by u.tenant_id, u.id"
    )
    rows = []
    for line in text.splitlines():
        if "|" not in line:
            continue
        actor, tenant = line.split("|", 1)
        rows.append((tenant, actor))
    return rows


def pick_tenants(rows: list[tuple[str, str]]) -> tuple[tuple[str, str], tuple[str, str] | None]:
    by_tenant: dict[str, str] = {}
    for tenant, actor in rows:
        by_tenant.setdefault(tenant, actor)
    tenants = list(by_tenant.items())
    if not tenants:
        raise RuntimeError("shadow has no active user")
    first = tenants[0]
    second = tenants[1] if len(tenants) > 1 else None
    return (first[0], first[1]), (None if second is None else (second[0], second[1]))


RUNTIME: dict[int, dict[str, object]] = {}


def scenario_process(name: str, env: dict[str, str]) -> tuple[subprocess.Popen[str], Path]:
    # 环境在这里已经是最终形态（调用方可能在 python_env 之后又改了超时），再按 Day103 规则校验一次。
    budget = shadow_budget.budget_for_env(env)
    log = LOGS / f"python-{name}.log"
    process = start_uvicorn(PYTHON_PORT, env, log, 1)
    if not wait_ready(process, log):
        raise RuntimeError(f"python {name} did not start")
    RUNTIME[process.pid] = {"name": name, "budget": budget, "log": log}
    return process, log


def server_pid(log: Path) -> int | None:
    """uvicorn's own pid. The venv launcher that Popen returns can exit before it."""
    if not log.exists():
        return None
    match = re.search(r"Started server process \[(\d+)\]", log.read_text(encoding="utf-8", errors="replace"))
    return int(match.group(1)) if match else None


def wait_server_exit(process: subprocess.Popen[str], deadline: float) -> bool:
    """Wait until the launcher and the real server process are both gone."""
    info = RUNTIME.get(process.pid)
    real = server_pid(info["log"]) if info is not None and isinstance(info.get("log"), Path) else None  # type: ignore[arg-type]
    while time.time() < deadline:
        launcher_done = process.poll() is not None or process_gone(process.pid)
        if launcher_done and (real is None or process_gone(real)):
            return True
        time.sleep(0.1)
    return False


def shutdown_report(process: subprocess.Popen[str], started: float, ended: float, exited: bool) -> dict[str, object]:
    """graph_wall, required_wait, worker_wait and the wait that actually happened."""
    info = RUNTIME.get(process.pid)
    if info is None:
        return {}
    log = info["log"]
    assert isinstance(log, Path)
    text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
    return shadow_budget.shutdown_report(
        info["budget"],  # type: ignore[arg-type]
        scenario=str(info["name"]),
        log_text=text,
        actual_seconds=ended - started,
        exited=exited,
    )


def run_directed_python() -> dict[str, object]:
    files = [
        "tests/test_ticket_http_budget.py",
        "tests/test_http_budget.py",
        "tests/test_internal_knowledge_qa.py",
        "tests/test_knowledge_qa_graph.py",
        "tests/test_knowledge_qa_sse.py",
        "tests/test_knowledge_qa_worker_lifecycle.py",
        "tests/test_knowledge_qa_checkpoint.py",
        "tests/test_fenced_saver.py",
        "tests/test_grant_consume_status.py",
        "tests/test_memory_authorization_mode.py",
        "tests/test_memory_recall.py",
        "tests/test_connection_identity.py",
        "tests/test_infrastructure.py",
        "tests/test_embeddings.py",
        "tests/test_rerank.py",
        "tests/test_knowledge_qa_recall_grant.py",
        "tests/test_memory_privacy.py",
    ]
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    completed = subprocess.run(
        [
            str(ROOT / "agent-python" / ".venv" / "Scripts" / "python.exe"),
            "-m",
            "pytest",
            *files,
            "-q",
            "--tb=line",
            "-k",
            "not test_agent_app_can_use_postgres_and_redis",
        ],
        cwd=str(ROOT / "agent-python"),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    tail = (completed.stdout or "")[-1500:] + (completed.stderr or "")[-800:]
    return {"returncode": completed.returncode, "tail": tail}


def run_directed_java(java_home: Path, maven: Path) -> dict[str, object]:
    env = os.environ.copy()
    env["JAVA_HOME"] = str(java_home)
    env["Path"] = str(java_home / "bin") + ";" + str(maven.parent) + ";" + env.get("Path", "")
    env["PYTHONIOENCODING"] = "utf-8"
    completed = subprocess.run(
        [
            str(maven),
            "-q",
            "-Dtest=InternalKnowledgeQaTicketControllerTest,KnowledgeQaTicketStoreTest,ActorTicketStoreTest",
            "test",
        ],
        cwd=str(ROOT / "backend-java"),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    tail = (completed.stdout or "")[-800:] + (completed.stderr or "")[-800:]
    return {"returncode": completed.returncode, "tail": tail}


def main() -> None:
    patch_day99_ports()
    for port in (JAVA_PORT, PROXY_PORT, MODEL_PORT, PYTHON_PORT, CAPTURE_PORT):
        if port_busy(port):
            raise RuntimeError(f"test port {port} is already in use")
    identity = assert_shadow()
    redis_password = identity.pop("redis_password")
    before = counts()
    production_before = production_snapshot()
    preserved = psql(
        "select count(*) from auth.authorization_request where status = 'issued' "
        "and request_id not like 'day100%' and created_at + interval '15 minutes' <= clock_timestamp()"
    )
    users = active_users()
    primary, secondary = pick_tenants(users)
    app_password = secrets.token_hex(18)
    business_password = secrets.token_hex(18)
    authorizer_password = secrets.token_hex(18)
    psql(f"ALTER ROLE agent_app PASSWORD '{app_password}'")
    psql(f"ALTER ROLE business_app PASSWORD '{business_password}'")
    psql(f"ALTER ROLE agent_authorizer PASSWORD '{authorizer_password}'")
    with day99.connect("agent_app", app_password) as connection:
        settings_row = connection.execute(
            "select current_setting('statement_timeout'), current_setting('idle_in_transaction_session_timeout'), current_setting('lock_timeout')"
        ).fetchone()
    results_settings = "|".join(str(item) for item in settings_row)
    names = ["a", "b", "c", "d", "e_ok", "e_slow", "f"]
    conversations = {name: str(__import__("uuid").uuid4()) for name in names}
    owners = {
        "a": primary,
        "b": primary,
        "c": primary,
        "d": primary,
        "e_ok": primary,
        "e_slow": secondary or primary,
        "f": primary,
    }
    for name, conversation in conversations.items():
        tenant, actor = owners[name]
        psql(
            "insert into business.agent_conversation (id, tenant_id, owner_user_id) "
            f"values ('{conversation}', '{tenant}', '{actor}')"
        )
    jwt_secret = secrets.token_hex(32)
    if LOGS.exists():
        for child in LOGS.iterdir():
            if child.is_file():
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
            "MINIO_ACCESS_KEY": "day100",
            "MINIO_SECRET_KEY": "day100",
            "SERVER_PORT": str(JAVA_PORT),
            "JAVA_HOME": str(day99.JAVA_HOME),
            "Path": str(day99.JAVA_HOME / "bin") + ";" + str(day99.MAVEN.parent) + ";" + java_env.get("Path", ""),
        }
    )
    if java_env["POSTGRES_PORT"] == "5432" or java_env["POSTGRES_DB"] == "enterprise" or java_env["REDIS_PORT"] == "6379":
        raise RuntimeError("java environment points at production")
    java_log = LOGS / "java.log"
    java = day99.start_java(java_env, java_log)
    capture = day99.Capture()
    proxy = Proxy()
    capture.start()
    proxy.start()
    start_model()
    client = day99.redis_client(redis_password)
    results: dict[str, object] = {
        "identity": identity,
        "users": [{"tenant": tenant, "actor": actor} for tenant, actor in users],
        "scenario_e_distinct_tenants": secondary is not None and secondary[0] != primary[0],
        "primary": {"tenant": primary[0], "actor": primary[1]},
        "secondary": None if secondary is None else {"tenant": secondary[0], "actor": secondary[1]},
        "statement_timeout_admin": session_settings(),
        "role_config": psql(
            "select rolname || '=' || coalesce(array_to_string(rolconfig, ','), '') "
            "from pg_roles where rolname in ('agent_app', 'business_app') order by rolname"
        ),
        "before": before,
        "preserved_past_issued": int(preserved),
        "conversations_inserted": len(conversations),
        "statement_timeout_agent_app": results_settings,
    }
    c_created = time.time()
    e_slow_created = time.time()
    python = None
    try:
        results["java_ready"] = day99.wait_java(java)
        java_text = java_log.read_text(encoding="utf-8", errors="replace") if java_log.exists() else ""
        results["java_no_migration"] = "未执行迁移" in java_text
        results["java_grant_mode"] = "memory authorization mode=grant" in java_text
        if not results["java_ready"]:
            raise RuntimeError("java did not become ready")

        # Scenario C starts the 15-minute clock.
        HANG_CHAT.clear()
        python, log = scenario_process(
            "c",
            python_env(
                app_password,
                redis_password,
                java_timeout="5",
                chat_timeout="4",
                pre_consume="8",
                hold="0",
            ),
        )
        results["python_grant_mode_c"] = "memory authorization mode=grant" in log.read_text(encoding="utf-8", errors="replace")
        opened = issue(jwt_secret, capture, conversations["c"], *owners["c"])
        proxy.remember(str(opened["ticket"]), "ok")
        holder: dict[str, object] = {}

        def run_c() -> None:
            holder["status"], holder["body"] = call_python(str(opened["ticket"]), conversations["c"], 20)

        caller_c = threading.Thread(target=run_c)
        caller_c.start()
        saw_hold = wait_text(log, "day100 pre-consume hold thread", 20)
        during = {
            "grant": grant_state(str(opened["request_id"])),
            "redis_gone": client.get(day99.ticket_key(str(opened["ticket"]))) is None,
            "activity": relevant_activity(),
            "counts": counts(),
        }
        stopped = drain(python, 20)
        caller_c.join(5)
        replay = redeem_status(str(opened["ticket"]))
        finish(capture, opened)
        opened["ticket"] = ""
        results["c"] = {
            "request_id": opened["request_id"],
            "saw_hold": saw_hold,
            "during": during,
            "http": holder,
            "stop": stopped,
            "after_grant": grant_state(str(opened["request_id"])),
            "replay_java": replay,
            "early_terminate": int(psql(f"select auth.terminate_issued_request('{opened['request_id']}', false)")),
            "close_after_workers": order_after(log, "知识问答工作线程已结束", "开始关闭基础设施"),
            "close_count": count_marker(log, "开始关闭基础设施"),
            "refuse_count": count_marker(log, "拒绝关闭连接池"),
            "lines": matching_lines(log),
        }
        c_created = float(during["grant"].get("created_epoch") or time.time())
        results["c_created_epoch"] = c_created
        python = None

        # Scenario A: complete request, then idle shutdown.
        HANG_CHAT.clear()
        counts_before_a = counts()
        python, log = scenario_process(
            "a",
            python_env(
                app_password,
                redis_password,
                java_timeout="5",
                chat_timeout="8",
                pre_consume="0",
                hold="0",
            ),
        )
        opened = issue(jwt_secret, capture, conversations["a"], *owners["a"])
        proxy.remember(str(opened["ticket"]), "ok")
        ticket_a = str(opened["ticket"])
        status_a, body_a = call_python(ticket_a, conversations["a"], 30)
        grant_a = grant_state(str(opened["request_id"]))
        replay_a = redeem_status(ticket_a)
        redis_gone_a = client.get(day99.ticket_key(ticket_a)) is None
        java_calls_a = proxy.calls(ticket_a)
        counts_after_a = counts()
        stopped = drain(python, 25)
        finish(capture, opened)
        opened["ticket"] = ""
        results["a"] = {
            "request_id": opened["request_id"],
            "http": status_a,
            "body_has_completed": "run_completed" in body_a,
            "body_has_failed": "run_failed" in body_a,
            "grant": grant_a,
            "replay_java": replay_a,
            "redis_gone": redis_gone_a,
            "java_calls": java_calls_a,
            "counts_before": counts_before_a,
            "counts_after_request": counts_after_a,
            "stop": stopped,
            "close_after_workers": order_after(log, "知识问答工作线程已结束", "开始关闭基础设施"),
            "close_count": count_marker(log, "开始关闭基础设施"),
            "workers_finished": count_marker(log, "knowledge qa worker finished"),
            "lines": matching_lines(log),
        }
        python = None

        # Scenario B: chat hangs, stop while blocked.
        HANG_CHAT.set()
        counts_before_b = counts()
        python, log = scenario_process(
            "b",
            python_env(
                app_password,
                redis_password,
                java_timeout="5",
                chat_timeout="3",
                pre_consume="0",
                hold="0",
            ),
        )
        opened = issue(jwt_secret, capture, conversations["b"], *owners["b"])
        proxy.remember(str(opened["ticket"]), "ok")
        holder = {}

        def run_b() -> None:
            holder["status"], holder["body"] = call_python(str(opened["ticket"]), conversations["b"], 20)

        caller_b = threading.Thread(target=run_b)
        caller_b.start()
        saw_embed = wait_text(log, "模型 HTTP 调用结束 path=/v1/embeddings", 20)
        during_b = {"grant": grant_state(str(opened["request_id"])), "activity": relevant_activity(), "counts": counts()}
        time.sleep(0.2)
        stopped = drain(python, 20)
        caller_b.join(5)
        finish(capture, opened)
        opened["ticket"] = ""
        results["b"] = {
            "request_id": opened["request_id"],
            "saw_embedding_end": saw_embed,
            "during": during_b,
            "http": holder,
            "stop": stopped,
            "after_grant": grant_state(str(opened["request_id"])),
            "counts_before": counts_before_b,
            "counts_after": counts(),
            "activity_after": relevant_activity(),
            "asgi_cancel": count_marker(log, "knowledge qa asgi task cancelled") > 0,
            "budget_reached": count_marker(log, "模型 HTTP 总时限到达") > 0,
            "budget_says_not_thread_end": "这不是工作线程结束" in log.read_text(encoding="utf-8", errors="replace"),
            "close_after_workers": order_after(log, "知识问答工作线程已结束", "开始关闭基础设施"),
            "close_count": count_marker(log, "开始关闭基础设施"),
            "lines": matching_lines(log),
        }
        python = None
        HANG_CHAT.clear()

        # Scenario D: consume, then hold inside the model node.
        counts_before_d = counts()
        python, log = scenario_process(
            "d",
            python_env(
                app_password,
                redis_password,
                java_timeout="5",
                chat_timeout="4",
                pre_consume="0",
                hold="6",
            ),
        )
        opened = issue(jwt_secret, capture, conversations["d"], *owners["d"])
        proxy.remember(str(opened["ticket"]), "ok")
        holder = {}

        def run_d() -> None:
            holder["status"], holder["body"] = call_python(str(opened["ticket"]), conversations["d"], 25)

        caller_d = threading.Thread(target=run_d)
        caller_d.start()
        saw_node = wait_text(log, "day95 qa node holding", 20)
        during_d = {"grant": grant_state(str(opened["request_id"])), "activity": relevant_activity(), "counts": counts()}
        time.sleep(0.3)
        stopped = drain(python, 25)
        caller_d.join(5)
        finish(capture, opened)
        opened["ticket"] = ""
        results["d"] = {
            "request_id": opened["request_id"],
            "saw_node_hold": saw_node,
            "during": during_d,
            "http": holder,
            "stop": stopped,
            "after_grant": grant_state(str(opened["request_id"])),
            "counts_before": counts_before_d,
            "counts_after": counts(),
            "activity_after": relevant_activity(),
            "close_after_workers": order_after(log, "知识问答工作线程已结束", "开始关闭基础设施"),
            "node_left_before_close": order_after(log, "day95 qa node leaving", "开始关闭基础设施"),
            "close_count": count_marker(log, "开始关闭基础设施"),
            "lines": matching_lines(log),
        }
        python = None

        # Scenario E: two tenants, one ticket response hangs.
        e_secondary = secondary or primary
        python, log = scenario_process(
            "e",
            python_env(
                app_password,
                redis_password,
                java_timeout="2.5",
                chat_timeout="8",
                pre_consume="0",
                hold="0",
            ),
        )
        opened_ok = issue(jwt_secret, capture, conversations["e_ok"], *owners["e_ok"])
        opened_slow = issue(jwt_secret, capture, conversations["e_slow"], *owners["e_slow"])
        proxy.remember(str(opened_ok["ticket"]), "ok")
        proxy.remember(str(opened_slow["ticket"]), "hang")
        both: dict[str, object] = {}

        def run_one(name: str, opened_one: dict[str, object], conversation: str) -> None:
            both[name] = call_python(str(opened_one["ticket"]), conversation, 30)

        threads = [
            threading.Thread(target=run_one, args=("ok", opened_ok, conversations["e_ok"])),
            threading.Thread(target=run_one, args=("slow", opened_slow, conversations["e_slow"])),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(25)
        during_e = {
            "activity": relevant_activity(),
            "ok_grant": grant_state(str(opened_ok["request_id"])),
            "slow_grant": grant_state(str(opened_slow["request_id"])),
            "counts": counts(),
        }
        stopped = drain(python, 25)
        finish(capture, opened_ok)
        finish(capture, opened_slow)
        results["e"] = {
            "distinct_tenant": owners["e_ok"][0] != owners["e_slow"][0],
            "ok_request": opened_ok["request_id"],
            "slow_request": opened_slow["request_id"],
            "ok_tenant": owners["e_ok"][0],
            "slow_tenant": owners["e_slow"][0],
            "http": {key: {"status": value[0], "completed": "run_completed" in value[1]} for key, value in both.items()},
            "during": during_e,
            "after_ok": grant_state(str(opened_ok["request_id"])),
            "after_slow": grant_state(str(opened_slow["request_id"])),
            "slow_redis_gone": client.get(day99.ticket_key(str(opened_slow["ticket"]))) is None,
            "ok_redis_gone": client.get(day99.ticket_key(str(opened_ok["ticket"]))) is None,
            "replay_slow": redeem_status(str(opened_slow["ticket"])),
            "stop": stopped,
            "close_after_workers": order_after(log, "知识问答工作线程已结束", "开始关闭基础设施"),
            "close_while_running_refused": count_marker(log, "拒绝关闭连接池"),
            "lines": matching_lines(log),
        }
        for opened_one in (opened_ok, opened_slow):
            opened_one["ticket"] = ""
        python = None
        e_slow_created = float(during_e["slow_grant"].get("created_epoch") or time.time())
        results["e_slow_created_epoch"] = e_slow_created

        # Scenario F: repeated stop while a node is still inside its wait.
        python, log = scenario_process(
            "f",
            python_env(
                app_password,
                redis_password,
                java_timeout="5",
                chat_timeout="4",
                pre_consume="0",
                hold="6",
            ),
        )
        opened = issue(jwt_secret, capture, conversations["f"], *owners["f"])
        proxy.remember(str(opened["ticket"]), "ok")
        holder = {}

        def run_f() -> None:
            holder["status"], holder["body"] = call_python(str(opened["ticket"]), conversations["f"], 25)

        caller_f = threading.Thread(target=run_f)
        caller_f.start()
        saw_node = wait_text(log, "day95 qa node holding", 20)
        first = time.time()
        stop(python)
        time.sleep(0.4)
        second_error = ""
        try:
            stop(python)
        except OSError as exc:
            second_error = exc.__class__.__name__
        exited_f = wait_server_exit(python, time.time() + 25)
        ended_f = time.time()
        wait_text(log, "Finished server process", 3)
        caller_f.join(5)
        finish(capture, opened)
        opened["ticket"] = ""
        text = log.read_text(encoding="utf-8", errors="replace")
        results["f"] = {
            "request_id": opened["request_id"],
            "saw_node_hold": saw_node,
            "second_signal_error": second_error,
            "stop": {"returncode": python.poll(), "gone": exited_f, "pid": python.pid},
            "grant": grant_state(str(opened["request_id"])),
            "close_count": count_marker(log, "开始关闭基础设施"),
            "refuse_count": count_marker(log, "拒绝关闭连接池"),
            "close_after_workers": order_after(log, "知识问答工作线程已结束", "开始关闭基础设施"),
            "close_after_node_leave": order_after(log, "day95 qa node leaving", "开始关闭基础设施"),
            "worker_finished_once_before_close": text.find("knowledge qa worker finished") < text.find("开始关闭基础设施")
            if "开始关闭基础设施" in text and "knowledge qa worker finished" in text
            else False,
            "elapsed_to_exit": round(ended_f - first, 3),
            "budget": shutdown_report(python, first, ended_f, exited_f),
            "activity_after": relevant_activity(),
            "lines": matching_lines(log),
        }
        python = None

        results["after_scenarios"] = counts()
        results["activity_after_scenarios"] = relevant_activity()
        results["preserved_still"] = int(
            psql(
                "select count(*) from auth.authorization_request where status = 'issued' "
                "and request_id not like 'day100%' and created_at + interval '15 minutes' <= clock_timestamp()"
            )
        )
    except Exception as exc:
        results["runner_error"] = exc.__class__.__name__ + ": " + str(exc)[:500]
    finally:
        if python is not None and python.poll() is None:
            try:
                stop(python)
            except OSError:
                pass
            deadline = time.time() + 20
            while time.time() < deadline and python.poll() is None and not process_gone(python.pid):
                time.sleep(0.2)
        capture.close()
        proxy.close()
        day99._stop_listener(JAVA_PORT)
        results["java_listener_cleared"] = not day99.java_answers()

    results["python_directed"] = run_directed_python()
    results["java_directed"] = run_directed_java(day99.JAVA_HOME, day99.MAVEN)

    def wait_and_terminate(request_id: str, created: float) -> dict[str, object]:
        """Record the 15-minute window with the database clock.

        A fresh issued grant is still inside auth.retry_window(). Terminating it
        must return 0 and leave it issued. This does not change the function.
        """
        inside = psql(
            "select (created_at + auth.retry_window() > clock_timestamp()) "
            f"from auth.authorization_request where request_id = '{request_id}'"
        ).strip().lower() in {"t", "true"}
        changed = int(psql(f"select auth.terminate_issued_request('{request_id}', false)"))
        return {
            "created_epoch": created,
            "inside_window": inside,
            "terminate_inside_window": changed,
            "after": grant_state(request_id),
            "waited_seconds": 0,
        }

    if isinstance(results.get("c"), dict) and results["c"].get("after_grant", {}).get("status") == "issued":
        results["c_lifecycle"] = wait_and_terminate(str(results["c"]["request_id"]), float(results.get("c_created_epoch", c_created)))
    else:
        results["c_lifecycle"] = {"skipped": True}
    slow_after = results.get("e", {}).get("after_slow", {}) if isinstance(results.get("e"), dict) else {}
    if isinstance(slow_after, dict) and slow_after.get("status") == "issued":
        results["e_slow_lifecycle"] = wait_and_terminate(
            str(results["e"]["slow_request"]), float(results.get("e_slow_created_epoch", e_slow_created))
        )
    else:
        results["e_slow_lifecycle"] = {"skipped": True, "status": slow_after.get("status") if isinstance(slow_after, dict) else None}
    issued_day100 = psql(
        "select coalesce(string_agg(request_id || ':' || status, ','), '') from auth.authorization_request where request_id like 'day100%'"
    )
    results["day100_requests"] = issued_day100
    results["preserved_after"] = int(
        psql(
            "select count(*) from auth.authorization_request where status = 'issued' "
            "and request_id not like 'day100%' and created_at + interval '15 minutes' <= clock_timestamp()"
        )
    )
    results["after"] = counts()
    results["production_after"] = production_snapshot()
    results["production_container_stable"] = shadow_budget.apply_production_observation(
        results, production_before, results["production_after"]
    )
    text = scrub(
        json.dumps(results, ensure_ascii=False, indent=2, default=str),
        [app_password, business_password, authorizer_password, redis_password, jwt_secret],
    )
    (LOGS / "day100_results.json").write_text(text, encoding="utf-8")
    (ROOT / "database" / "postgres" / "migrations" / "authorization" / "day100_results.json").write_text(text, encoding="utf-8")
    print(json.dumps({key: results[key] for key in ("java_ready", "java_grant_mode", "production_container_stable", "production_database_observation", "preserved_after", "after")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
