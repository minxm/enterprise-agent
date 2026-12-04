"""Day100 scenario B follow-up: block inside the real chat client.

The first run never called chat because the authorized tenant had no
knowledge passage. This script inserts one retained chunk for an existing
tenant and then stops Python while that chat call is still open.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import shadow_budget
import run_day100_shutdown as day100
import run_day99_grant_loss as day99
from run_day95_shutdown import PORT, DB, counts, production_snapshot, psql, scrub, stop

CHAT_ARRIVED = threading.Event()
TENANT = "11111111-1111-4111-8111-111111111111"
ACTOR = "33333333-3333-4333-8333-333333333331"
DOCUMENT = "00000000-0000-4000-8000-00000000d100"
CHUNK = "00000000-0000-4000-8000-00000000c100"


def ensure_passage() -> None:
    vector = "[" + ",".join(["0.01"] * 1024) + "]"
    psql(
        "insert into agent.knowledge_document "
        "(id, tenant_id, document_name, file_type, file_checksum, status, total_chunks) "
        f"values ('{DOCUMENT}', '{TENANT}', 'day100 chat path', 'pdf', "
        "'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 'ready', 1) "
        "on conflict (id) do nothing"
    )
    psql(
        "insert into agent.knowledge_chunk "
        "(id, tenant_id, document_id, chunk_index, content, char_count, metadata, embedding, embedding_model, embedded_at) "
        f"values ('{CHUNK}', '{TENANT}', '{DOCUMENT}', 0, '付款由财务负责人审批。', "
        "char_length('付款由财务负责人审批。'), '{}'::jsonb, "
        f"'{vector}'::public.vector, 'Qwen/Qwen3-Embedding-0.6B', now()) "
        "on conflict (id) do nothing"
    )


def start_model() -> None:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length else b""
            if self.path.endswith("/chat/completions"):
                CHAT_ARRIVED.set()
                time.sleep(30)
                return
            payload = {"model": "Qwen/Qwen3-Embedding-0.6B", "data": [{"index": 0, "embedding": [0.01] * 1024}]}
            encoded = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)
            del raw

    server = ThreadingHTTPServer(("127.0.0.1", day100.MODEL_PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def main() -> None:
    day100.patch_day99_ports()
    for port in (day100.JAVA_PORT, day100.PROXY_PORT, day100.MODEL_PORT, day100.PYTHON_PORT, day100.CAPTURE_PORT):
        if day100.port_busy(port):
            raise RuntimeError(f"test port {port} is already in use")
    identity = day100.assert_shadow()
    redis_password = identity.pop("redis_password")
    production_before = production_snapshot()
    ensure_passage()
    app_password = secrets.token_hex(18)
    business_password = secrets.token_hex(18)
    authorizer_password = secrets.token_hex(18)
    psql(f"ALTER ROLE agent_app PASSWORD '{app_password}'")
    psql(f"ALTER ROLE business_app PASSWORD '{business_password}'")
    psql(f"ALTER ROLE agent_authorizer PASSWORD '{authorizer_password}'")
    conversation = str(uuid4())
    psql(
        "insert into business.agent_conversation (id, tenant_id, owner_user_id) "
        f"values ('{conversation}', '{TENANT}', '{ACTOR}')"
    )
    jwt_secret = secrets.token_hex(32)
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
            "MINIO_ACCESS_KEY": "day100",
            "MINIO_SECRET_KEY": "day100",
            "SERVER_PORT": str(day100.JAVA_PORT),
            "JAVA_HOME": str(day99.JAVA_HOME),
            "Path": str(day99.JAVA_HOME / "bin") + ";" + str(day99.MAVEN.parent) + ";" + java_env.get("Path", ""),
        }
    )
    log = day100.LOGS / "python-b-chat.log"
    java_log = day100.LOGS / "java-b-chat.log"
    java = day99.start_java(java_env, java_log)
    capture = day99.Capture()
    proxy = day100.Proxy()
    capture.start()
    proxy.start()
    start_model()
    results: dict[str, object] = {"counts_before": counts()}
    python = None
    try:
        if not day99.wait_java(java):
            raise RuntimeError("java did not become ready")
        python, log = day100.scenario_process(
            "b-chat",
            day100.python_env(
                app_password,
                redis_password,
                java_timeout="5",
                chat_timeout="3",
                pre_consume="0",
                hold="0",
            ),
        )
        opened = day100.issue(jwt_secret, capture, conversation, TENANT, ACTOR)
        proxy.remember(str(opened["ticket"]), "ok")
        holder: dict[str, object] = {}

        def run() -> None:
            try:
                holder["status"], holder["body"] = day100.call_python(str(opened["ticket"]), conversation, 20)
            except Exception as exc:
                holder["error"] = exc.__class__.__name__

        threading.Thread(target=run).start()
        arrived = CHAT_ARRIVED.wait(20)
        during = {
            "grant": day100.grant_state(str(opened["request_id"])),
            "activity": day100.relevant_activity(),
            "counts": counts(),
        }
        time.sleep(0.2)
        stopped = day100.drain(python, 20)
        python = None
        day100.finish(capture, opened)
        text = log.read_text(encoding="utf-8", errors="replace")
        results.update(
            {
                "request_id": opened["request_id"],
                "chat_arrived": arrived,
                "during": during,
                "http": {key: holder.get(key) for key in ("status", "error")},
                "stop": stopped,
                "after_grant": day100.grant_state(str(opened["request_id"])),
                "counts_after": counts(),
                "activity_after": day100.relevant_activity(),
                "asgi_cancel": "knowledge qa asgi task cancelled" in text,
                "budget_reached": "模型 HTTP 总时限到达" in text,
                "budget_not_thread_end": "这不是工作线程结束" in text,
                "close_after_workers": day100.order_after(log, "知识问答工作线程已结束", "开始关闭基础设施"),
                "close_after_node": day100.order_after(log, "knowledge qa node returned", "开始关闭基础设施"),
                "close_count": day100.count_marker(log, "开始关闭基础设施"),
                "lines": day100.matching_lines(log),
            }
        )
    finally:
        if python is not None and python.poll() is None:
            try:
                stop(python)
            except OSError:
                pass
        capture.close()
        proxy.close()
        day99._stop_listener(day100.JAVA_PORT)
    results["production_container_stable"] = shadow_budget.apply_production_observation(
        results, production_before, production_snapshot()
    )
    results["passage_retained"] = psql(
        f"select count(*) from agent.knowledge_chunk where id = '{CHUNK}' and tenant_id = '{TENANT}'"
    )
    text = scrub(
        json.dumps(results, ensure_ascii=False, indent=2, default=str),
        [app_password, business_password, authorizer_password, redis_password, jwt_secret],
    )
    (day100.LOGS / "day100_chat_hold.json").write_text(text, encoding="utf-8")
    print(json.dumps({key: results.get(key) for key in ("chat_arrived", "asgi_cancel", "budget_reached", "close_after_workers", "production_container_stable", "production_database_observation", "passage_retained")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
