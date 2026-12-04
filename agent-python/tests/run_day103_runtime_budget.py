"""Day103: Knowledge QA runtime budget against the shutdown wait, in the shadow stack.

Shadow PostgreSQL, shadow Redis, a real Java grant-mode process, and a real
Python process per scenario. The model server is local and scripted. This
runner does not migrate, flush, or delete rows, and never reads the production
.env or opens a production connection.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import secrets
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import shadow_budget
import run_day100_shutdown as day100
import run_day99_grant_loss as day99
from run_day95_shutdown import DB, PORT, PYTHON, ROOT, counts, process_gone, production_snapshot, psql, scrub, stop

day100.JAVA_PORT = 18191
day100.PROXY_PORT = 18192
day100.MODEL_PORT = 18195
day100.PYTHON_PORT = 18196
day100.CAPTURE_PORT = 18197
day100.LOGS = ROOT / "agent-python" / "tests" / "_day103_logs"
LOGS = day100.LOGS
EMBEDDING = "Qwen/Qwen3-Embedding-0.6B"
QUESTION = "付款由谁审批？"


class Model(ThreadingHTTPServer):
    """Scripted model server. Rules are matched by endpoint and an optional marker in the body."""

    daemon_threads = True

    def __init__(self) -> None:
        self.rules: list[dict[str, object]] = []
        self.records: list[dict[str, object]] = []
        self.guard = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args: object) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length) if length else b""
                endpoint = "chat" if self.path.endswith("/chat/completions") else self.path.rsplit("/", 1)[-1]
                text = raw.decode("utf-8", "replace")
                rule = outer.match(endpoint, text)
                record = {"endpoint": endpoint, "start": time.time(), "rule": dict(rule) if rule else None}
                with outer.guard:
                    outer.records.append(record)
                if rule and rule.get("hang"):
                    time.sleep(float(rule["hang"]))
                    record["end"] = time.time()
                    record["aborted"] = True
                    return
                if rule and rule.get("delay"):
                    time.sleep(float(rule["delay"]))
                status = int(rule["status"]) if rule and rule.get("status") else 200
                try:
                    body = json.loads(raw or b"{}")
                except json.JSONDecodeError:
                    body = {}
                if status != 200:
                    encoded = b"{}"
                elif endpoint == "embeddings":
                    encoded = json.dumps(
                        {"model": body.get("model", EMBEDDING), "data": [{"index": 0, "embedding": [0.01] * 1024}]}
                    ).encode()
                elif endpoint == "rerank":
                    count = len(body.get("documents", []))
                    encoded = json.dumps(
                        {"results": [{"index": i, "relevance_score": 1.0 - i * 0.01} for i in range(count)]}
                    ).encode()
                else:
                    encoded = json.dumps(
                        {"model": body.get("model", "x"), "choices": [{"message": {"content": "ok"}}]}
                    ).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(encoded)))
                    self.end_headers()
                    self.wfile.write(encoded)
                    record["aborted"] = False
                except OSError:
                    record["aborted"] = True
                record["end"] = time.time()

        super().__init__(("127.0.0.1", day100.MODEL_PORT), Handler)

    def match(self, endpoint: str, text: str) -> dict[str, object] | None:
        with self.guard:
            for rule in self.rules:
                if rule["endpoint"] != endpoint:
                    continue
                marker = rule.get("marker")
                if marker and marker not in text:
                    continue
                return rule
        return None

    def script(self, endpoint: str, *, marker: str | None = None, **options: object) -> None:
        with self.guard:
            self.rules.append({"endpoint": endpoint, "marker": marker, **options})

    def reset(self) -> None:
        with self.guard:
            self.rules.clear()
            self.records.clear()

    def snapshot(self) -> list[dict[str, object]]:
        with self.guard:
            rows = [dict(item) for item in self.records]
        base = rows[0]["start"] if rows else 0
        return [
            {
                "endpoint": row["endpoint"],
                "start_s": round(float(row["start"]) - float(base), 3),
                "elapsed_s": None if "end" not in row else round(float(row["end"]) - float(row["start"]), 3),
                "aborted": row.get("aborted"),
                "rule": row["rule"],
            }
            for row in rows
        ]


def activity() -> list[str]:
    text = psql(
        "select pid::text || '|' || coalesce(state, '') || '|' || coalesce(xact_start::text, '') || '|' || "
        "coalesce(query_start::text, '') || '|' || left(regexp_replace(coalesce(query, ''), '\\s+', ' ', 'g'), 160) "
        "from pg_stat_activity where datname = 'day83_auth_shadow' and application_name like '%build=day103%' "
        "order by pid"
    )
    return [line for line in text.splitlines() if line.strip()]


def wait_activity(fragment: str, timeout: float) -> list[str]:
    deadline = time.time() + timeout
    rows: list[str] = []
    while time.time() < deadline:
        rows = activity()
        if any(fragment in row for row in rows):
            return rows
        time.sleep(0.05)
    return rows


def env_for(app_password: str, redis_password: str, **o: str) -> dict[str, str]:
    env = day100.python_env(
        app_password,
        redis_password,
        java_timeout=o.get("java_timeout", "5"),
        chat_timeout=o.get("chat", "60"),
        pre_consume="0",
        hold="0",
    )
    env.update(
        {
            "BUILD_VERSION": "day103",
            "EMBEDDING_TIMEOUT_SECONDS": o.get("embedding", "30"),
            "POSTGRES_STATEMENT_TIMEOUT_MS": o.get("statement", "10000"),
            "POSTGRES_LOCK_TIMEOUT_MS": o.get("lock", "3000"),
            "POSTGRES_IDLE_IN_TRANSACTION_TIMEOUT_MS": "10000",
            "POSTGRES_REQUEST_BUDGET_MS": o.get("request_budget", "10000"),
            "DAY101_SQL_PROBE": "0",
            "DAY101_RETRIEVAL_SLEEP_SECONDS": o.get("retrieval", "0"),
        }
    )
    if "join" in o:
        env["KNOWLEDGE_QA_WORKER_JOIN_SECONDS"] = o["join"]
    if "wall" in o:
        env["DAY103_RUNTIME_PROBE"] = "1"
        env["DAY103_GRAPH_WALL_MS"] = o["wall"]
    if o.get("rerank") == "on":
        env["RERANKER_ENABLED"] = "true"
        env["RERANKER_BASE_URL"] = f"http://127.0.0.1:{day100.MODEL_PORT}/v1"
        env["RERANKER_TIMEOUT_SECONDS"] = o.get("rerank_timeout", "30")
        env["RAG_RETRIEVAL_STRATEGY"] = "hybrid_rerank"
        env["RAG_RERANKER_FAILURE_POLICY"] = o.get("policy", "strict")
    return env


def issue(secret: str, capture: day99.Capture, conversation: str, tenant: str, actor: str) -> dict[str, object]:
    request_id = "day103" + secrets.token_hex(8)
    holder: dict[str, object] = {}

    def run() -> None:
        body = json.dumps({"conversationId": conversation, "question": QUESTION}).encode()
        request = urllib.request.Request(
            f"http://127.0.0.1:{day100.JAVA_PORT}/api/v1/agent/knowledge-qa/stream",
            data=body,
            headers={
                "Authorization": "Bearer " + day100.jwt_for(secret, tenant, actor),
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
                "X-Request-ID": request_id,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=220) as response:
                holder["java_status"] = response.status
        except Exception as exc:
            holder["java_status"] = exc.__class__.__name__

    worker = threading.Thread(target=run)
    worker.start()
    found = capture.wait_for(request_id, 30)
    if not found.get("ticket"):
        raise RuntimeError("ticket field missing")
    found["worker"] = worker
    found["holder"] = holder
    found["request_id"] = request_id
    return found


def call_python(ticket: str, conversation: str, question: str, timeout: float) -> dict[str, object]:
    body = json.dumps({"conversation_id": conversation, "question": question, "knowledge_qa_ticket": ticket}).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{day100.PYTHON_PORT}/internal/v1/knowledge-qa/stream",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "X-Agent-Token": day100.TOKEN,
            "X-Request-ID": conversation[:8],
        },
        method="POST",
    )
    started = time.time()
    out: dict[str, object] = {"started": started}
    chunks: list[bytes] = []
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            out["status"] = response.status
            while True:
                piece = response.read(2000)
                if not piece:
                    break
                chunks.append(piece)
            text = b"".join(chunks).decode("utf-8", "replace")
            out["body"] = text[-700:]
    except urllib.error.HTTPError as exc:
        out["status"] = exc.code
        out["body"] = exc.read(300).decode("utf-8", "replace")
    except (TimeoutError, OSError, http.client.HTTPException) as exc:
        out["status"] = out.get("status", 0)
        out["body"] = b"".join(chunks).decode("utf-8", "replace")[-700:] + "|" + exc.__class__.__name__
        out["stream_cut"] = True
    out["elapsed_s"] = round(time.time() - started, 3)
    text = str(out.get("body", ""))
    out["completed"] = "completed" in text
    out["runtime_deadline_exceeded"] = "runtime_deadline_exceeded" in text
    out["error_code"] = (re.findall(r'"error_code":\s*"([a-z_]+)"|"code":\s*"([a-z_]+)"', text) or [None])[-1]
    return out


DOCUMENT_2 = "00000000-0000-4000-8000-00000000d103"
CHUNK_2 = "00000000-0000-4000-8000-00000000c103"


def ensure_secondary_passage(tenant: str) -> None:
    """Give the second tenant its own passage so both tenants in J reach the chat call. Insert only."""
    vector = "[" + ",".join(["0.01"] * 1024) + "]"
    psql(
        "insert into agent.knowledge_document "
        "(id, tenant_id, document_name, file_type, file_checksum, status, total_chunks) "
        f"values ('{DOCUMENT_2}', '{tenant}', 'day103 second tenant', 'pdf', "
        "'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb', 'ready', 1) "
        "on conflict (id) do nothing"
    )
    psql(
        "insert into agent.knowledge_chunk "
        "(id, tenant_id, document_id, chunk_index, content, char_count, metadata, embedding, embedding_model, embedded_at) "
        f"values ('{CHUNK_2}', '{tenant}', '{DOCUMENT_2}', 0, '付款由财务负责人审批。', "
        "char_length('付款由财务负责人审批。'), '{}'::jsonb, "
        f"'{vector}'::public.vector, 'Qwen/Qwen3-Embedding-0.6B', now()) "
        "on conflict (id) do nothing"
    )


def log_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""


MARKERS = (
    "knowledge qa runtime budget",
    "db budget open",
    "db budget close",
    "db budget sql start",
    "db budget sql end",
    "run deadline refused",
    "模型 HTTP",
    "票据兑换 HTTP",
    "ticket redeem",
    "worker started",
    "worker finished",
    "node returned",
    "checkpoint write stopped",
    "开始等待知识问答",
    "工作线程已结束",
    "等待超时",
    "开始关闭基础设施",
    "基础设施关闭",
    "拒绝关闭连接池",
    "drain",
    "已请求取消",
)


def interesting(path: Path, limit: int = 60) -> list[str]:
    kept = [line[:330] for line in log_text(path).splitlines() if any(m in line for m in MARKERS)]
    return kept if len(kept) <= limit else kept[: limit // 2] + ["..."] + kept[-limit // 2 :]


def stamp(line: str) -> float | None:
    found = re.match(r"(\d{4}-\d\d-\d\d) (\d\d):(\d\d):(\d\d),(\d{3})", line)
    if not found:
        return None
    return int(found.group(2)) * 3600 + int(found.group(3)) * 60 + int(found.group(4)) + int(found.group(5)) / 1000


def first_stamp(path: Path, marker: str) -> float | None:
    for line in log_text(path).splitlines():
        if marker in line:
            return stamp(line)
    return None


def last_stamp(path: Path, marker: str) -> float | None:
    found = None
    for line in log_text(path).splitlines():
        if marker in line:
            found = stamp(line)
    return found


def gap(path: Path, first: str, second: str) -> float | None:
    left, right = last_stamp(path, first), last_stamp(path, second)
    if left is None or right is None:
        return None
    return round(right - left, 3)


def tally(path: Path) -> dict[str, object]:
    text = log_text(path)
    started = text.count("knowledge qa worker started")
    ticket = text.count("knowledge qa ticket redeem started")
    sql_starts = re.findall(r"db budget sql start .*?phase=(\w+) .*?wall_left_ms=(\S+)", text)
    return {
        "ticket_workers": ticket,
        "sse_workers": started - ticket,
        "worker_started": started,
        "worker_finished": text.count("knowledge qa worker finished"),
        "node_threads": text.count("knowledge qa node returned thread="),
        "watchers_created": text.count("模型 HTTP 调用开始") + text.count("票据兑换 HTTP 调用结束"),
        "watchers_fired": text.count("模型 HTTP 总时限到达") + text.count("票据兑换 HTTP 总时限到达"),
        "model_http_calls": text.count("模型 HTTP 调用开始"),
        "sql_statements": len(sql_starts),
        "sql_min_wall_left_ms": min((int(w) for _p, w in sql_starts if w.isdigit()), default=None),
        "deadline_refusals": re.findall(r"run deadline refused what=(\w+)", text),
        "infra_close_count": text.count("开始关闭基础设施"),
        "pool_refused_close": text.count("拒绝关闭连接池"),
        "budget_line": next((line[line.index("knowledge qa runtime budget"):][:330] for line in text.splitlines() if "knowledge qa runtime budget" in line), None),
        "wait_line": next((line[line.index("开始等待"):][:200] for line in text.splitlines() if "开始等待知识问答" in line), None),
    }


def settle(process: subprocess.Popen[str], timeout: float = 20) -> dict[str, object]:
    """Stop with Ctrl+Break and time how long the process takes to go."""
    began = time.time()
    stop(process)
    while time.time() - began < timeout:
        if process.poll() is not None or process_gone(process.pid):
            break
        time.sleep(0.1)
    return {
        "returncode": process.poll(),
        "gone": process_gone(process.pid),
        "stop_to_exit_s": round(time.time() - began, 2),
        "pid": process.pid,
    }


def python_start(name: str, env: dict[str, str]) -> tuple[subprocess.Popen[str], Path]:
    return day100.scenario_process(name, env)


def refuse_start(name: str, env: dict[str, str]) -> dict[str, object]:
    """Start Uvicorn and show it exits before serving."""
    log = LOGS / f"python-{name}.log"
    with log.open("w", encoding="utf-8") as handle:
        completed = subprocess.run(
            [str(PYTHON), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(day100.PYTHON_PORT)],
            cwd=str(ROOT / "agent-python"),
            env=env,
            stdout=handle,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=60,
        )
    text = log_text(log)
    message = [line for line in text.splitlines() if "总时限" in line or "停机等待" in line or "ValidationError" in line]
    return {
        "returncode": completed.returncode,
        "served": "Application startup complete" in text,
        "message": message[:3],
    }


def main() -> None:
    day100.patch_day99_ports()
    for port in (day100.JAVA_PORT, day100.PROXY_PORT, day100.MODEL_PORT, day100.PYTHON_PORT, day100.CAPTURE_PORT):
        if day100.port_busy(port):
            raise RuntimeError(f"test port {port} is already in use")
    identity = day100.assert_shadow()
    redis_password = identity.pop("redis_password")
    production_before = production_snapshot()
    before_setup = counts()
    primary, secondary = day100.pick_tenants(day100.active_users())
    if secondary is None:
        raise RuntimeError("shadow needs two tenants")
    ensure_secondary_passage(secondary[0])
    before = counts()
    app_password = secrets.token_hex(18)
    business_password = secrets.token_hex(18)
    authorizer_password = secrets.token_hex(18)
    psql(f"ALTER ROLE agent_app PASSWORD '{app_password}'")
    psql(f"ALTER ROLE business_app PASSWORD '{business_password}'")
    psql(f"ALTER ROLE agent_authorizer PASSWORD '{authorizer_password}'")
    names = ("a", "b", "d", "e", "f", "g", "h", "i", "j1", "j2")
    conversations = {name: str(uuid4()) for name in names}
    owners = {name: (secondary if name == "j2" else primary) for name in names}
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
            "AGENT_INTERNAL_TOKEN": day100.TOKEN,
            "AGENT_SERVICE_BASE_URL": f"http://127.0.0.1:{day100.CAPTURE_PORT}",
            "AGENT_SERVICE_STREAM_READ_TIMEOUT": "210s",
            "ENTERPRISE_MEMORY_AUTHORIZATION_MODE": "grant",
            "ENTERPRISE_AUTHORIZATION_DATASOURCE_URL": f"jdbc:postgresql://127.0.0.1:{PORT}/{DB}",
            "ENTERPRISE_AUTHORIZATION_DATASOURCE_USERNAME": "agent_authorizer",
            "ENTERPRISE_AUTHORIZATION_DATASOURCE_PASSWORD": authorizer_password,
            "ENTERPRISE_AUTHORIZATION_SCHEMA": "auth",
            "MINIO_ENDPOINT": "http://127.0.0.1:9",
            "MINIO_ACCESS_KEY": "day103",
            "MINIO_SECRET_KEY": "day103",
            "SERVER_PORT": str(day100.JAVA_PORT),
            "JAVA_HOME": str(day99.JAVA_HOME),
            "Path": str(day99.JAVA_HOME / "bin") + ";" + str(day99.MAVEN.parent) + ";" + java_env.get("Path", ""),
        }
    )
    java = day99.start_java(java_env, LOGS / "java.log")
    capture = day99.Capture()
    proxy = day100.Proxy()
    capture.start()
    proxy.start()
    model = Model()
    threading.Thread(target=model.serve_forever, daemon=True).start()
    results: dict[str, object] = {
        "identity": identity,
        "before_setup": before_setup,
        "before": before,
        "primary": {"tenant": primary[0], "actor": primary[1]},
        "secondary": {"tenant": secondary[0], "actor": secondary[1]},
    }
    python = None

    def open_ticket(name: str, mode: str = "ok") -> dict[str, object]:
        tenant, actor = owners[name]
        opened = issue(jwt_secret, capture, conversations[name], tenant, actor)
        proxy.remember(str(opened["ticket"]), mode)
        return opened

    def run_async(name: str, opened: dict[str, object], question: str, holder: dict[str, object], timeout: float = 60) -> threading.Thread:
        def go() -> None:
            holder[name] = call_python(str(opened["ticket"]), conversations[name], question, timeout)

        thread = threading.Thread(target=go)
        thread.start()
        return thread

    def finish(opened: dict[str, object]) -> None:
        day100.finish(capture, opened)

    try:
        if not day99.wait_java(java):
            raise RuntimeError("java did not become ready")
        results["java_grant_mode"] = "memory authorization mode=grant" in log_text(LOGS / "java.log")
        results["java_no_migration"] = "未执行迁移" in log_text(LOGS / "java.log")

        # A: defaults (embedding 30, chat 60, SQL 10, rerank off), one full request, then a clean stop.
        model.reset()
        python, log = python_start("a", env_for(app_password, redis_password))
        opened = open_ticket("a")
        holder: dict[str, object] = {}
        run_async("a", opened, QUESTION, holder).join(60)
        finish(opened)
        results["a"] = {"call": holder.get("a"), "model": model.snapshot(), "activity": activity()}
        results["a_stop"] = settle(python)
        results["a_tally"] = tally(log)
        results["a_lines"] = interesting(log)
        python = None

        # B: the largest legal combination. 45 + 30 + 65 + 30 + 10 = 180 = stream cap.
        model.reset()
        python, log = python_start(
            "b",
            env_for(
                app_password,
                redis_password,
                embedding="45",
                chat="65",
                request_budget="30000",
                statement="10000",
                rerank="on",
                rerank_timeout="30",
            ),
        )
        opened = open_ticket("b")
        holder = {}
        run_async("b", opened, QUESTION, holder).join(60)
        finish(opened)
        results["b"] = {"call": holder.get("b"), "model": model.snapshot()}
        results["b_stop"] = settle(python)
        results["b_tally"] = tally(log)
        results["b_lines"] = interesting(log)
        python = None

        # C: illegal configurations are refused before the process serves.
        base = env_for(app_password, redis_password)
        results["c"] = {
            "http_total_over_cap": refuse_start("c1", {**base, "EMBEDDING_TIMEOUT_SECONDS": "120", "CHAT_TIMEOUT_SECONDS": "120"}),
            "max_http_over_cap_with_default_sql": refuse_start("c2", {**base, "EMBEDDING_TIMEOUT_SECONDS": "120", "CHAT_TIMEOUT_SECONDS": "60"}),
            "worker_wait_below_requirement": refuse_start("c3", {**base, "KNOWLEDGE_QA_WORKER_JOIN_SECONDS": "100"}),
            "old_default_130_with_rerank": refuse_start(
                "c4",
                {**base, "KNOWLEDGE_QA_WORKER_JOIN_SECONDS": "130", "RERANKER_ENABLED": "true", "RERANKER_TIMEOUT_SECONDS": "60"},
            ),
            "worker_wait_not_a_number": refuse_start("c5", {**base, "KNOWLEDGE_QA_WORKER_JOIN_SECONDS": "abc"}),
        }

        # D: rerank counted. Real hybrid_rerank request: embedding, rerank, chat in one node.
        model.reset()
        python, log = python_start(
            "d", env_for(app_password, redis_password, embedding="4", chat="8", rerank="on", rerank_timeout="5")
        )
        opened = open_ticket("d")
        holder = {}
        run_async("d", opened, QUESTION, holder).join(60)
        finish(opened)
        results["d"] = {"call": holder.get("d"), "model": model.snapshot()}
        results["d_stop"] = settle(python)
        results["d_tally"] = tally(log)
        results["d_lines"] = interesting(log)
        python = None

        # E: retries and repeated calls cannot pass the request deadline.
        # Chat answers 503 after 1.5s on every attempt. Deadline 3.5s: attempt 1 ends at ~1.5s,
        # attempt 2 is clamped to what is left, no attempt 3 can start.
        model.reset()
        model.script("chat", delay=1.5, status=503)
        python, log = python_start(
            "e", env_for(app_password, redis_password, embedding="4", chat="20", wall="3500")
        )
        opened = open_ticket("e")
        holder = {}
        run_async("e", opened, QUESTION, holder).join(60)
        finish(opened)
        results["e"] = {"call": holder.get("e"), "model": model.snapshot()}
        results["e_stop"] = settle(python)
        results["e_tally"] = tally(log)
        results["e_lines"] = interesting(log)
        python = None

        # F: deadline exhausted during rerank. Chat must not be requested, and no statement or
        # checkpoint write may start afterwards.
        model.reset()
        model.script("embeddings", delay=1.0)
        model.script("rerank", hang=20)
        before_f = counts()
        python, log = python_start(
            "f",
            env_for(
                app_password,
                redis_password,
                embedding="4",
                chat="8",
                wall="3000",
                rerank="on",
                rerank_timeout="10",
                policy="fallback",
            ),
        )
        opened = open_ticket("f")
        holder = {}
        run_async("f", opened, QUESTION, holder).join(60)
        finish(opened)
        results["f"] = {
            "call": holder.get("f"),
            "model": model.snapshot(),
            "chat_requests": len([r for r in model.snapshot() if r["endpoint"] == "chat"]),
            "counts_before": before_f,
            "counts_after": counts(),
            "activity": activity(),
        }
        results["f_stop"] = settle(python)
        results["f_tally"] = tally(log)
        results["f_lines"] = interesting(log, 80)
        python = None

        # G: shutdown while a chat HTTP call is blocked. The watcher must end it.
        model.reset()
        model.script("chat", hang=30)
        python, log = python_start("g", env_for(app_password, redis_password, embedding="4", chat="3"))
        opened = open_ticket("g")
        holder = {}
        thread = run_async("g", opened, QUESTION, holder, timeout=40)
        deadline = time.time() + 20
        while time.time() < deadline and not any(r["endpoint"] == "chat" for r in model.snapshot()):
            time.sleep(0.05)
        time.sleep(0.3)
        stopped = settle(python, 30)
        thread.join(30)
        finish(opened)
        results["g"] = {
            "call": holder.get("g"),
            "model": model.snapshot(),
            "stop": stopped,
            "http_end_to_node_s": gap(log, "模型 HTTP 总时限到达", "node returned"),
            "node_to_worker_finished_s": gap(log, "node returned", "knowledge qa worker finished"),
            "worker_to_pool_close_s": gap(log, "knowledge qa worker finished", "开始关闭基础设施"),
            "activity_after": activity(),
        }
        results["g_tally"] = tally(log)
        results["g_lines"] = interesting(log, 70)
        python = None

        # H: shutdown while SQL is blocked (Day101/102 statement timeout path).
        model.reset()
        python, log = python_start(
            "h",
            env_for(app_password, redis_password, embedding="4", chat="8", statement="3000", retrieval="4"),
        )
        opened = open_ticket("h")
        holder = {}
        thread = run_async("h", opened, QUESTION, holder, timeout=40)
        during = wait_activity("pg_sleep", 10)
        stopped = settle(python, 30)
        thread.join(30)
        finish(opened)
        results["h"] = {
            "call": holder.get("h"),
            "backend_during": during,
            "stop": stopped,
            "sqlstate_57014": "sqlstate=57014" in log_text(log),
            "node_to_worker_finished_s": gap(log, "node returned", "knowledge qa worker finished"),
            "worker_to_pool_close_s": gap(log, "knowledge qa worker finished", "开始关闭基础设施"),
            "activity_after": activity(),
        }
        results["h_tally"] = tally(log)
        results["h_lines"] = interesting(log, 70)
        python = None

        # I: shutdown during ticket redeem. Java answers, the proxy holds the response.
        model.reset()
        python, log = python_start("i", env_for(app_password, redis_password, java_timeout="3"))
        opened = open_ticket("i", mode="hang")
        holder = {}
        thread = run_async("i", opened, QUESTION, holder, timeout=40)
        started_redeem = day100.wait_text(log, "knowledge qa ticket redeem started", 15)
        time.sleep(0.3)
        stopped = settle(python, 30)
        thread.join(30)
        finish(opened)
        results["i"] = {
            "redeem_started": started_redeem,
            "call": holder.get("i"),
            "stop": stopped,
            "ticket_http_end_to_worker_finished_s": gap(log, "票据兑换 HTTP 总时限到达", "knowledge qa worker finished"),
            "worker_to_pool_close_s": gap(log, "knowledge qa worker finished", "开始关闭基础设施"),
            "model_requests": len(model.snapshot()),
            "activity_after": activity(),
        }
        results["i_tally"] = tally(log)
        results["i_lines"] = interesting(log, 50)
        python = None

        # J: two tenants at once. Tenant 1 hits its own deadline (chat blocked) at 4s. Tenant 2
        # starts at 2s, chat takes 3s, and must finish after tenant 1 expired.
        model.reset()
        model.script("chat", marker="SLOWCHAT", hang=30)
        model.script("chat", marker="MIDCHAT", delay=3.0)
        python, log = python_start("j", env_for(app_password, redis_password, embedding="4", chat="20", wall="4000"))
        first = open_ticket("j1")
        second = open_ticket("j2")
        holder = {}
        left = run_async("j1", first, QUESTION + " SLOWCHAT", holder, 40)
        time.sleep(2.0)
        right = run_async("j2", second, QUESTION + " MIDCHAT", holder, 40)
        left.join(40)
        right.join(40)
        finish(first)
        finish(second)
        text = log_text(log)
        tokens = re.findall(r"db budget open request=(\S+) token=(\S+) .*?run_wall_ms=(\d+)", text)
        results["j"] = {
            "calls": holder,
            "model": model.snapshot(),
            "budgets": tokens,
            "distinct_tokens": len({token for _r, token, _w in tokens}),
            "activity": activity(),
        }
        results["j_stop"] = settle(python)
        results["j_tally"] = tally(log)
        results["j_lines"] = interesting(log, 90)
        python = None

        results["after"] = counts()
        results["activity_final"] = activity()
    except Exception as exc:
        results["runner_error"] = exc.__class__.__name__ + ": " + str(exc)[:500]
    finally:
        if python is not None and python.poll() is None:
            try:
                stop(python)
            except OSError:
                pass
        capture.close()
        proxy.close()
        model.shutdown()
        day99._stop_listener(day100.JAVA_PORT)
    results["production_container_stable"] = shadow_budget.apply_production_observation(
        results, production_before, production_snapshot()
    )
    text = scrub(
        json.dumps(results, ensure_ascii=False, indent=2, default=str),
        [app_password, business_password, authorizer_password, redis_password, jwt_secret],
    )
    (LOGS / "day103_results.json").write_text(text, encoding="utf-8")
    print(json.dumps({"error": results.get("runner_error"), "production_database_observation": results.get("production_database_observation")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
