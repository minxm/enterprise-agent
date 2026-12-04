"""Day101: SQL time limits on the real business and checkpoint pools.

The model server, Java grant mode, Redis GETDEL, and both pools are real.
Delays are test-only. This runner does not migrate, flush, or delete rows.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
import urllib.request
from pathlib import Path
from uuid import uuid4

import shadow_budget
import run_day100_shutdown as day100
import run_day99_grant_loss as day99
from run_day95_shutdown import DB, PORT, ROOT, counts, process_gone, production_snapshot, psql, scrub, stop

day100.JAVA_PORT = 18171
day100.PROXY_PORT = 18172
day100.MODEL_PORT = 18175
day100.PYTHON_PORT = 18176
day100.CAPTURE_PORT = 18177
day100.LOGS = ROOT / "agent-python" / "tests" / "_day101_logs"
LOGS = day100.LOGS


def activity() -> list[str]:
    text = psql(
        "select pid::text || '|' || coalesce(state, '') || '|' || coalesce(xact_start::text, '') || '|' || "
        "coalesce(query_start::text, '') || '|' || left(regexp_replace(coalesce(query, ''), '\\s+', ' ', 'g'), 220) "
        "from pg_stat_activity where datname = 'day83_auth_shadow' and application_name like '%build=day101%' "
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


def env_for(
    app_password: str,
    redis_password: str,
    *,
    statement: str,
    lock: str,
    idle: str,
    retrieval: str = "0",
    retrieval_once: str = "0",
    checkpoint: str = "0",
    checkpoint_once: str = "0",
    recall: str = "0",
) -> dict[str, str]:
    env = day100.python_env(
        app_password,
        redis_password,
        java_timeout="5",
        chat_timeout="8",
        pre_consume="0",
        hold="0",
    )
    env.update(
        {
            "BUILD_VERSION": "day101",
            "DAY101_SQL_PROBE": "1",
            "POSTGRES_STATEMENT_TIMEOUT_MS": statement,
            "POSTGRES_LOCK_TIMEOUT_MS": lock,
            "POSTGRES_IDLE_IN_TRANSACTION_TIMEOUT_MS": idle,
            "DAY101_RETRIEVAL_SLEEP_SECONDS": retrieval,
            "DAY101_RETRIEVAL_SLEEP_SECONDS_ONCE": retrieval_once,
            "DAY101_CHECKPOINT_SLEEP_SECONDS": checkpoint,
            "DAY101_CHECKPOINT_SLEEP_SECONDS_ONCE": checkpoint_once,
            "DAY101_RECALL_SLEEP_SECONDS": recall,
        }
    )
    return env


def issue_ticket(secret: str, capture: day99.Capture, conversation: str, tenant: str, actor: str) -> dict[str, object]:
    request_id = "day101" + secrets.token_hex(8)
    holder: dict[str, object] = {}

    def run() -> None:
        body = json.dumps({"conversationId": conversation, "question": "付款由谁审批？"}).encode()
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


def wait_admin_sleep(timeout: float) -> str:
    deadline = time.time() + timeout
    seen = "0"
    while time.time() < deadline:
        seen = psql(
            "select count(*)::text from pg_stat_activity where usename = 'day83_admin' and query like '%pg_sleep%'"
        ).strip()
        if seen not in {"", "0"}:
            return seen
        time.sleep(0.05)
    return seen


def session() -> dict[str, object]:
    request = urllib.request.Request(
        f"http://127.0.0.1:{day100.PYTHON_PORT}/internal/v1/day101/session",
        headers={"X-Agent-Token": day100.TOKEN},
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read().decode())


def idle_probe(seconds: float) -> dict[str, object]:
    request = urllib.request.Request(
        f"http://127.0.0.1:{day100.PYTHON_PORT}/internal/v1/day101/idle?seconds={seconds}",
        headers={"X-Agent-Token": day100.TOKEN},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=seconds + 10) as response:
        return json.loads(response.read().decode())


def log_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""


def run_directed() -> dict[str, object]:
    files = [
        "tests/test_sql_budget.py",
        "tests/test_retrieval.py",
        "tests/test_hybrid_search.py",
        "tests/test_rerank.py",
        "tests/test_grant_consume_status.py",
        "tests/test_knowledge_qa_recall_grant.py",
        "tests/test_fenced_saver.py",
        "tests/test_knowledge_qa_sse.py",
        "tests/test_knowledge_qa_worker_lifecycle.py",
        "tests/test_connection_identity.py",
        "tests/test_memory_authorization_mode.py",
        "tests/test_infrastructure.py",
    ]
    child_env = os.environ.copy()
    child_env["PYTHONIOENCODING"] = "utf-8"
    child_env["PYTHONUTF8"] = "1"
    completed = __import__("subprocess").run(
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
        env=child_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return {"returncode": completed.returncode, "tail": ((completed.stdout or "") + (completed.stderr or ""))[-1200:]}


def main() -> None:
    day100.patch_day99_ports()
    for port in (day100.JAVA_PORT, day100.PROXY_PORT, day100.MODEL_PORT, day100.PYTHON_PORT, day100.CAPTURE_PORT):
        if day100.port_busy(port):
            raise RuntimeError(f"test port {port} is already in use")
    identity = day100.assert_shadow()
    redis_password = identity.pop("redis_password")
    production_before = production_snapshot()
    before = counts()
    preserved = int(
        psql(
            "select count(*) from auth.authorization_request where status = 'issued' "
            "and request_id not like 'day101%' and created_at + interval '15 minutes' <= clock_timestamp()"
        )
    )
    users = day100.active_users()
    primary, _secondary = day100.pick_tenants(users)
    app_password = secrets.token_hex(18)
    business_password = secrets.token_hex(18)
    authorizer_password = secrets.token_hex(18)
    psql(f"ALTER ROLE agent_app PASSWORD '{app_password}'")
    psql(f"ALTER ROLE business_app PASSWORD '{business_password}'")
    psql(f"ALTER ROLE agent_authorizer PASSWORD '{authorizer_password}'")
    names = ["a", "b", "g", "c", "d", "d2", "f", "h"]
    conversations = {name: str(uuid4()) for name in names}
    for conversation in conversations.values():
        psql(
            "insert into business.agent_conversation (id, tenant_id, owner_user_id) "
            f"values ('{conversation}', '{primary[0]}', '{primary[1]}')"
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
            "MINIO_ACCESS_KEY": "day101",
            "MINIO_SECRET_KEY": "day101",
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
    day100.start_model()
    results: dict[str, object] = {
        "identity": identity,
        "before": before,
        "preserved_past_issued": preserved,
        "primary": {"tenant": primary[0], "actor": primary[1]},
    }
    python = None
    try:
        if not day99.wait_java(java):
            raise RuntimeError("java did not become ready")
        java_text = (LOGS / "java.log").read_text(encoding="utf-8", errors="replace")
        results["java_grant_mode"] = "memory authorization mode=grant" in java_text
        results["java_no_migration"] = "未执行迁移" in java_text

        def one_request(name: str, conversation: str) -> dict[str, object]:
            opened = issue_ticket(jwt_secret, capture, conversation, *primary)
            proxy.remember(str(opened["ticket"]), "ok")
            status, body = day100.call_python(str(opened["ticket"]), conversation, 25)
            grant = day100.grant_state(str(opened["request_id"]))
            day100.finish(capture, opened)
            return {
                "request_id": opened["request_id"],
                "http": status,
                "completed": "run_completed" in body,
                "failed": "run_failed" in body or "记忆服务暂时不可用" in body,
                "grant": grant,
            }

        # A: normal limits, real graph.
        counts_a = counts()
        python, log = day100.scenario_process(
            "a",
            env_for(app_password, redis_password, statement="10000", lock="3000", idle="10000"),
        )
        results["a_session"] = session()
        results["a"] = one_request("a", conversations["a"])
        results["a_counts_after"] = counts()
        results["a_counts_before"] = counts_a
        results["a_lines"] = [line[:240] for line in day100.matching_lines(log) if "数据库会话时限" in line or "memory recall" in line or "node returned" in line]
        stopped = day100.drain(python, 15)
        python = None
        results["a_stop"] = stopped

        # B then G: one retrieval statement exceeds statement_timeout, the next request is healthy.
        python, log = day100.scenario_process(
            "bg",
            env_for(
                app_password,
                redis_password,
                statement="1000",
                lock="800",
                idle="1500",
                retrieval="3",
                retrieval_once="1",
            ),
        )
        opened = issue_ticket(jwt_secret, capture, conversations["b"], *primary)
        proxy.remember(str(opened["ticket"]), "ok")
        holder: dict[str, object] = {}

        def run_b() -> None:
            try:
                holder["status"], holder["body"] = day100.call_python(str(opened["ticket"]), conversations["b"], 20)
            except Exception as exc:
                holder["error"] = exc.__class__.__name__

        thread_b = threading.Thread(target=run_b)
        thread_b.start()
        during_b = wait_activity("pg_sleep", 8)
        thread_b.join(8)
        text_b = log_text(log)
        grant_b = day100.grant_state(str(opened["request_id"]))
        day100.finish(capture, opened)
        opened_g = issue_ticket(jwt_secret, capture, conversations["g"], *primary)
        proxy.remember(str(opened_g["ticket"]), "ok")
        status_g, body_g = day100.call_python(str(opened_g["ticket"]), conversations["g"], 25)
        session_g = session()
        day100.finish(capture, opened_g)
        results["b"] = {
            "request_id": opened["request_id"],
            "during": during_b,
            "http": holder,
            "grant": grant_b,
            "sqlstate_57014": "sqlstate=57014" in text_b,
            "query_canceled": "QueryCanceled" in text_b or "canceling statement due to statement timeout" in text_b,
        }
        results["g"] = {
            "request_id": opened_g["request_id"],
            "http": status_g,
            "completed": "run_completed" in body_g,
            "grant": day100.grant_state(str(opened_g["request_id"])),
            "session": session_g,
            "second_timeout": text_b.count("sqlstate=57014"),
        }
        results["bg_counts"] = counts()
        results["bg_stop"] = day100.drain(python, 15)
        python = None
        results["bg_activity_after"] = activity()
        results["g_log_timeouts"] = log_text(log).count("sqlstate=57014")

        # C: checkpoint write statement timeout.
        counts_c = counts()
        python, log = day100.scenario_process(
            "c",
            env_for(
                app_password,
                redis_password,
                statement="1000",
                lock="800",
                idle="1500",
                checkpoint="3",
                checkpoint_once="1",
            ),
        )
        opened = issue_ticket(jwt_secret, capture, conversations["c"], *primary)
        proxy.remember(str(opened["ticket"]), "ok")
        holder = {}

        def run_c() -> None:
            try:
                holder["status"], holder["body"] = day100.call_python(str(opened["ticket"]), conversations["c"], 20)
            except Exception as exc:
                holder["error"] = exc.__class__.__name__

        thread_c = threading.Thread(target=run_c)
        thread_c.start()
        during_c = wait_activity("pg_sleep", 8)
        thread_c.join(8)
        text_c = log_text(log)
        results["c"] = {
            "request_id": opened["request_id"],
            "during": during_c,
            "http": holder,
            "grant": day100.grant_state(str(opened["request_id"])),
            "sqlstate_57014": "sqlstate=57014" in text_c,
            "checkpoint_failed": "checkpoint 事务失败" in text_c,
            "counts_before": counts_c,
            "counts_after": counts(),
            "activity_after": activity(),
        }
        day100.finish(capture, opened)
        results["c_stop"] = day100.drain(python, 15)
        python = None

        # D: lock timeout on retrieval.
        python, log = day100.scenario_process(
            "d",
            env_for(app_password, redis_password, statement="1000", lock="800", idle="1500"),
        )
        lock_done = threading.Event()

        def lock_table() -> None:
            try:
                psql(
                    "begin; lock table agent.knowledge_chunk in access exclusive mode; select pg_sleep(4); rollback;"
                )
            finally:
                lock_done.set()

        threading.Thread(target=lock_table).start()
        admin_sleep = wait_admin_sleep(8)
        opened = issue_ticket(jwt_secret, capture, conversations["d"], *primary)
        proxy.remember(str(opened["ticket"]), "ok")
        holder_d: dict[str, object] = {}

        def run_d() -> None:
            holder_d["status"], holder_d["body"] = day100.call_python(str(opened["ticket"]), conversations["d"], 20)

        thread_d = threading.Thread(target=run_d)
        thread_d.start()
        during_d = wait_activity("knowledge_chunk", 6)
        thread_d.join(12)
        status_d = int(holder_d.get("status") or 0)
        body_d = str(holder_d.get("body") or "")
        text_d = log_text(log)
        lock_done.wait(8)
        opened2 = issue_ticket(jwt_secret, capture, conversations["d2"], *primary)
        proxy.remember(str(opened2["ticket"]), "ok")
        status_d2, body_d2 = day100.call_python(str(opened2["ticket"]), conversations["d2"], 20)
        results["d"] = {
            "request_id": opened["request_id"],
            "admin_sleep": admin_sleep,
            "during": during_d,
            "http": status_d,
            "body_failed": "run_failed" in body_d,
            "sqlstate_55P03": "sqlstate=55P03" in text_d,
            "lock_not_available": "LockNotAvailable" in text_d,
            "grant": day100.grant_state(str(opened["request_id"])),
            "follow_http": status_d2,
            "follow_completed": "run_completed" in body_d2,
            "follow_grant": day100.grant_state(str(opened2["request_id"])),
            "activity_after": activity(),
        }
        day100.finish(capture, opened)
        day100.finish(capture, opened2)
        results["d_stop"] = day100.drain(python, 15)
        python = None

        # E: idle in transaction on a real pooled session.
        python, log = day100.scenario_process(
            "e",
            env_for(app_password, redis_password, statement="1000", lock="800", idle="1500"),
        )
        holder = {}

        def run_idle() -> None:
            try:
                holder["body"] = idle_probe(3)
            except Exception as exc:
                holder["error"] = exc.__class__.__name__

        thread_e = threading.Thread(target=run_idle)
        thread_e.start()
        during_e = wait_activity("idle in transaction", 4)
        thread_e.join(8)
        results["e"] = {"during": during_e, "http": holder, "activity_after": activity()}
        results["e_stop"] = day100.drain(python, 15)
        python = None

        # F: statement timeout while uvicorn is stopping.
        python, log = day100.scenario_process(
            "f",
            env_for(
                app_password,
                redis_password,
                statement="3000",
                lock="800",
                idle="1500",
                retrieval="4",
            ),
        )
        opened = issue_ticket(jwt_secret, capture, conversations["f"], *primary)
        proxy.remember(str(opened["ticket"]), "ok")

        def run_f() -> None:
            try:
                day100.call_python(str(opened["ticket"]), conversations["f"], 20)
            except Exception:
                return

        threading.Thread(target=run_f).start()
        during_f = wait_activity("pg_sleep", 8)
        stopped = day100.drain(python, 15)
        python = None
        text_f = log_text(log)
        results["f"] = {
            "request_id": opened["request_id"],
            "during": during_f,
            "stop": stopped,
            "asgi_cancel": "knowledge qa asgi task cancelled" in text_f,
            "sqlstate_57014": "sqlstate=57014" in text_f,
            "close_after_workers": day100.order_after(log, "知识问答工作线程已结束", "开始关闭基础设施"),
            "close_count": day100.count_marker(log, "开始关闭基础设施"),
            "refuse_count": day100.count_marker(log, "拒绝关闭连接池"),
            "grant": day100.grant_state(str(opened["request_id"])),
            "activity_after": activity(),
            "gone": process_gone(stopped["pid"]) if isinstance(stopped, dict) else None,
        }
        day100.finish(capture, opened)

        # H: timeout inside the consume and recall transaction.
        counts_h = counts()
        python, log = day100.scenario_process(
            "h",
            env_for(
                app_password,
                redis_password,
                statement="1000",
                lock="800",
                idle="1500",
                recall="3",
            ),
        )
        opened = issue_ticket(jwt_secret, capture, conversations["h"], *primary)
        proxy.remember(str(opened["ticket"]), "ok")
        holder_h: dict[str, object] = {}

        def run_h() -> None:
            holder_h["status"], holder_h["body"] = day100.call_python(str(opened["ticket"]), conversations["h"], 20)

        thread_h = threading.Thread(target=run_h)
        thread_h.start()
        during_h = wait_activity("pg_sleep", 8)
        thread_h.join(12)
        status_h = int(holder_h.get("status") or 0)
        body_h = str(holder_h.get("body") or "")
        text_h = log_text(log)
        results["h"] = {
            "request_id": opened["request_id"],
            "http": status_h,
            "during": during_h,
            "body": body_h[:180],
            "sqlstate_57014": "sqlstate=57014" in text_h,
            "graph": "knowledge qa node returned" in text_h,
            "grant": day100.grant_state(str(opened["request_id"])),
            "counts_before": counts_h,
            "counts_after": counts(),
            "activity_after": activity(),
        }
        day100.finish(capture, opened)
        results["h_stop"] = day100.drain(python, 15)
        python = None
        results["after"] = counts()
        results["activity_final"] = activity()
        results["preserved_after"] = int(
            psql(
                "select count(*) from auth.authorization_request where status = 'issued' "
                "and request_id not like 'day101%' and created_at + interval '15 minutes' <= clock_timestamp()"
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
        capture.close()
        proxy.close()
        day99._stop_listener(day100.JAVA_PORT)
    results["directed"] = run_directed()
    results["production_container_stable"] = shadow_budget.apply_production_observation(
        results, production_before, production_snapshot()
    )
    text = scrub(
        json.dumps(results, ensure_ascii=False, indent=2, default=str),
        [app_password, business_password, authorizer_password, redis_password, jwt_secret],
    )
    (LOGS / "day101_results.json").write_text(text, encoding="utf-8")
    (ROOT / "database" / "postgres" / "migrations" / "authorization" / "day101_results.json").write_text(
        text, encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "error": results.get("runner_error"),
                "a_http": results.get("a", {}).get("http") if isinstance(results.get("a"), dict) else None,
                "b": results.get("b", {}).get("sqlstate_57014") if isinstance(results.get("b"), dict) else None,
                "g_http": results.get("g", {}).get("http") if isinstance(results.get("g"), dict) else None,
                "c": results.get("c", {}).get("sqlstate_57014") if isinstance(results.get("c"), dict) else None,
                "d": results.get("d", {}).get("sqlstate_55P03") if isinstance(results.get("d"), dict) else None,
                "e": results.get("e", {}).get("http") if isinstance(results.get("e"), dict) else None,
                "f_close": results.get("f", {}).get("close_after_workers") if isinstance(results.get("f"), dict) else None,
                "h_grant": results.get("h", {}).get("grant", {}).get("status") if isinstance(results.get("h"), dict) else None,
                "directed": results.get("directed", {}).get("returncode") if isinstance(results.get("directed"), dict) else None,
                "production_database_observation": results.get("production_database_observation"),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
