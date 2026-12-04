"""Day102: one database deadline per Knowledge QA request, plus checkpoint audit.

Shadow PostgreSQL, shadow Redis, real Java grant mode, and real Python pools.
This runner does not migrate, flush, or delete rows.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import urllib.request
from pathlib import Path
from uuid import uuid4

import shadow_budget
import run_day100_shutdown as day100
import run_day101_sql_timeout as day101
import run_day99_grant_loss as day99
from run_day95_shutdown import DB, PORT, ROOT, counts, process_gone, production_snapshot, psql, scrub, stop

day100.JAVA_PORT = 18181
day100.PROXY_PORT = 18182
day100.MODEL_PORT = 18185
day100.PYTHON_PORT = 18186
day100.CAPTURE_PORT = 18187
day100.LOGS = ROOT / "agent-python" / "tests" / "_day102_logs"
LOGS = day100.LOGS
HISTORICAL_THREAD = (
    "kq:11111111-1111-4111-8111-111111111111:"
    "a8e2c186-f2dc-4b6c-8315-c65ad80c3518"
)


def env_for(app_password: str, redis_password: str, **overrides: str) -> dict[str, str]:
    env = day101.env_for(
        app_password,
        redis_password,
        statement=overrides.get("statement", "10000"),
        lock=overrides.get("lock", "3000"),
        idle=overrides.get("idle", "10000"),
        retrieval=overrides.get("retrieval", "0"),
        retrieval_once=overrides.get("retrieval_once", "0"),
        checkpoint=overrides.get("checkpoint", "0"),
        checkpoint_once=overrides.get("checkpoint_once", "0"),
    )
    env["BUILD_VERSION"] = "day102"
    env["DAY102_DB_PROBE"] = "1"
    env["POSTGRES_REQUEST_BUDGET_MS"] = overrides.get("request_budget", "10000")
    return env


def issue(secret: str, capture: day99.Capture, conversation: str, tenant: str, actor: str) -> dict[str, object]:
    request_id = "day102" + secrets.token_hex(8)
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


def post_probe(tenant: str, sleeps: list[float], retry: bool = False) -> dict[str, object]:
    body = json.dumps({"tenant_id": tenant, "sleeps": sleeps, "retry_last": retry}).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{day100.PYTHON_PORT}/internal/v1/day102/statements",
        data=body,
        headers={"Content-Type": "application/json", "X-Agent-Token": day100.TOKEN},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode())


def activity() -> list[str]:
    text = psql(
        "select pid::text || '|' || coalesce(state, '') || '|' || coalesce(xact_start::text, '') || '|' || "
        "coalesce(query_start::text, '') || '|' || left(regexp_replace(coalesce(query, ''), '\\s+', ' ', 'g'), 160) "
        "from pg_stat_activity where datname = 'day83_auth_shadow' and application_name like '%build=day102%' "
        "order by pid"
    )
    return [line for line in text.splitlines() if line.strip()]


def writes_for(thread_id: str) -> list[str]:
    text = psql(
        "select checkpoint_id || '|' || task_id || '|' || idx::text || '|' || channel || '|' || task_path "
        f"from agent.checkpoint_writes where thread_id = '{thread_id}' order by checkpoint_id, task_id, idx"
    )
    return [line for line in text.splitlines() if line.strip()]


def interesting(path: Path) -> list[str]:
    if not path.exists():
        return []
    kept = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if any(marker in line for marker in ("db budget", "checkpoint write stopped", "sqlstate=", "开始关闭", "知识问答工作线程")):
            kept.append(line[:320])
    return kept


def main() -> None:
    day101.activity = activity
    day100.patch_day99_ports()
    for port in (day100.JAVA_PORT, day100.PROXY_PORT, day100.MODEL_PORT, day100.PYTHON_PORT, day100.CAPTURE_PORT):
        if day100.port_busy(port):
            raise RuntimeError(f"test port {port} is already in use")
    identity = day100.assert_shadow()
    redis_password = identity.pop("redis_password")
    production_before = production_snapshot()
    before = counts()
    users = day100.active_users()
    primary, secondary = day100.pick_tenants(users)
    if secondary is None:
        raise RuntimeError("shadow needs two tenants")
    app_password = secrets.token_hex(18)
    business_password = secrets.token_hex(18)
    authorizer_password = secrets.token_hex(18)
    psql(f"ALTER ROLE agent_app PASSWORD '{app_password}'")
    psql(f"ALTER ROLE business_app PASSWORD '{business_password}'")
    psql(f"ALTER ROLE agent_authorizer PASSWORD '{authorizer_password}'")
    conversations = {name: str(uuid4()) for name in ("a", "d", "f", "h1", "h2")}
    owners = {"a": primary, "d": primary, "f": primary, "h1": primary, "h2": secondary}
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
            "MINIO_ACCESS_KEY": "day102",
            "MINIO_SECRET_KEY": "day102",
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
        "historical_writes": writes_for(HISTORICAL_THREAD),
        "primary": {"tenant": primary[0], "actor": primary[1]},
        "secondary": {"tenant": secondary[0], "actor": secondary[1]},
    }
    python = None
    try:
        if not day99.wait_java(java):
            raise RuntimeError("java did not become ready")
        java_text = (LOGS / "java.log").read_text(encoding="utf-8", errors="replace")
        results["java_grant_mode"] = "memory authorization mode=grant" in java_text
        results["java_no_migration"] = "未执行迁移" in java_text

        def one(name: str, tenant: tuple[str, str]) -> dict[str, object]:
            opened = issue(jwt_secret, capture, conversations[name], *tenant)
            proxy.remember(str(opened["ticket"]), "ok")
            status, body = day100.call_python(str(opened["ticket"]), conversations[name], 25)
            grant = day100.grant_state(str(opened["request_id"]))
            day100.finish(capture, opened)
            return {"request_id": opened["request_id"], "http": status, "body": body[:240], "grant": grant}

        python, log = day100.scenario_process("a", env_for(app_password, redis_password))
        results["a"] = one("a", primary)
        results["a_lines"] = interesting(log)
        results["a_counts"] = counts()
        results["a_stop"] = day100.drain(python, 15)
        python = None

        python, log = day100.scenario_process(
            "probe",
            env_for(app_password, redis_password, statement="1000", lock="800", idle="1500", request_budget="1500"),
        )
        results["b"] = post_probe(primary[0], [0.6, 0.6, 0.6])
        results["e"] = post_probe(primary[0], [1.2], retry=True)
        results["g"] = post_probe(primary[0], [0.1])
        holder: dict[str, object] = {}

        def side(key: str, tenant: str) -> None:
            try:
                holder[key] = post_probe(tenant, [0.2])
            except Exception as exc:
                holder[key] = {"error": exc.__class__.__name__}

        left = threading.Thread(target=side, args=("h1", primary[0]))
        right = threading.Thread(target=side, args=("h2", secondary[0]))
        left.start()
        right.start()
        left.join(20)
        right.join(20)
        results["h"] = holder
        results["probe_lines"] = interesting(log)
        results["probe_stop"] = day100.drain(python, 15)
        python = None

        thread_d = f"kq:{primary[0]}:{conversations['d']}"
        before_d = writes_for(thread_d)
        counts_d = counts()
        python, log = day100.scenario_process(
            "d",
            env_for(
                app_password,
                redis_password,
                statement="1000",
                lock="800",
                idle="1500",
                request_budget="10000",
                checkpoint="3",
                checkpoint_once="1",
            ),
        )
        opened = issue(jwt_secret, capture, conversations["d"], *primary)
        proxy.remember(str(opened["ticket"]), "ok")
        status_d, body_d = day100.call_python(str(opened["ticket"]), conversations["d"], 20)
        day100.finish(capture, opened)
        results["d"] = {
            "request_id": opened["request_id"],
            "thread_id": thread_d,
            "http": status_d,
            "body": body_d[:240],
            "grant": day100.grant_state(str(opened["request_id"])),
            "writes_before": before_d,
            "writes_after": writes_for(thread_d),
            "counts_before": counts_d,
            "counts_after": counts(),
            "lines": interesting(log),
            "activity_after": activity(),
        }
        results["d_stop"] = day100.drain(python, 15)
        python = None

        python, log = day100.scenario_process(
            "f",
            env_for(
                app_password,
                redis_password,
                statement="3000",
                lock="800",
                idle="1500",
                request_budget="10000",
                retrieval="4",
            ),
        )
        opened = issue(jwt_secret, capture, conversations["f"], *primary)
        proxy.remember(str(opened["ticket"]), "ok")

        def run_f() -> None:
            try:
                day100.call_python(str(opened["ticket"]), conversations["f"], 20)
            except Exception:
                return

        threading.Thread(target=run_f).start()
        during = day101.wait_activity("pg_sleep", 8)
        stopped = day100.drain(python, 15)
        python = None
        text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
        results["f"] = {
            "request_id": opened["request_id"],
            "during": during,
            "stop": stopped,
            "asgi_cancel": "knowledge qa asgi task cancelled" in text,
            "sqlstate_57014": "sqlstate=57014" in text,
            "close_after_workers": day100.order_after(log, "知识问答工作线程已结束", "开始关闭基础设施"),
            "close_count": day100.count_marker(log, "开始关闭基础设施"),
            "refuse_count": day100.count_marker(log, "拒绝关闭连接池"),
            "grant": day100.grant_state(str(opened["request_id"])),
            "gone": process_gone(stopped["pid"]) if isinstance(stopped, dict) else None,
            "lines": interesting(log),
        }
        day100.finish(capture, opened)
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
        day99._stop_listener(day100.JAVA_PORT)
    results["production_container_stable"] = shadow_budget.apply_production_observation(
        results, production_before, production_snapshot()
    )
    text = scrub(
        json.dumps(results, ensure_ascii=False, indent=2, default=str),
        [app_password, business_password, authorizer_password, redis_password, jwt_secret],
    )
    (LOGS / "day102_results.json").write_text(text, encoding="utf-8")
    print(
        json.dumps(
            {
                "error": results.get("runner_error"),
                "a_http": results.get("a", {}).get("http") if isinstance(results.get("a"), dict) else None,
                "b_results": results.get("b", {}).get("results") if isinstance(results.get("b"), dict) else None,
                "e_token": results.get("e", {}).get("budget", {}).get("token") if isinstance(results.get("e"), dict) else None,
                "g_token": results.get("g", {}).get("budget", {}).get("token") if isinstance(results.get("g"), dict) else None,
                "d_writes": len(results.get("d", {}).get("writes_after", [])) if isinstance(results.get("d"), dict) else None,
                "f_close": results.get("f", {}).get("close_after_workers") if isinstance(results.get("f"), dict) else None,
                "production_database_observation": results.get("production_database_observation"),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
