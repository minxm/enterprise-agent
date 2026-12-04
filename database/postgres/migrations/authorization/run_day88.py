"""Day88: revoked ticket cannot write memory on the real shadow.

Uses the day83 shadow Postgres and Redis. Does not open production ports,
flush Redis, or delete a volume.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path

import run_day85 as day

HERE = Path(__file__).resolve().parent


def counts() -> dict[str, int]:
    return {
        "memory_item": int(day.psql("select count(*) from agent.memory_item")),
        "memory_audit": int(day.psql("select count(*) from agent.memory_audit")),
    }


def rollbacks() -> int:
    return int(day.psql("select xact_rollback from pg_stat_database where datname = current_database()"))


def version_of(memory_id: str) -> str:
    safe = memory_id.replace("'", "")
    return day.psql(f"select coalesce(max(version), -1)::text from agent.memory_item where id = '{safe}'::uuid")


def context_count(grant_id: str) -> str:
    safe = grant_id.replace("'", "")
    return day.psql(
        "select count(*) from auth.transaction_context where grant_id = '" + safe + "'::uuid"
    )


def capture_ticket(gate: day.Gate, token: str, request_id: str, content: str):
    gate.hold()
    box: dict[str, tuple[int, object]] = {}

    def call() -> None:
        box["result"] = day.api(token, request_id, content)

    worker = threading.Thread(target=call)
    worker.start()
    return gate.wait_ticket(25), worker


def main() -> int:
    if day.PG_PORT == 5432 or day.REDIS_PORT == 6379 or day.DB == "enterprise":
        raise RuntimeError("refusing production")
    for port in (day.JAVA, day.PYTHON, day.PROXY):
        if day.listener_pid(port) is not None:
            raise RuntimeError(f"port {port} is already in use")
    day.unpause(day.PG_CONTAINER)
    day.unpause(day.REDIS_CONTAINER)
    python_log = HERE / "day85_python.log"
    if python_log.exists():
        python_log.unlink()
    shadow = day.bootstrap_shadow()
    stamp = datetime.now().strftime("%H%M%S")
    control_request = f"day88-control-{stamp}"
    revoke_request = f"day88-revoke-{stamp}"
    reuse_request = f"day88-reuse-{stamp}"
    before = counts()
    gate = day.Gate()
    proxy = day.serve_proxy(gate)
    internal = __import__("secrets").token_urlsafe(32)
    java = None
    python = None
    report: dict[str, object] = {"before": before}
    try:
        java = day.start_java(shadow, internal)
        python = day.start_python(shadow, internal, pause_seconds=0)
        ready = day.wait_ready(java, python)
        report["processes_ready"] = ready
        if not ready:
            raise RuntimeError("shadow processes did not start")
        token = day.login()
        created_status, created_body = day.api(token, control_request, "day88 first memory")
        created = day.public_body(created_body)
        after_create = counts()
        memory_id = str(created.get("id") or "")
        report["created"] = {
            "http": created_status,
            "version": created.get("version"),
            "grant": day.status_of(control_request),
            "counts": after_create,
            "stored_version": version_of(memory_id) if memory_id else "",
        }
        ticket, worker = capture_ticket(gate, token, revoke_request, "day88 revoked write")
        if ticket is None:
            raise RuntimeError("ticket was not captured")
        grant_id = day.grant_of(revoke_request)
        revoked = day.revoke(shadow["agent_authorizer"], grant_id)
        rollbacks_before = rollbacks()
        denied_status, denied_body = day.python_write(internal, ticket, "day88 revoked write")
        replay_status, replay_body = day.python_write(internal, ticket, "day88 revoked replay")
        rollbacks_after = rollbacks()
        after_denial = counts()
        gate.release()
        worker.join(30)
        reused_status, reused_body = day.api(token, reuse_request, "day88 pool reuse")
        reused = day.public_body(reused_body)
        after_reuse = counts()
        report["revoked_write"] = {
            "revoked": revoked,
            "grant": day.status_of(revoke_request),
            "python_http": denied_status,
            "message": day.public_body(denied_body).get("message"),
            "replay_http": replay_status,
            "replay_message": day.public_body(replay_body).get("message"),
            "counts_after_create": after_create,
            "counts_after_denial": after_denial,
            "stored_version": version_of(memory_id) if memory_id else "",
            "context_rows": context_count(grant_id),
            "rollback_delta": rollbacks_after - rollbacks_before,
            "reuse_http": reused_status,
            "reuse_version": reused.get("version"),
            "reuse_grant": day.status_of(reuse_request),
            "counts_after_reuse": after_reuse,
        }
        denial = report["revoked_write"]
        created_ok = (
            created_status == 200
            and created.get("version") == 1
            and after_create["memory_item"] == before["memory_item"] + 1
            and after_create["memory_audit"] == before["memory_audit"] + 1
            and report["created"]["stored_version"] == "1"
        )
        denied_ok = (
            revoked
            and denial["grant"] == "revoked"
            and denied_status == 403
            and replay_status == 401
            and after_denial == after_create
            and denial["stored_version"] == "1"
            and denial["context_rows"] == "0"
            and denial["rollback_delta"] >= 1
            and "select" not in str(denial["message"])
        )
        reuse_ok = (
            reused_status == 200
            and reused.get("version") == 1
            and denial["reuse_grant"] == "consumed"
            and after_reuse["memory_item"] == after_denial["memory_item"] + 1
            and after_reuse["memory_audit"] == after_denial["memory_audit"] + 1
        )
        report["passed"] = bool(created_ok and denied_ok and reuse_ok)
    except Exception as exc:
        report["passed"] = False
        report["error"] = type(exc).__name__
    finally:
        gate.release()
        day.stop(python)
        day.stop(java)
        proxy.shutdown()
    (HERE / "day88_results.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    print(json.dumps({"passed": report.get("passed"), "error": report.get("error"), "revoked_write": report.get("revoked_write"), "created": report.get("created")}, ensure_ascii=False))
    return 0 if report.get("passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
