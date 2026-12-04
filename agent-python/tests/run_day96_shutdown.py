"""Day96: a legal worker wait lets the hold finish before the pools close.

The model node is the Day95 controlled hold. Windows stop is CTRL_BREAK_EVENT.
Day103 refuses a join shorter than the derived wait, so this runner no longer
asks for a 1 second join. A 6 second hold finishes inside the derived wait, the
worker returns, and the pools close. The short-join path that keeps pools open
stays in the worker-lifecycle unit test. This runner does not migrate.
"""

from __future__ import annotations

import json
import threading
import time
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
    secrets,
    start_stub,
    start_uvicorn,
    stop,
    stream_request,
    wait_log,
)

ROOT = Path(__file__).resolve().parents[2]


def relevant() -> list[dict[str, str]]:
    return [row for row in activity() if "build=day96" in row["application_name"]]


def wait_clear(timeout: float = 15) -> list[dict[str, str]]:
    deadline = time.time() + timeout
    rows = relevant()
    while rows and time.time() < deadline:
        time.sleep(0.2)
        rows = relevant()
    return rows


def public(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    return [
        {
            "pid": row["pid"],
            "state": row["state"],
            "pool": "checkpoint" if "pool=checkpoint" in row["application_name"] else "agent",
            "pg_sleep": row["pg_sleep"],
            "datname": row["datname"],
        }
        for row in rows
    ]


def env_for(
    app_password: str,
    redis_password: str,
    java_base: str,
    hold: float,
    mode: str = "query",
) -> dict[str, str]:
    env = child_env(app_password, redis_password, java_base, hold)
    env["BUILD_VERSION"] = "day96"
    env["DAY96_HOLD_MODE"] = mode
    shadow_budget.finalize_env(env)
    return env


def launch(port: int, env: dict[str, str], log: Path, graceful: int) -> object:
    return start_uvicorn(port, env, log, graceful)


def run_within(app_password: str, redis_password: str, java_base: str, logs: Path) -> dict[str, object]:
    wait_clear()
    log = logs / "within.log"
    process = launch(18121, env_for(app_password, redis_password, java_base, 3), log, 1)
    captured: dict[str, object] = {"error": ""}

    def reader() -> None:
        try:
            connection, response = stream_request(18121, str(uuid4()), 20)
            try:
                response.read()
            finally:
                connection.close()
        except Exception as exc:
            captured["error"] = exc.__class__.__name__

    try:
        if not wait_log(log, "Application startup complete.", process, 30):
            return {"started": False}
        if "未执行迁移" not in log.read_text(encoding="utf-8", errors="replace"):
            return {"migration_log": False}
        thread = threading.Thread(target=reader)
        thread.start()
        if not wait_log(log, "day95 qa node holding", process, 10):
            thread.join(2)
            return {"holding": False}
        stop(process)
        thread.join(20)
        code = shadow_budget.await_exit(process, 45, "within")
        text = log.read_text(encoding="utf-8", errors="replace")
        return {
            "asgi_cancelled": "knowledge qa asgi task cancelled" in text,
            "wait_timeout": "知识问答工作线程等待超时" in text,
            "node_before_pool_close": text.find("day95 qa node finished") < text.find("开始关闭基础设施") and "day95 qa node finished" in text,
            "worker_before_pool_close": text.find("knowledge qa worker finished") < text.find("开始关闭基础设施"),
            "pools_closed": "开始关闭基础设施" in text and "基础设施关闭调用已结束" in text,
            "shutdown_complete": "Application shutdown complete." in text,
            "process_exited": process_gone(process.pid),
            "exit_code": code,
            "os_pid": process.pid,
            "pools_after": wait_clear() == [],
            "client_error": captured["error"],
        }
    finally:
        if process.poll() is None:
            process.kill()


def run_over(app_password: str, redis_password: str, java_base: str, logs: Path) -> dict[str, object]:
    wait_clear()
    log = logs / "over.log"
    process = launch(18122, env_for(app_password, redis_password, java_base, 6), log, 1)
    captured: dict[str, object] = {"error": ""}

    def reader() -> None:
        try:
            connection, response = stream_request(18122, str(uuid4()), 20)
            try:
                response.read()
            finally:
                connection.close()
        except Exception as exc:
            captured["error"] = exc.__class__.__name__

    try:
        if not wait_log(log, "Application startup complete.", process, 30):
            return {"started": False}
        thread = threading.Thread(target=reader)
        thread.start()
        if not wait_log(log, "business_backend=", process, 10):
            thread.join(2)
            return {"holding": False}
        during = public(relevant())
        stop(process)
        if not wait_log(log, "Application shutdown complete.", process, 45):
            thread.join(2)
            return {"shutdown_complete": False, "during": during}
        code = shadow_budget.await_exit(process, 45, "over")
        thread.join(5)
        text = log.read_text(encoding="utf-8", errors="replace")
        shutdown_at = text.find("Application shutdown complete.")
        leaving_at = text.find("day95 qa node leaving")
        timeout_at = text.find("知识问答工作线程等待超时")
        worker_at = text.find("knowledge qa worker finished")
        return {
            "asgi_cancelled": "knowledge qa asgi task cancelled" in text,
            "wait_timeout": "知识问答工作线程等待超时" in text,
            "strategy_logged": "退出策略=保持连接池打开" in text and "daemon=False" in text,
            "cancel_requested": "已请求取消本进程活动语句" in text,
            "drain_observed": "knowledge qa drain observed" in text,
            "leaving_before_pool_close": text.find("day95 qa node leaving") != -1
            and text.find("day95 qa node leaving") < text.find("开始关闭基础设施"),
            "worker_before_pool_close": worker_at != -1 and text.find("开始关闭基础设施") != -1 and worker_at < text.find("开始关闭基础设施"),
            "pools_closed_after_worker": "基础设施关闭调用已结束" in text and "连接池未关闭" not in text,
            "timeout_before_leaving": timeout_at != -1 and leaving_at != -1 and timeout_at < leaving_at,
            "shutdown_after_pool_close": shutdown_at != -1 and text.find("基础设施关闭调用已结束") != -1 and text.find("基础设施关闭调用已结束") < shutdown_at,
            "activity_during": during,
            "process_exited_after_wait": process_gone(process.pid),
            "exit_code": code,
            "os_pid": process.pid,
            "pools_after_exit": wait_clear() == [],
            "pool_closed_error": "PoolClosed" in text,
            "client_error": captured["error"],
        }
    finally:
        if process.poll() is None:
            process.kill()


def run_sleep(app_password: str, redis_password: str, java_base: str, logs: Path) -> dict[str, object]:
    """Python sleep is not a SQL cancel. The derived wait is long enough for it to return."""
    wait_clear()
    log = logs / "sleep.log"
    process = launch(18125, env_for(app_password, redis_password, java_base, 6, "sleep"), log, 1)
    try:
        if not wait_log(log, "Application startup complete.", process, 30):
            return {"started": False}
        holder: dict[str, object] = {}

        def reader() -> None:
            try:
                connection, response = stream_request(18125, str(uuid4()), 20)
                holder["connection"] = connection
                response.read()
            except Exception:
                return

        thread = threading.Thread(target=reader)
        thread.start()
        try:
            if not wait_log(log, "business_backend=", process, 10):
                return {"holding": False}
            during = public(relevant())
            stop(process)
            if not wait_log(log, "Application shutdown complete.", process, 45):
                return {"shutdown_complete": False}
            alive = process.poll() is None
            still_there = {row["pid"] for row in relevant()}
            code = shadow_budget.await_exit(process, 45, "sleep")
        finally:
            connection = holder.get("connection")
            if connection is not None:
                connection.close()  # type: ignore[attr-defined]
            thread.join(3)
        text = log.read_text(encoding="utf-8", errors="replace")
        return {
            "asgi_cancelled": "knowledge qa asgi task cancelled" in text,
            "wait_timeout": "知识问答工作线程等待超时" in text,
            "no_active_query_to_cancel": "没有可取消的本进程活动语句" in text,
            "pools_skipped": "连接池未关闭" in text and "开始关闭基础设施" not in text,
            "thread_did_not_return": "day95 qa node leaving" not in text and "knowledge qa worker finished" not in text,
            "alive_after_lifespan_with_backend": alive and bool(still_there),
            "activity_during": during,
            "process_exited": process_gone(process.pid),
            "exit_code": code,
            "os_pid": process.pid,
            "pools_after_exit": wait_clear() == [],
        }
    finally:
        if process.poll() is None:
            process.kill()


def run_two(app_password: str, redis_password: str, java_base: str, logs: Path) -> dict[str, object]:
    wait_clear()
    idle_env = env_for(app_password, redis_password, java_base, 0.4)
    busy_env = env_for(app_password, redis_password, java_base, 8)
    idle = launch(18123, idle_env, logs / "idle.log", 1)
    busy = launch(18124, busy_env, logs / "busy.log", 1)
    connection = None
    try:
        if not wait_log(logs / "idle.log", "Application startup complete.", idle, 30):
            return {"started": False}
        if not wait_log(logs / "busy.log", "Application startup complete.", busy, 30):
            return {"started": False}
        holder: dict[str, object] = {}

        def reader() -> None:
            try:
                conn, response = stream_request(18124, str(uuid4()), 30)
                holder["connection"] = conn
                response.read()
            except Exception:
                return

        thread = threading.Thread(target=reader)
        thread.start()
        if not wait_log(logs / "busy.log", "business_backend=", busy, 10):
            return {"holding": False}
        connection = holder.get("connection")
        before = relevant()
        busy_pids = {row["pid"] for row in before if row["pg_sleep"]}
        stop(idle)
        shadow_budget.await_exit(idle, 45, "two-idle")
        after = relevant()
        after_sleep = {row["pid"] for row in after if row["pg_sleep"]}
        ready = http_ready(18124)
        stop(busy)
        if connection is not None:
            connection.close()  # type: ignore[attr-defined]
        shadow_budget.await_exit(busy, 45, "two-busy")
        thread.join(5)
        return {
            "idle_exited": process_gone(idle.pid),
            "busy_sleep_remained": bool(busy_pids) and busy_pids <= after_sleep,
            "busy_ready": ready == 200,
            "busy_exited": process_gone(busy.pid),
            "pools_after": wait_clear() == [],
            "during": public(before),
            "after_idle_stop": public(after),
        }
    finally:
        for process in (idle, busy):
            if process.poll() is None:
                stop(process)
                try:
                    shadow_budget.await_exit(process, 45, "two-leftover")
                except Exception:
                    process.kill()
        if connection is not None:
            connection.close()  # type: ignore[attr-defined]


def main() -> None:
    identity = assert_shadow()
    redis_password = identity.pop("redis_password")
    before = counts()
    production_before = production_snapshot()
    app_password = secrets.token_urlsafe(18)
    psql(f"ALTER ROLE agent_app PASSWORD '{app_password}'")
    logs = ROOT / "agent-python" / "tests" / "_day96_logs"
    if logs.exists():
        for child in logs.iterdir():
            child.unlink()
    logs.mkdir(exist_ok=True)
    server, java_base = start_stub()
    results: dict[str, object] = {
        "identity": identity,
        "app_env": "prod",
        "stop_signal": "CTRL_BREAK_EVENT",
        "before": before,
        "production_before": production_before,
    }
    try:
        results["within"] = run_within(app_password, redis_password, java_base, logs)
        results["over"] = run_over(app_password, redis_password, java_base, logs)
        results["sleep"] = run_sleep(app_password, redis_password, java_base, logs)
        results["two"] = run_two(app_password, redis_password, java_base, logs)
    finally:
        server.shutdown()
        after = counts()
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
            shadow_budget.budget_for_env(env_for(app_password, redis_password, "http://127.0.0.1:9", 0))
        )
        results["shutdown_exits"] = shadow_budget.take_exits()
        text = json.dumps(results, ensure_ascii=False, indent=2).replace(app_password, "***").replace(redis_password, "***")
        (ROOT / "database" / "postgres" / "migrations" / "authorization" / "day96_results.json").write_text(text, encoding="utf-8")
    required = [
        results["within"].get("asgi_cancelled") is True,
        results["within"].get("wait_timeout") is False,
        results["within"].get("node_before_pool_close") is True,
        results["within"].get("pools_closed") is True,
        results["within"].get("process_exited") is True,
        results["within"].get("pools_after") is True,
        results["over"].get("asgi_cancelled") is True,
        results["over"].get("wait_timeout") is False,
        results["over"].get("strategy_logged") is False,
        results["over"].get("cancel_requested") is False,
        results["over"].get("drain_observed") is True,
        results["over"].get("timeout_before_leaving") is False,
        results["over"].get("leaving_before_pool_close") is True,
        results["over"].get("worker_before_pool_close") is True,
        results["over"].get("pools_closed_after_worker") is True,
        results["over"].get("shutdown_after_pool_close") is True,
        results["over"].get("process_exited_after_wait") is True,
        results["over"].get("pools_after_exit") is True,
        results["over"].get("pool_closed_error") is False,
        results["sleep"].get("asgi_cancelled") is True,
        results["sleep"].get("wait_timeout") is False,
        results["sleep"].get("no_active_query_to_cancel") is False,
        results["sleep"].get("pools_skipped") is False,
        results["sleep"].get("thread_did_not_return") is False,
        results["sleep"].get("process_exited") is True,
        results["sleep"].get("pools_after_exit") is True,
        results["two"].get("idle_exited") is True,
        results["two"].get("busy_sleep_remained") is True,
        results["two"].get("busy_ready") is True,
        results["two"].get("busy_exited") is True,
        results["two"].get("pools_after") is True,
        results["memory_unchanged"] is True,
        results["production_container_stable"] is True,
        results["production_database_observation"] == "unknown",
        results["budget"]["worker_wait_source"] == "derived",
    ]
    if not all(required):
        print(json.dumps({key: results.get(key) for key in ("within", "over", "sleep", "two")}, ensure_ascii=False, indent=2))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
