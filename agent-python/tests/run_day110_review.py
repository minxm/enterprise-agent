"""Live contract-review loop on the isolated stack.

Java on 18080 and Python on 18000 use only 127.0.0.1:55600 / 56400 / 9100.
The script does not read the repository-root .env, does not call an embedding
API, and does not print database passwords or tokens.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
PY_DIR = ROOT / "agent-python"
TESTS = PY_DIR / "tests"
sys.path.insert(0, str(TESTS))

import run_day109_live as live  # noqa: E402
from test_extract import _pdf_pages  # noqa: E402

OUT = TESTS / "_integration" / "day110"
EVIDENCE_PATH = OUT / "evidence.json"
JAVA_LOG_PATH = OUT / "java.log"
PYTHON_LOG_PATH = OUT / "python.log"
TENANT_ID = "4ed1a699-7819-4f6e-a0fc-319d0818ad7a"
OTHER_TENANT_ID = "1f18fbcd-f714-49b3-9be2-b60c723e4327"
OWNER_ID = "30fb5d13-c093-4d5d-ac0c-495731d77cf5"
OTHER_USER_ID = "7859100b-5b12-4880-8add-48acfcfdd81d"
CONTRACT_ID = "1b8f3ce6-17fa-4f4c-81dc-faa27a643422"
READY_FILE_ID = "d964c481-1c03-45f4-b3e6-5f7a5a9726e4"
READY_DOCUMENT_ID = "328e3ab2-5c86-43c9-b339-6d938b8711b1"
PASSWORD = "day109-isolation-pass"
OWNER_CODE = "it109-9fbaa67b"
OTHER_CODE = "it109b-b7066c56"


def scrub(base: dict[str, str]) -> dict[str, str]:
    env = dict(base)
    for name in list(env):
        if name.startswith(("MINIO", "POSTGRES", "REDIS", "SILICONFLOW", "EMBEDDING", "BUSINESS", "AGENT_")):
            env.pop(name, None)
    env.pop("DATABASE_URL", None)
    return env


def port_open(port: int) -> bool:
    probe = socket.socket()
    probe.settimeout(0.4)
    try:
        return probe.connect_ex(("127.0.0.1", port)) == 0
    finally:
        probe.close()


def grant_review_roles() -> None:
    statements = []
    for tenant, user in ((TENANT_ID, OWNER_ID), (OTHER_TENANT_ID, OTHER_USER_ID)):
        statements.append(
            f"""
            insert into business.role (id, tenant_id, code, name)
            select gen_random_uuid(), '{tenant}', 'approver', 'approver'
            where not exists (
                select 1 from business.role where tenant_id = '{tenant}' and code = 'approver'
            );
            insert into business.user_role (user_id, role_id, tenant_id)
            select '{user}', role.id, role.tenant_id
            from business.role role
            where role.tenant_id = '{tenant}' and role.code = 'approver'
              and not exists (
                  select 1 from business.user_role existing
                  where existing.user_id = '{user}' and existing.role_id = role.id
              );
            insert into business.role_permission (role_id, permission_id, tenant_id)
            select role.id, permission.id, role.tenant_id
            from business.role role
            join business.permission permission
              on permission.code in ('contract:submit', 'approval:decide', 'contract:read')
            where role.tenant_id = '{tenant}' and role.code = 'approver'
              and not exists (
                  select 1 from business.role_permission existing
                  where existing.role_id = role.id and existing.permission_id = permission.id
              );
            """
        )
    completed = subprocess.run(
        [str(live.DOCKER), "exec", "-i", live.PG_NAME, "psql", "-U", "it_admin", "-d", "it_day104",
         "-v", "ON_ERROR_STOP=1"],
        input="".join(statements),
        text=True,
        capture_output=True,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip().splitlines()
        raise SystemExit(f"隔离库授权失败 {detail[-1][:180] if detail else completed.returncode}")


def reset_pending_review() -> None:
    """Clear the interrupted attempt left by the previous run on the isolated contract."""
    sql = f"""
    delete from business.approval_audit
    where approval_id in (
        select id from business.approval_task
        where contract_id = '{CONTRACT_ID}' and status = 'pending' and decision is null
    );
    delete from business.approval_task
    where contract_id = '{CONTRACT_ID}' and status = 'pending' and decision is null;
    update business.contract
    set status = 'draft', updated_at = now()
    where id = '{CONTRACT_ID}' and status = 'pending_review';
    """
    completed = subprocess.run(
        [str(live.DOCKER), "exec", "-i", live.PG_NAME, "psql", "-U", "it_admin", "-d", "it_day104",
         "-v", "ON_ERROR_STOP=1"],
        input=sql,
        text=True,
        capture_output=True,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip().splitlines()
        raise SystemExit(f"隔离审批清理失败 {detail[-1][:180] if detail else completed.returncode}")


def rows(connection, sql: str, params: tuple = ()) -> list[tuple]:
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:180]
    if isinstance(body, dict):
        return str(body.get("message") or "")[:180]
    return response.text[:180]


def parse_sse(text: str) -> list[dict]:
    events = []
    current = None
    for line in text.splitlines():
        if line.startswith("event:"):
            current = line.split(":", 1)[1].strip()
        elif line.startswith("data:") and current:
            raw = line.split(":", 1)[1].strip()
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = {"raw": raw[:180]}
            events.append({"event": current, "data": payload})
            current = None
    return events


def public_review(review: dict | None) -> dict | None:
    if not isinstance(review, dict):
        return None
    excerpts = review.get("excerpts") if isinstance(review.get("excerpts"), list) else []
    first = excerpts[0].get("text") if excerpts and isinstance(excerpts[0], dict) else ""
    findings = review.get("findings") if isinstance(review.get("findings"), list) else []
    return {
        "contractId": review.get("contractId"),
        "fileId": review.get("fileId"),
        "versionId": review.get("versionId"),
        "documentId": review.get("documentId"),
        "source": review.get("source"),
        "chunkCount": review.get("chunkCount"),
        "findingCodes": [item.get("code") for item in findings if isinstance(item, dict)],
        "excerptPrefix": str(first)[:80],
    }


def review_event(events: list[dict]) -> dict | None:
    for item in events:
        if item["event"] == "review_ready":
            return item["data"]
    return None


def applied_value(events: list[dict]) -> int | None:
    for item in events:
        if item["event"] == "run_completed":
            value = item["data"].get("applied")
            return value if type(value) is int else None
    return None


def checkpoint_counts(connection, thread_id: str) -> dict[str, int]:
    key = f"kq:{TENANT_ID}:{thread_id}"
    checkpoints = rows(connection, "select count(*) from agent.checkpoints where thread_id = %s", (key,))
    writes = rows(connection, "select count(*) from agent.checkpoint_writes where thread_id = %s", (key,))
    return {"checkpoints": int(checkpoints[0][0]), "writes": int(writes[0][0]), "threadKey": key}


def approval_row(connection, approval_id: str) -> dict:
    found = rows(
        connection,
        """
        select status, decision, version, file_id::text, version_id::text,
               review_result->>'source', review_result->>'documentId',
               review_result->>'contractId', review_result->>'fileId', review_result->>'versionId',
               thread_id::text
        from business.approval_task
        where id = %s
        """,
        (approval_id,),
    )
    if not found:
        return {}
    row = found[0]
    return {
        "status": row[0],
        "decision": row[1],
        "version": row[2],
        "fileId": row[3],
        "versionId": row[4],
        "source": row[5],
        "documentId": row[6],
        "contractId": row[7],
        "reviewFileId": row[8],
        "reviewVersionId": row[9],
        "threadId": row[10],
    }


def contract_status(connection) -> str:
    found = rows(connection, "select status from business.contract where id = %s", (CONTRACT_ID,))
    return found[0][0] if found else ""


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def start_python(env: dict[str, str], log) -> subprocess.Popen:
    return subprocess.Popen(
        [str(PY_DIR / ".venv" / "Scripts" / "python.exe"), "-m", "uvicorn",
         "app.main:app", "--host", "127.0.0.1", "--port", str(live.PYTHON_PORT)],
        cwd=PY_DIR, env=env, stdout=log, stderr=subprocess.STDOUT,
    )


def wait_ready() -> dict:
    return live.wait_http(
        f"http://127.0.0.1:{live.PYTHON_PORT}/api/v1/ready",
        lambda status, body: status == 200 and body.get("status") == "ready",
        90,
    )


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    infra = live.load_env_file(live.ENV_FILE)
    if infra.get("POSTGRES_HOST") != "127.0.0.1" or infra.get("POSTGRES_PORT") != "55600":
        raise SystemExit("PostgreSQL 不是隔离实例")
    if infra.get("POSTGRES_DB") != "it_day104" or infra.get("REDIS_PORT") != "56400":
        raise SystemExit("隔离目标不正确")
    if port_open(live.JAVA_PORT) or port_open(live.PYTHON_PORT):
        raise SystemExit("18080 或 18000 已被占用")
    identifier = live.docker(
        "exec", live.PG_NAME, "psql", "-U", "it_admin", "-d", "it_day104",
        "-Atc", "select system_identifier from pg_control_system()",
    ).stdout.strip()
    if identifier in live.KNOWN_IDENTIFIERS or identifier != "7715270955227738152":
        raise SystemExit("system_identifier 不是隔离库")
    business_app = live.container_env(live.PG_NAME, "BUSINESS_APP_PASSWORD")
    business_migrator = live.container_env(live.PG_NAME, "BUSINESS_MIGRATOR_PASSWORD")
    minio_password = (TESTS / "_integration" / "day109" / "minio.secret").read_text(encoding="utf-8").strip()
    grant_review_roles()
    reset_pending_review()
    internal_token = os.urandom(18).hex()
    jwt_secret = os.urandom(36).hex()
    evidence: dict = {
        "preflight": {
            "postgres": "127.0.0.1:55600/it_day104",
            "redis": "127.0.0.1:56400",
            "minio": "127.0.0.1:9100",
            "systemIdentifier": identifier,
            "rootEnvRead": False,
            "embeddingCalled": False,
        }
    }
    java_log = python_log = None
    java = python = None
    connection = None
    try:
        java_env = scrub(os.environ)
        java_env.update({
            "JAVA_HOME": str(live.JAVA.parent.parent),
            "PATH": str(live.JAVA.parent) + os.pathsep + os.environ.get("PATH", ""),
            "SPRING_PROFILES_ACTIVE": "dev",
            "SERVER_PORT": str(live.JAVA_PORT),
            "JWT_SECRET": jwt_secret,
            "POSTGRES_HOST": "127.0.0.1",
            "POSTGRES_PORT": "55600",
            "POSTGRES_DB": "it_day104",
            "BUSINESS_APP_PASSWORD": business_app,
            "BUSINESS_MIGRATOR_PASSWORD": business_migrator,
            "REDIS_HOST": "127.0.0.1",
            "REDIS_PORT": "56400",
            "REDIS_PASSWORD": infra["REDIS_PASSWORD"],
            "MINIO_ENDPOINT": "http://127.0.0.1:9100",
            "MINIO_ROOT_USER": "itminio",
            "MINIO_ROOT_PASSWORD": minio_password,
            "MINIO_BUCKET": "it-knowledge",
            "AGENT_INTERNAL_TOKEN": internal_token,
            "AGENT_SERVICE_BASE_URL": f"http://127.0.0.1:{live.PYTHON_PORT}",
            "ENTERPRISE_MEMORY_AUTHORIZATION_MODE": "legacy",
        })
        python_env = scrub(os.environ)
        python_env.update({
            "PATH": str(PY_DIR / ".venv" / "Scripts") + os.pathsep + os.environ.get("PATH", ""),
            "AGENT_DISABLE_DOTENV": "1",
            "APP_ENV": "dev",
            "ENTERPRISE_INFRA_ENABLED": "true",
            "MEMORY_AUTHORIZATION_MODE": "legacy",
            "POSTGRES_HOST": "127.0.0.1",
            "POSTGRES_PORT": "55600",
            "POSTGRES_DB": "it_day104",
            "AGENT_APP_PASSWORD": infra["AGENT_APP_PASSWORD"],
            "AGENT_MIGRATOR_PASSWORD": infra["AGENT_MIGRATOR_PASSWORD"],
            "REDIS_HOST": "127.0.0.1",
            "REDIS_PORT": "56400",
            "REDIS_PASSWORD": infra["REDIS_PASSWORD"],
            "AGENT_INTERNAL_TOKEN": internal_token,
            "JAVA_BASE_URL": f"http://127.0.0.1:{live.JAVA_PORT}",
            "PYTHONUNBUFFERED": "1",
        })
        if python_env.get("POSTGRES_PORT") != "55600" or any(name.startswith("MINIO") for name in python_env):
            raise SystemExit("Python 进程环境不正确")
        java_log = open(JAVA_LOG_PATH, "w", encoding="utf-8")
        python_log = open(PYTHON_LOG_PATH, "w", encoding="utf-8")
        java = subprocess.Popen(
            [str(live.MVN), "-q", "spring-boot:run", "-Dspring-boot.run.profiles=dev"],
            cwd=live.JAVA_DIR, env=java_env, stdout=java_log, stderr=subprocess.STDOUT,
        )
        python = start_python(python_env, python_log)
        java_health = live.wait_http(
            f"http://127.0.0.1:{live.JAVA_PORT}/actuator/health",
            lambda status, body: status == 200 and body.get("status") == "UP",
            150,
        )
        python_health = wait_ready()
        connection = live.connect(infra)
        versions = rows(
            connection,
            "select string_agg(version, ',' order by installed_rank) from business.flyway_schema_history where success",
        )[0][0]
        evidence["processes"] = {
            "java": java_health.get("status"),
            "python": python_health.get("status"),
            "postgres": python_health.get("postgres"),
            "redis": python_health.get("redis"),
            "flyway": versions,
        }
        if "8" not in versions.split(","):
            raise SystemExit("隔离库没有执行 V8")
        with httpx.Client(base_url=f"http://127.0.0.1:{live.JAVA_PORT}", timeout=90) as client:
            token = live.login(client, OWNER_CODE, PASSWORD)
            other = live.login(client, OTHER_CODE, PASSWORD)
            pending_file = live.upload(
                client, token, "not-ready.pdf", _pdf_pages(["This file is not ingested."]), "application/pdf",
            )
            live.link_file(client, token, CONTRACT_ID, pending_file["id"])
            pending_version = client.post(
                f"/api/v1/contracts/{CONTRACT_ID}/versions",
                headers=auth(token),
                json={"fileId": pending_file["id"], "changeSummary": "未入库版本"},
            )
            if pending_version.status_code != 200:
                raise SystemExit(f"未入库版本创建失败 {pending_version.status_code} {message(pending_version)}")
            pending_version_id = pending_version.json()["data"]["versionId"]
            blocked = client.post(
                f"/api/v1/contracts/{CONTRACT_ID}/reviews",
                headers=auth(token),
                json={"versionId": pending_version_id},
            )
            evidence["notReady"] = {
                "http": blocked.status_code,
                "message": message(blocked),
                "approvalCount": rows(connection, "select count(*) from business.approval_task")[0][0],
                "contractStatus": contract_status(connection),
            }
            if blocked.status_code != 409 or evidence["notReady"]["approvalCount"] != 0:
                raise SystemExit("未入库合同仍能启动审查")
            ready_version = client.post(
                f"/api/v1/contracts/{CONTRACT_ID}/versions",
                headers=auth(token),
                json={"fileId": READY_FILE_ID, "changeSummary": "已入库版本"},
            )
            if ready_version.status_code != 200:
                raise SystemExit(f"已入库版本创建失败 {ready_version.status_code} {message(ready_version)}")
            version_id = ready_version.json()["data"]["versionId"]
            if ready_version.json()["data"]["fileId"] != READY_FILE_ID:
                raise SystemExit("版本没有绑定已入库文件")
            started = client.post(
                f"/api/v1/contracts/{CONTRACT_ID}/reviews",
                headers=auth(token),
                json={"versionId": version_id},
            )
            if started.status_code != 200:
                raise SystemExit(f"审查启动失败 {started.status_code} {message(started)}")
            created = started.json()["data"]
            approval_id = created["approvalId"]
            evidence["created"] = {
                "approvalId": approval_id,
                "contractId": created.get("contractId"),
                "fileId": created.get("fileId"),
                "versionId": created.get("versionId"),
                "status": created.get("status"),
            }
            first = client.post(f"/api/v1/approval-tasks/{approval_id}/run", headers=auth(token))
            first_events = parse_sse(first.text)
            stored = approval_row(connection, approval_id)
            counts_after_start = checkpoint_counts(connection, stored["threadId"])
            evidence["firstRun"] = {
                "http": first.status_code,
                "events": [item["event"] for item in first_events],
                "review": public_review(review_event(first_events)),
                "stored": {key: stored[key] for key in stored if key != "threadId"},
                "checkpoints": counts_after_start,
                "contractStatus": contract_status(connection),
            }
            if first.status_code != 200 or evidence["firstRun"]["events"] != [
                "run_started", "review_ready", "approval_required",
            ]:
                raise SystemExit("首次审查没有进入人工审批")
            live.kill_tree(python)
            python_log.close()
            python_log = open(PYTHON_LOG_PATH, "a", encoding="utf-8")
            python = start_python(python_env, python_log)
            restarted = wait_ready()
            second = client.post(f"/api/v1/approval-tasks/{approval_id}/run", headers=auth(token))
            second_events = parse_sse(second.text)
            counts_after_restart = checkpoint_counts(connection, stored["threadId"])
            evidence["restart"] = {
                "python": restarted.get("status"),
                "http": second.status_code,
                "events": [item["event"] for item in second_events],
                "sameReview": public_review(review_event(second_events)) == evidence["firstRun"]["review"],
                "checkpointsUnchanged": counts_after_restart == counts_after_start,
                "checkpoints": counts_after_restart,
            }
            if not evidence["restart"]["sameReview"] or not evidence["restart"]["checkpointsUnchanged"]:
                raise SystemExit("重启后的审查重复执行了")
            foreign_get = client.get(f"/api/v1/approval-tasks/{approval_id}", headers=auth(other))
            foreign_contract = client.get(f"/api/v1/contracts/{CONTRACT_ID}", headers=auth(other))
            foreign_decide = client.post(
                f"/api/v1/approval-tasks/{approval_id}/approve",
                headers=auth(other),
                json={"version": 0, "reason": "越权"},
            )
            foreign_list = client.get("/api/v1/approval-tasks", headers=auth(other))
            listed = foreign_list.json().get("data") if foreign_list.status_code == 200 else None
            evidence["isolation"] = {
                "approval": foreign_get.status_code,
                "contract": foreign_contract.status_code,
                "approve": foreign_decide.status_code,
                "listContainsTask": isinstance(listed, list) and any(
                    item.get("approvalId") == approval_id for item in listed
                ),
            }
            if evidence["isolation"]["approval"] != 404 or evidence["isolation"]["approve"] != 404:
                raise SystemExit("其他租户读取或审批了本合同")
            if approval_row(connection, approval_id)["status"] != "pending":
                raise SystemExit("越权请求改变了审批状态")
            approved = client.post(
                f"/api/v1/approval-tasks/{approval_id}/approve",
                headers=auth(token),
                json={"version": 0, "reason": "隔离验收通过"},
            )
            evidence["decision"] = {"http": approved.status_code, "message": message(approved)}
            if approved.status_code == 200:
                evidence["decision"]["status"] = approved.json()["data"].get("status")
                evidence["decision"]["decision"] = approved.json()["data"].get("decision")
            resumed = client.post(f"/api/v1/approval-tasks/{approval_id}/resume", headers=auth(token))
            resumed_events = parse_sse(resumed.text)
            repeated = client.post(f"/api/v1/approval-tasks/{approval_id}/resume", headers=auth(token))
            repeated_events = parse_sse(repeated.text)
            duplicate = client.post(
                f"/api/v1/approval-tasks/{approval_id}/approve",
                headers=auth(token),
                json={"version": 0, "reason": "重复审批"},
            )
            final_row = approval_row(connection, approval_id)
            evidence["completion"] = {
                "resumeHttp": resumed.status_code,
                "resumeEvents": [item["event"] for item in resumed_events],
                "applied": applied_value(resumed_events),
                "repeatEvents": [item["event"] for item in repeated_events],
                "repeatApplied": applied_value(repeated_events),
                "duplicateApprove": duplicate.status_code,
                "stored": {key: final_row[key] for key in final_row if key != "threadId"},
                "contractStatus": contract_status(connection),
                "checkpoints": checkpoint_counts(connection, stored["threadId"]),
            }
        python_text = PYTHON_LOG_PATH.read_text(encoding="utf-8", errors="replace")
        java_text = JAVA_LOG_PATH.read_text(encoding="utf-8", errors="replace")
        evidence["logContainsSecret"] = any(
            secret and secret in python_text or secret in java_text
            for secret in (business_app, business_migrator, minio_password, infra["REDIS_PASSWORD"], jwt_secret, internal_token)
        )
        evidence["forbiddenPortsInLogs"] = any(port in python_text or port in java_text for port in ("5432", "6379", "9000"))
    finally:
        if connection is not None:
            connection.close()
        live.kill_tree(java)
        live.kill_tree(python)
        if java_log is not None and not java_log.closed:
            java_log.close()
        if python_log is not None and not python_log.closed:
            python_log.close()
        EVIDENCE_PATH.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "java": evidence.get("processes", {}).get("java"),
        "python": evidence.get("processes", {}).get("python"),
        "flyway": evidence.get("processes", {}).get("flyway"),
        "notReady": evidence.get("notReady"),
        "firstEvents": (evidence.get("firstRun") or {}).get("events"),
        "review": (evidence.get("firstRun") or {}).get("review"),
        "restart": evidence.get("restart"),
        "isolation": evidence.get("isolation"),
        "decision": evidence.get("decision"),
        "completion": evidence.get("completion"),
        "logContainsSecret": evidence.get("logContainsSecret"),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
