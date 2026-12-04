"""Day97: model HTTP wall-clock budget against the day83 shadow.

The Knowledge QA graph, checkpointer, pools, and httpx client are the
application ones. A local HTTP server stands in for the model provider.
Windows stop is CTRL_BREAK_EVENT. This runner does not migrate or delete rows.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import shadow_budget
from run_day95_shutdown import (
    activity,
    assert_shadow,
    child_env,
    counts,
    http_ready,
    process_gone,
    production_snapshot,
    psql,
    read_available,
    start_stub,
    start_uvicorn,
    stop,
    stream_request,
    wait_log,
)

ROOT = Path(__file__).resolve().parents[2]
TENANT = "00000000-0000-4000-8000-00000000e095"
DOCUMENT = "00000000-0000-4000-8000-00000000d097"
CHUNK = "00000000-0000-4000-8000-00000000c097"


class _State:
    def __init__(self) -> None:
        self.mode = "ok"
        self.events: list[dict[str, object]] = []
        self.lock = threading.Lock()


STATE = _State()


class ModelHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length else b""
        accepted = time.time()
        with STATE.lock:
            STATE.events.append({"path": self.path, "accepted": accepted, "closed": None})
            index = len(STATE.events) - 1
            mode = STATE.mode
        if mode == "hang-embed" and self.path.endswith("/embeddings"):
            self._hold(index)
            return
        if mode == "hang-chat" and self.path.endswith("/chat/completions"):
            self._hold(index)
            return
        if mode == "retry" and self.path.endswith("/embeddings"):
            self._empty(500)
            return
        if self.path.endswith("/embeddings"):
            payload = _embedding_body(body)
        elif self.path.endswith("/chat/completions"):
            payload = _chat_body(body)
        else:
            self._empty(404)
            return
        encoded = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _empty(self, status: int) -> None:
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _hold(self, index: int) -> None:
        import socket

        self.connection.settimeout(0.2)
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                piece = self.connection.recv(1)
            except socket.timeout:
                continue
            except OSError:
                piece = b""
            if not piece:
                with STATE.lock:
                    STATE.events[index]["closed"] = time.time()
                return


def _embedding_body(raw: bytes) -> dict[str, object]:
    model = "Qwen/Qwen3-Embedding-0.6B"
    try:
        found = json.loads(raw).get("model")
        if isinstance(found, str) and found:
            model = found
    except json.JSONDecodeError:
        pass
    return {"model": model, "data": [{"index": 0, "embedding": [0.01] * 1024}]}


def _chat_body(raw: bytes) -> dict[str, object]:
    model = "Qwen/Qwen2.5-7B-Instruct"
    try:
        found = json.loads(raw).get("model")
        if isinstance(found, str) and found:
            model = found
    except json.JSONDecodeError:
        pass
    return {"model": model, "choices": [{"message": {"content": "付款由制度规定的审批人审批。"}}]}


def start_model() -> tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/v1"


def reset(mode: str) -> None:
    with STATE.lock:
        STATE.mode = mode
        STATE.events = []


def events() -> list[dict[str, object]]:
    with STATE.lock:
        return [dict(item) for item in STATE.events]


def relevant() -> list[dict[str, str]]:
    return [row for row in activity() if "build=day97" in row["application_name"]]


def wait_clear(timeout: float = 15) -> list[dict[str, str]]:
    deadline = time.time() + timeout
    rows = relevant()
    while rows and time.time() < deadline:
        time.sleep(0.2)
        rows = relevant()
    return rows


def knowledge_counts() -> dict[str, int]:
    text = psql(
        "select (select count(*) from agent.knowledge_document), (select count(*) from agent.knowledge_chunk)"
    )
    documents, chunks = text.split("|")
    return {"knowledge_document": int(documents), "knowledge_chunk": int(chunks)}


def ensure_passage() -> None:
    vector = "'[' || repeat('0.01,', 1023) || '0.01]'"
    psql(
        "insert into agent.knowledge_document "
        "(id, tenant_id, document_name, file_type, file_checksum, status, total_chunks) "
        f"values ('{DOCUMENT}', '{TENANT}', 'day97-budget', 'pdf', repeat('a', 64), 'ready', 1) "
        "on conflict (id) do nothing"
    )
    psql(
        "insert into agent.knowledge_chunk "
        "(id, tenant_id, document_id, chunk_index, content, char_count, embedding, embedding_model, embedded_at) "
        f"values ('{CHUNK}', '{TENANT}', '{DOCUMENT}', 0, "
        "'payment approval follows the written rule', char_length('payment approval follows the written rule'), "
        f"({vector})::public.vector, 'Qwen/Qwen3-Embedding-0.6B', now()) "
        "on conflict (id) do nothing"
    )


def env_for(
    app_password: str,
    redis_password: str,
    java_base: str,
    model_base: str,
    *,
    embed_budget: float,
    chat_budget: float,
) -> dict[str, str]:
    env = child_env(app_password, redis_password, java_base, 0)
    env.update(
        {
            "BUILD_VERSION": "day97",
            "DAY95_QA_HOLD_SECONDS": "0",
            "DAY94_DRAIN_PROBE": "0",
            "SILICONFLOW_API_KEY": "day97-local-key",
            "SILICONFLOW_BASE_URL": model_base,
            "EMBEDDING_TIMEOUT_SECONDS": str(embed_budget),
            "CHAT_TIMEOUT_SECONDS": str(chat_budget),
            "RERANKER_ENABLED": "false",
        }
    )
    shadow_budget.finalize_env(env)
    return env


def public(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    return [
        {
            "pid": row["pid"],
            "state": row["state"],
            "pool": "checkpoint" if "pool=checkpoint" in row["application_name"] else "agent",
            "datname": row["datname"],
        }
        for row in rows
    ]


def borrowed(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    return [row for row in rows if row["state"] in {"active", "idle in transaction"}]


def read_log(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def order_ok(text: str) -> dict[str, bool]:
    node_at = text.find("knowledge qa node returned")
    worker_at = text.rfind("knowledge qa worker finished")
    pool_at = text.find("开始关闭基础设施")
    http_at = text.find("模型 HTTP 调用结束")
    return {
        "http_before_node": http_at != -1 and node_at != -1 and http_at < node_at,
        "node_before_worker": node_at != -1 and worker_at != -1 and node_at < worker_at,
        "worker_before_pool": worker_at != -1 and pool_at != -1 and worker_at < pool_at,
        "pools_closed": "active_workers=0" in text and pool_at != -1,
        "pools_skipped": "连接池未关闭" in text,
        "migration_skipped": "未执行迁移" in text,
        "node_returned": node_at != -1,
        "worker_finished": worker_at != -1,
    }


def threads(text: str) -> dict[str, str]:
    import re

    worker = re.search(r"knowledge qa worker started id=\d+ thread=(\d+)", text)
    http = re.search(r"模型 HTTP 调用结束 path=\S+ elapsed=[0-9.]+ thread=(\d+)", text)
    node = re.search(r"knowledge qa node returned thread=(\d+)", text)
    return {
        "worker": worker.group(1) if worker else "",
        "http": http.group(1) if http else "",
        "node": node.group(1) if node else "",
    }


def launch(port: int, env: dict[str, str], log: Path, graceful: int):
    return start_uvicorn(port, env, log, graceful)


def finish(process, port: int) -> dict[str, object]:
    if process.poll() is None:
        stop(process)
    code = None
    try:
        code = shadow_budget.await_exit(process, 60, "finish")
    except Exception:
        process.kill()
        code = shadow_budget.await_exit(process, 10, "finish-kill")
    gone = process_gone(process.pid)
    ready = http_ready(port) if not gone else 0
    return {
        "exit_code": code,
        "process_exited": gone,
        "ready_after_exit": ready,
        "pools_after_exit": public(wait_clear()),
    }


def run_case(
    name: str,
    port: int,
    mode: str,
    app_password: str,
    redis_password: str,
    java_base: str,
    model_base: str,
    logs: Path,
    *,
    embed_budget: float,
    chat_budget: float,
    graceful: int,
    stop_while_open: bool,
) -> dict[str, object]:
    wait_clear()
    reset(mode)
    log = logs / f"{name}.log"
    process = launch(
        port,
        env_for(
            app_password,
            redis_password,
            java_base,
            model_base,
            embed_budget=embed_budget,
            chat_budget=chat_budget,
        ),
        log,
        graceful,
    )
    captured: dict[str, str] = {"error": ""}
    sample: list[dict[str, str]] = []

    def reader() -> None:
        try:
            connection, response = stream_request(port, str(uuid4()), 20)
            try:
                read_available(response, 15)
            finally:
                connection.close()
        except Exception as exc:
            captured["error"] = exc.__class__.__name__

    try:
        if not wait_log(log, "Application startup complete.", process, 30):
            return {"started": False, "log_tail": read_log(log)[-800:] if log.exists() else ""}
        threading.Thread(target=reader, daemon=True).start()
        deadline = time.time() + 20
        stopped = False
        while time.time() < deadline:
            current = events()
            if stop_while_open and not stopped and any(str(item["path"]).endswith("/chat/completions") for item in current):
                time.sleep(0.2)
                sample = relevant()
                stop(process)
                stopped = True
                break
            if not stop_while_open and current and not sample:
                time.sleep(0.2)
                sample = relevant()
            if log.exists() and "knowledge qa node returned" in read_log(log):
                break
            if process.poll() is not None:
                break
            time.sleep(0.05)
        if not stop_while_open:
            text_deadline = time.time() + 10
            while time.time() < text_deadline and "knowledge qa worker finished" not in read_log(log):
                if process.poll() is not None:
                    break
                time.sleep(0.05)
        outcome = finish(process, port)
    finally:
        if process.poll() is None:
            stop(process)
            try:
                shadow_budget.await_exit(process, 60, name)
            except Exception:
                process.kill()
    text = read_log(log)
    seen = events()
    embed = [item for item in seen if str(item["path"]).endswith("/embeddings")]
    chat = [item for item in seen if str(item["path"]).endswith("/chat/completions")]
    span = 0.0
    if len(embed) >= 2:
        span = float(embed[-1]["accepted"]) - float(embed[0]["accepted"])
    identified = threads(text)
    return {
        "started": True,
        "client_error": captured["error"],
        "during": public(sample),
        "borrowed_during": public(borrowed(sample)),
        "events": [
            {
                "path": item["path"],
                "accepted": round(float(item["accepted"]), 3),
                "closed": None if item["closed"] is None else round(float(item["closed"]), 3),
                "held": None if item["closed"] is None else round(float(item["closed"]) - float(item["accepted"]), 3),
            }
            for item in seen
        ],
        "embed_calls": len(embed),
        "chat_calls": len(chat),
        "retry_span": round(span, 3),
        "threads": identified,
        "same_http_and_node_thread": bool(identified["http"] and identified["http"] == identified["node"]),
        "worker_differs_from_node": bool(identified["worker"] and identified["node"] and identified["worker"] != identified["node"]),
        **order_ok(text),
        **outcome,
    }


def main() -> None:
    identity = assert_shadow()
    redis_password = identity.pop("redis_password")
    knowledge_before = knowledge_counts()
    ensure_passage()
    before = counts()
    before.update(knowledge_counts())
    production_before = production_snapshot()
    app_password = secrets.token_urlsafe(18)
    psql(f"ALTER ROLE agent_app PASSWORD '{app_password}'")
    logs = ROOT / "agent-python" / "tests" / "_day97_logs"
    if logs.exists():
        for child in logs.iterdir():
            child.unlink()
    logs.mkdir(exist_ok=True)
    model, model_base = start_model()
    stub, java_base = start_stub()
    results: dict[str, object] = {
        "identity": identity,
        "app_env": "prod",
        "model_base_is_local": model_base.startswith("http://127.0.0.1:"),
        "stop_signal": "CTRL_BREAK_EVENT",
        "knowledge_before_insert": knowledge_before,
        "before": before,
        "production_before": production_before,
    }
    try:
        results["normal"] = run_case(
            "normal",
            18131,
            "ok",
            app_password,
            redis_password,
            java_base,
            model_base,
            logs,
            embed_budget=5,
            chat_budget=5,
            graceful=1,
            stop_while_open=False,
        )
        results["hang"] = run_case(
            "hang",
            18132,
            "hang-embed",
            app_password,
            redis_password,
            java_base,
            model_base,
            logs,
            embed_budget=1.2,
            chat_budget=5,
            graceful=1,
            stop_while_open=False,
        )
        results["retry"] = run_case(
            "retry",
            18133,
            "retry",
            app_password,
            redis_password,
            java_base,
            model_base,
            logs,
            embed_budget=0.35,
            chat_budget=5,
            graceful=1,
            stop_while_open=False,
        )
        results["stop"] = run_case(
            "stop",
            18134,
            "hang-chat",
            app_password,
            redis_password,
            java_base,
            model_base,
            logs,
            embed_budget=3,
            chat_budget=2,
            graceful=1,
            stop_while_open=True,
        )
    finally:
        stub.shutdown()
        model.shutdown()
        after = counts()
        after.update(knowledge_counts())
        production_after = production_snapshot()
        results["after"] = after
        results["production_after"] = production_after
        results["memory_unchanged"] = (
            before["memory_item"] == after["memory_item"]
            and before["memory_audit"] == after["memory_audit"]
            and before["schema_migrations"] == after["schema_migrations"]
        )
        results["production_container_stable"] = shadow_budget.apply_production_observation(
            results, production_before, production_after
        )
        results["budget"] = shadow_budget.budget_record(
            shadow_budget.budget_for_env(
                env_for(app_password, redis_password, "http://127.0.0.1:9", "http://127.0.0.1:9", embed_budget=5, chat_budget=5)
            )
        )
        results["shutdown_exits"] = shadow_budget.take_exits()
        text = json.dumps(results, ensure_ascii=False, indent=2).replace(app_password, "***").replace(redis_password, "***")
        (ROOT / "database" / "postgres" / "migrations" / "authorization" / "day97_results.json").write_text(
            text, encoding="utf-8"
        )
    normal = results["normal"]
    hang = results["hang"]
    retry = results["retry"]
    stop_case = results["stop"]
    hang_events = hang.get("events") or []
    stop_events = stop_case.get("events") or []
    required = [
        normal.get("migration_skipped") is True,
        normal.get("embed_calls") == 1,
        normal.get("chat_calls") == 1,
        normal.get("same_http_and_node_thread") is True,
        normal.get("worker_differs_from_node") is True,
        normal.get("http_before_node") is True,
        normal.get("node_before_worker") is True,
        normal.get("worker_before_pool") is True,
        normal.get("pools_closed") is True,
        normal.get("pools_skipped") is False,
        normal.get("process_exited") is True,
        normal.get("pools_after_exit") == [],
        hang.get("embed_calls") == 1,
        hang.get("chat_calls") == 0,
        hang.get("borrowed_during") == [],
        bool(hang_events) and hang_events[0].get("closed") is not None and float(hang_events[0]["held"]) < 2.0,
        hang.get("same_http_and_node_thread") is True,
        hang.get("node_returned") is True,
        hang.get("worker_before_pool") is True,
        hang.get("pools_skipped") is False,
        hang.get("process_exited") is True,
        hang.get("pools_after_exit") == [],
        2 <= int(retry.get("embed_calls") or 0) <= 3,
        retry.get("chat_calls") == 0,
        float(retry.get("retry_span") or 99) < 0.55,
        retry.get("node_returned") is True,
        retry.get("worker_before_pool") is True,
        retry.get("pools_skipped") is False,
        retry.get("process_exited") is True,
        any(str(item.get("path", "")).endswith("/chat/completions") and item.get("closed") is not None for item in stop_events),
        stop_case.get("borrowed_during") == [],
        stop_case.get("node_returned") is True,
        stop_case.get("same_http_and_node_thread") is True,
        stop_case.get("worker_before_pool") is True,
        stop_case.get("pools_skipped") is False,
        stop_case.get("process_exited") is True,
        stop_case.get("pools_after_exit") == [],
        results["memory_unchanged"] is True,
        results["production_container_stable"] is True,
        results["production_database_observation"] == "unknown",
        results["budget"]["worker_wait_source"] == "derived",
    ]
    if not all(required):
        print(json.dumps({key: results.get(key) for key in ("normal", "hang", "retry", "stop")}, ensure_ascii=False, indent=2))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
