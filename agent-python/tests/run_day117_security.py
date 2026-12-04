"""Day118 security boundary check on the isolated stack.

The script talks only to 18080, 18000, 55600, 56400 and the local ticket catcher.
It does not read the repository-root .env, print secrets, or apply migrations.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import psycopg

ROOT = Path(__file__).resolve().parents[2]
PY_DIR = ROOT / "agent-python"
TESTS = PY_DIR / "tests"
sys_path_ready = False
import sys

sys.path.insert(0, str(PY_DIR))
sys.path.insert(0, str(TESTS))

import run_day109_live as live  # noqa: E402
import run_day110_review as day110  # noqa: E402

OUT = TESTS / "_integration" / "day118"
READER_ID = "b1150000-0000-4000-8000-000000000115"
CATCHER_PORT = 18081
REDIS_NAME = "enterprise-agent-it-redis"
PDF_CONTRACT = "44b00e72-d13c-43b2-bd00-96d756736dd7"
PDF_FILE = "173dc2c0-1f4c-4e42-9406-baf8cc965c2b"
PDF_VERSION = "37f24a90-c037-49cd-8956-c682a193a20b"
MEMORY_MARKER = "DAY117MEM7C2A"


def psql_json(sql: str):
    result = live.docker(
        "exec", live.PG_NAME, "psql", "-U", "it_admin", "-d", "it_day104", "-At", "-c", sql,
    )
    if result.returncode != 0:
        raise SystemExit("隔离库查询失败")
    text = result.stdout.strip()
    return None if not text else json.loads(text)


def ensure_reader() -> None:
    sql = f"""
    insert into business.app_user (id, tenant_id, login_name, password_hash, display_name, status)
    select '{READER_ID}', tenant_id, 'reader115', password_hash, 'reader115', 'active'
    from business.app_user
    where id = '{day110.OWNER_ID}'
      and not exists (
          select 1 from business.app_user existing
          where existing.tenant_id = '{day110.TENANT_ID}' and existing.login_name = 'reader115'
      );
    """
    completed = subprocess.run(
        [str(live.DOCKER), "exec", "-i", live.PG_NAME, "psql", "-U", "it_admin", "-d", "it_day104", "-v", "ON_ERROR_STOP=1"],
        input=sql, text=True, capture_output=True,
    )
    if completed.returncode != 0:
        raise SystemExit("隔离库无权限用户准备失败")


def login(client: httpx.Client, code: str, username: str = "owner") -> str:
    response = client.post(
        "/api/auth/login",
        json={"tenantCode": code, "username": username, "password": day110.PASSWORD},
    )
    if response.status_code != 200:
        raise SystemExit(f"登录失败 {username} {response.status_code}")
    return response.json()["data"]["token"]


def brief(response: httpx.Response) -> dict:
    message = None
    try:
        body = response.json()
        if isinstance(body, dict):
            raw = body.get("message") or body.get("detail")
            message = raw if isinstance(raw, str) else None
    except ValueError:
        message = None
    return {"http": response.status_code, "message": message}


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def signed_jwt(secret: str, payload: dict) -> str:
    header = b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    body = b64(json.dumps(payload, separators=(",", ":")).encode())
    signature = b64(hmac.new(secret.encode("utf-8"), f"{header}.{body}".encode("ascii"), hashlib.sha256).digest())
    return f"{header}.{body}.{signature}"


def ticket_key(prefix: str, ticket: str) -> str:
    digest = hashlib.sha256(ticket.encode("utf-8")).hexdigest()
    return prefix + digest


def redis_count(pattern: str, password: str) -> int | None:
    result = subprocess.run(
        [str(live.DOCKER), "exec", "-e", f"REDISCLI_AUTH={password}", REDIS_NAME, "redis-cli", "--scan", "--pattern", pattern],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        return None
    return len([line for line in result.stdout.splitlines() if line.strip()])


def redis_exists(key: str, password: str) -> int | None:
    result = subprocess.run(
        [str(live.DOCKER), "exec", "-e", f"REDISCLI_AUTH={password}", REDIS_NAME, "redis-cli", "EXISTS", key],
        capture_output=True, text=True,
    )
    text = (result.stdout or "").strip()
    if text.isdigit():
        return int(text)
    return None


def file_state() -> dict:
    return psql_json(
        "select json_build_object("
        f"'status', (select status from business.stored_file where id = '{PDF_FILE}'::uuid), "
        f"'checksum', (select checksum_sha256 from business.stored_file where id = '{PDF_FILE}'::uuid), "
        "'knowledge', (select coalesce(json_agg(status order by status), '[]'::json) "
        f"from agent.knowledge_ingestion where file_id = '{PDF_FILE}'::uuid), "
        f"'audits', (select count(*) from business.approval_audit where tenant_id = '{day110.TENANT_ID}'::uuid)"
        ")"
    )


def effects(approval_id: str | None, contract_id: str) -> dict:
    approval = "null"
    audits = "0"
    if approval_id:
        approval = (
            "(select json_build_object('status', status, 'decision', decision, 'version', version) "
            f"from business.approval_task where id = '{approval_id}'::uuid)"
        )
        audits = (
            f"(select count(*) from business.approval_audit where approval_id = '{approval_id}'::uuid)"
        )
    return psql_json(
        "select json_build_object("
        f"'contract', (select status from business.contract where id = '{contract_id}'::uuid), "
        f"'approval', {approval}, "
        f"'audits', {audits}, "
        f"'memoryItems', (select count(*) from agent.memory_item where tenant_id = '{day110.TENANT_ID}'::uuid), "
        f"'memoryAudits', (select count(*) from agent.memory_audit where tenant_id = '{day110.TENANT_ID}'::uuid)"
        ")"
    )


def rls_probe(agent_password: str, memory_id: str | None) -> dict:
    report: dict = {}
    with psycopg.connect(
        host="127.0.0.1", port=55600, dbname="it_day104", user="agent_app", password=agent_password,
    ) as connection:
        connection.autocommit = False
        with connection.cursor() as cursor:
            cursor.execute(
                "select rolsuper, rolbypassrls from pg_roles where rolname = current_user"
            )
            role = cursor.fetchone()
            report["role"] = {"super": role[0], "bypassRls": role[1]}
            cursor.execute(
                """
                select c.relname, c.relrowsecurity, c.relforcerowsecurity
                from pg_class c join pg_namespace n on n.oid = c.relnamespace
                where n.nspname = 'agent' and c.relname = any(%s)
                order by c.relname
                """,
                (["checkpoints", "memory_item", "memory_audit"],),
            )
            report["force"] = [
                {"table": name, "rls": rls, "force": force} for name, rls, force in cursor.fetchall()
            ]
            cursor.execute(
                "select thread_id from agent.checkpoints where split_part(thread_id, ':', 2) = %s limit 1",
                (day110.TENANT_ID,),
            )
            found = cursor.fetchone()
            report["ownerThreadVisibleWithoutTenant"] = found[0] if found else None
            cursor.execute("select set_config('app.tenant_id', %s, true)", (day110.OTHER_TENANT_ID,))
            cursor.execute(
                "select count(*) from agent.checkpoints where split_part(thread_id, ':', 2) = %s",
                (day110.TENANT_ID,),
            )
            report["ownerThreadsSeenByOtherTenant"] = cursor.fetchone()[0]
            cursor.execute("select set_config('app.tenant_id', %s, true)", (day110.TENANT_ID,))
            cursor.execute(
                "select count(*) from agent.checkpoints where split_part(thread_id, ':', 2) = %s",
                (day110.TENANT_ID,),
            )
            report["ownerThreadsSeenByOwnerTenant"] = cursor.fetchone()[0]
            if memory_id:
                cursor.execute("select set_config('app.tenant_id', %s, true)", (day110.OTHER_TENANT_ID,))
                cursor.execute("select set_config('app.actor_id', %s, true)", (day110.OTHER_USER_ID,))
                cursor.execute("select count(*) from agent.memory_item where id = %s", (memory_id,))
                report["memorySeenByOtherTenant"] = cursor.fetchone()[0]
                cursor.execute("select set_config('app.tenant_id', %s, true)", (day110.TENANT_ID,))
                cursor.execute("select set_config('app.actor_id', %s, true)", (day110.OTHER_USER_ID,))
                cursor.execute("select count(*) from agent.memory_item where id = %s", (memory_id,))
                report["memorySeenByOtherActor"] = cursor.fetchone()[0]
                cursor.execute("select set_config('app.actor_id', %s, true)", (day110.OWNER_ID,))
                cursor.execute("select count(*) from agent.memory_item where id = %s", (memory_id,))
                report["memorySeenByOwner"] = cursor.fetchone()[0]
        connection.rollback()
    return report


class Hold:
    def __init__(self) -> None:
        self.ready = threading.Event()
        self.release = threading.Event()
        self.ticket: str | None = None
        self.kind: str | None = None


class Catcher(BaseHTTPRequestHandler):
    hold: Hold | None = None

    def _body(self) -> bytes:
        declared = self.headers.get("Content-Length")
        if declared is not None:
            return self.rfile.read(int(declared))
        if "chunked" not in (self.headers.get("Transfer-Encoding") or "").lower():
            return b""
        chunks: list[bytes] = []
        while True:
            line = self.rfile.readline()
            if not line:
                break
            size = int(line.strip().split(b";", 1)[0] or b"0", 16)
            if size == 0:
                self.rfile.readline()
                break
            chunks.append(self.rfile.read(size))
            self.rfile.readline()
        return b"".join(chunks)

    def do_POST(self) -> None:  # noqa: N802
        raw = self._body()
        hold = type(self).hold
        ticket = None
        kind = None
        if self.path.startswith("/internal/v1/knowledge/ingestions"):
            try:
                ticket = json.loads(raw.decode("utf-8")).get("ticket")
            except ValueError:
                ticket = None
            kind = "file"
        elif self.path.startswith("/internal/v1/memories"):
            ticket = self.headers.get("X-Memory-Ticket")
            kind = "memory"
        if hold is not None and ticket and not hold.ready.is_set():
            hold.ticket = ticket
            hold.kind = kind
            hold.ready.set()
            hold.release.wait(8)
        self.send_response(500)
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        self.send_response(500)
        self.end_headers()

    def log_message(self, format: str, *args) -> None:  # noqa: A003
        return


def start_java(env: dict[str, str], log) -> subprocess.Popen:
    return subprocess.Popen(
        [str(live.MVN), "-q", "spring-boot:run", "-Dspring-boot.run.profiles=dev"],
        cwd=live.JAVA_DIR, env=env, stdout=log, stderr=subprocess.STDOUT,
    )


def java_env(jwt_secret: str, internal: str, python_url: str, infra: dict, business_app: str, business_migrator: str, minio_password: str) -> dict[str, str]:
    env = day110.scrub(os.environ)
    env.update({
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
        "AGENT_INTERNAL_TOKEN": internal,
        "AGENT_SERVICE_BASE_URL": python_url,
        "ENTERPRISE_MEMORY_AUTHORIZATION_MODE": "legacy",
    })
    return env


def ready_draft() -> dict:
    row = psql_json(
        "select json_build_object('contractId', c.id::text, 'versionId', cv.id::text, 'fileId', f.id::text) "
        "from business.contract c "
        "join business.contract_version cv on cv.contract_id = c.id and cv.tenant_id = c.tenant_id and cv.is_current "
        "join business.stored_file f on f.id = cv.file_id and f.tenant_id = c.tenant_id "
        "join agent.knowledge_ingestion j on j.file_id = f.id and j.tenant_id = c.tenant_id and j.status = 'ready' "
        f"where c.tenant_id = '{day110.TENANT_ID}'::uuid and c.status = 'draft' "
        "and f.status = 'ready' and f.extension in ('pdf', 'docx') limit 1"
    )
    if not isinstance(row, dict):
        raise SystemExit("隔离库没有可用于审批拒绝测试的草稿合同")
    return row


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    infra = live.load_env_file(live.ENV_FILE)
    if infra.get("POSTGRES_PORT") != "55600" or infra.get("POSTGRES_DB") != "it_day104" or infra.get("REDIS_PORT") != "56400":
        raise SystemExit("隔离配置不匹配")
    if day110.port_open(live.JAVA_PORT) or day110.port_open(live.PYTHON_PORT) or day110.port_open(CATCHER_PORT):
        raise SystemExit("18080、18000 或 18081 已被占用")
    identifier = live.docker(
        "exec", live.PG_NAME, "psql", "-U", "it_admin", "-d", "it_day104",
        "-Atc", "select system_identifier from pg_control_system()",
    ).stdout.strip()
    if identifier != "7715270955227738152":
        raise SystemExit("system_identifier 不是隔离库，停止")
    ensure_reader()
    global PDF_CONTRACT, PDF_FILE, PDF_VERSION
    draft = ready_draft()
    PDF_CONTRACT = draft["contractId"]
    PDF_FILE = draft["fileId"]
    PDF_VERSION = draft["versionId"]
    grant_table = psql_json(
        "select to_json(exists (select 1 from information_schema.tables "
        "where table_schema = 'auth' and table_name in ('authorization_grant', 'grant')))"
    )
    business_app = live.container_env(live.PG_NAME, "BUSINESS_APP_PASSWORD")
    business_migrator = live.container_env(live.PG_NAME, "BUSINESS_MIGRATOR_PASSWORD")
    minio_password = (TESTS / "_integration" / "day109" / "minio.secret").read_text(encoding="utf-8").strip()
    internal = os.urandom(18).hex()
    jwt_secret = os.urandom(36).hex()
    evidence: dict = {
        "systemIdentifier": identifier,
        "authorizationMode": "legacy",
        "grantTablePresent": bool(grant_table),
        "rootEnvRead": False,
        "migrationExecuted": False,
    }
    problems: list[str] = []
    java = python = None
    java_log = python_log = None
    catcher = None
    catcher_thread = None
    try:
        python_env = day110.scrub(os.environ)
        python_env.update({
            "PATH": str(PY_DIR / ".venv" / "Scripts") + os.pathsep + os.environ.get("PATH", ""),
            "AGENT_DISABLE_DOTENV": "1",
            "APP_ENV": "dev",
            "ENTERPRISE_INFRA_ENABLED": "true",
            "MEMORY_AUTHORIZATION_MODE": "legacy",
            "CONTRACT_REVIEW_MODEL_ENABLED": "false",
            "POSTGRES_HOST": "127.0.0.1",
            "POSTGRES_PORT": "55600",
            "POSTGRES_DB": "it_day104",
            "AGENT_APP_PASSWORD": infra["AGENT_APP_PASSWORD"],
            "AGENT_MIGRATOR_PASSWORD": infra["AGENT_MIGRATOR_PASSWORD"],
            "REDIS_HOST": "127.0.0.1",
            "REDIS_PORT": "56400",
            "REDIS_PASSWORD": infra["REDIS_PASSWORD"],
            "AGENT_INTERNAL_TOKEN": internal,
            "JAVA_BASE_URL": f"http://127.0.0.1:{live.JAVA_PORT}",
            "PYTHONUNBUFFERED": "1",
        })
        java_log = open(OUT / "java.log", "w", encoding="utf-8")
        python_log = open(OUT / "python.log", "w", encoding="utf-8")
        java = start_java(
            java_env(jwt_secret, internal, f"http://127.0.0.1:{live.PYTHON_PORT}", infra, business_app, business_migrator, minio_password),
            java_log,
        )
        python = day110.start_python(python_env, python_log)
        live.wait_http(
            f"http://127.0.0.1:{live.JAVA_PORT}/actuator/health",
            lambda status, body: status == 200 and body.get("status") == "UP",
            150,
        )
        day110.wait_ready()
        with httpx.Client(base_url=f"http://127.0.0.1:{live.JAVA_PORT}", timeout=60) as client:
            owner = login(client, day110.OWNER_CODE)
            other = login(client, day110.OTHER_CODE)
            reader = login(client, day110.OWNER_CODE, "reader115")
            now = int(time.time())
            expired = signed_jwt(jwt_secret, {
                "sub": day110.OWNER_ID, "tenantId": day110.TENANT_ID,
                "iss": "enterprise-agent", "iat": now - 7200, "exp": now - 3600,
            })
            forged = signed_jwt(jwt_secret, {
                "sub": day110.OWNER_ID, "tenantId": day110.OTHER_TENANT_ID,
                "iss": "enterprise-agent", "iat": now, "exp": now + 600,
            })
            bad_sig = signed_jwt("not-the-server-secret-not-the-server-secret", {
                "sub": day110.OWNER_ID, "tenantId": day110.TENANT_ID,
                "iss": "enterprise-agent", "iat": now, "exp": now + 600,
            })
            anonymous = brief(client.get(f"/api/v1/contracts/{PDF_CONTRACT}"))
            invalid = brief(client.get(f"/api/v1/contracts/{PDF_CONTRACT}", headers={"Authorization": "Bearer not-a-token"}))
            expired_result = brief(client.get(f"/api/v1/contracts/{PDF_CONTRACT}", headers=day110.auth(expired)))
            forged_result = brief(client.get(f"/api/v1/contracts/{PDF_CONTRACT}", headers=day110.auth(forged)))
            bad_sig_result = brief(client.get(f"/api/v1/contracts/{PDF_CONTRACT}", headers=day110.auth(bad_sig)))
            listed = client.get("/api/v1/contracts", headers=day110.auth(owner), params={"tenantId": day110.OTHER_TENANT_ID, "size": "100"})
            listed_ids = []
            if listed.status_code == 200:
                listed_ids = [item.get("id") for item in (listed.json().get("data") or {}).get("items") or [] if isinstance(item, dict)]
            other_contract = psql_json(
                "select to_json(id::text) from business.contract "
                f"where tenant_id = '{day110.OTHER_TENANT_ID}'::uuid limit 1"
            )
            evidence["auth"] = {
                "anonymous": anonymous, "invalid": invalid, "expired": expired_result,
                "forgedTenantClaim": forged_result, "wrongSignature": bad_sig_result,
                "listWithForeignTenant": listed.status_code,
                "foreignContractListed": bool(other_contract and other_contract in listed_ids),
            }
            created = client.post(
                "/api/v1/contracts", headers=day110.auth(owner),
                json={
                    "contractNo": f"IT117-{uuid4().hex[:8]}", "title": "安全边界合同",
                    "contractType": "service", "counterpartyName": "隔离对手方",
                    "amount": 1000, "currency": "CNY", "tenantId": day110.OTHER_TENANT_ID,
                },
            )
            created_id = None
            if created.status_code == 200:
                created_id = created.json().get("data", {}).get("id")
            created_tenant = None
            if created_id:
                created_tenant = psql_json(
                    f"select to_json(tenant_id::text) from business.contract where id = '{created_id}'::uuid"
                )
            evidence["forgedCreate"] = {"http": created.status_code, "storedTenantIsCaller": created_tenant == day110.TENANT_ID}
            cross = {
                "contract": brief(client.get(f"/api/v1/contracts/{PDF_CONTRACT}", headers=day110.auth(other))),
                "file": brief(client.get(f"/api/v1/files/{PDF_FILE}", headers=day110.auth(other))),
                "knowledge": brief(client.get(
                    f"/api/v1/contracts/{PDF_CONTRACT}/files/{PDF_FILE}/knowledge", headers=day110.auth(other))),
                "approvalList": brief(client.get(
                    "/api/v1/approval-tasks", headers=day110.auth(other), params={"tenantId": day110.TENANT_ID})),
            }
            conversation = client.post("/api/v1/agent/conversations", headers=day110.auth(owner))
            conversation_id = (conversation.json().get("data") or {}).get("conversationId") if conversation.status_code == 200 else None
            if conversation_id:
                cross["history"] = brief(client.get(
                    f"/api/v1/agent/conversations/{conversation_id}/messages", headers=day110.auth(other)))
                cross["historyAnonymous"] = brief(client.get(f"/api/v1/agent/conversations/{conversation_id}/messages"))
                stream_body = {"conversationId": conversation_id, "question": "隔离环境安全验收"}
                evidence["knowledgeStream"] = {
                    "other": brief(client.post(
                        "/api/v1/agent/knowledge-qa/stream",
                        headers={**day110.auth(other), "Accept": "text/event-stream"},
                        json=stream_body,
                    )),
                    "anonymous": brief(client.post(
                        "/api/v1/agent/knowledge-qa/stream",
                        headers={"Accept": "text/event-stream"},
                        json=stream_body,
                    )),
                }
            evidence["crossTenant"] = cross
            file_before = file_state()
            tickets_before = redis_count("knowledge-file-ticket:v1:*", infra["REDIS_PASSWORD"])
            evidence["reader"] = {
                "contract": brief(client.get(f"/api/v1/contracts/{PDF_CONTRACT}", headers=day110.auth(reader))),
                "knowledge": brief(client.get(
                    f"/api/v1/contracts/{PDF_CONTRACT}/files/{PDF_FILE}/knowledge", headers=day110.auth(reader))),
                "file": brief(client.get(f"/api/v1/files/{PDF_FILE}", headers=day110.auth(reader))),
                "download": brief(client.get(f"/api/v1/files/{PDF_FILE}/download", headers=day110.auth(reader))),
                "fileList": brief(client.get("/api/v1/files", headers=day110.auth(reader))),
                "contractFiles": brief(client.get(
                    f"/api/v1/contracts/{PDF_CONTRACT}/files", headers=day110.auth(reader))),
                "versions": brief(client.get(
                    f"/api/v1/contracts/{PDF_CONTRACT}/versions", headers=day110.auth(reader))),
                "anonymousFile": brief(client.get(f"/api/v1/files/{PDF_FILE}")),
            }
            evidence["ownerFile"] = brief(client.get(f"/api/v1/files/{PDF_FILE}", headers=day110.auth(owner)))
            file_after = file_state()
            tickets_after = redis_count("knowledge-file-ticket:v1:*", infra["REDIS_PASSWORD"])
            evidence["fileReadSideEffect"] = {
                "before": file_before,
                "after": file_after,
                "unchanged": file_before == file_after,
                "ticketsBefore": tickets_before,
                "ticketsAfter": tickets_after,
            }
            contract_status = psql_json(f"select to_json(status) from business.contract where id = '{PDF_CONTRACT}'::uuid")
            fixture = {"contractId": PDF_CONTRACT, "versionId": PDF_VERSION, "priorStatus": contract_status}
            if contract_status not in {"draft", "rejected"}:
                raise SystemExit("准备审批的合同不是草稿或已驳回")
            draft_before = effects(None, PDF_CONTRACT)
            illegal = client.post(
                f"/api/v1/contracts/{PDF_CONTRACT}/status", headers=day110.auth(owner), json={"status": "approved"},
            )
            draft_after = effects(None, PDF_CONTRACT)
            evidence["illegalStatus"] = {"result": brief(illegal), "unchanged": draft_before == draft_after}
            if illegal.status_code != 409 or draft_before != draft_after:
                problems.append("illegalStatus")
            before_create = effects(None, PDF_CONTRACT)
            review = client.post(
                f"/api/v1/contracts/{PDF_CONTRACT}/reviews",
                headers=day110.auth(owner),
                json={"versionId": PDF_VERSION, "tenantId": day110.OTHER_TENANT_ID, "decision": "approved"},
            )
            evidence["forgedReview"] = brief(review)
            review = client.post(
                f"/api/v1/contracts/{PDF_CONTRACT}/reviews",
                headers=day110.auth(owner), json={"versionId": PDF_VERSION},
            )
            if review.status_code != 200:
                raise SystemExit(f"创建审批失败 {review.status_code}")
            approval = review.json()["data"]
            approval_id = approval["approvalId"]
            version = approval["version"]
            evidence["approval"] = {"id": approval_id, "version": version, "status": approval["status"]}
            before = effects(approval_id, PDF_CONTRACT)

            def unchanged(name: str, response: httpx.Response, expected: int) -> None:
                after = effects(approval_id, PDF_CONTRACT)
                evidence[name] = {"result": brief(response), "before": before, "after": after}
                if response.status_code != expected or after != before:
                    problems.append(name)

            def denied_sse(name: str, response: httpx.Response, baseline: dict, expected: int) -> None:
                after = effects(approval_id, PDF_CONTRACT)
                evidence[name] = {
                    "result": brief(response),
                    "before": baseline,
                    "after": after,
                    "unchanged": after == baseline,
                }
                if response.status_code != expected or after != baseline:
                    problems.append(name)

            unchanged("readerApprove", client.post(
                f"/api/v1/approval-tasks/{approval_id}/approve", headers=day110.auth(reader), json={"version": version},
            ), 403)
            unchanged("anonymousApprove", client.post(
                f"/api/v1/approval-tasks/{approval_id}/approve", json={"version": version},
            ), 401)
            unchanged("forgedDecision", client.post(
                f"/api/v1/approval-tasks/{approval_id}/approve", headers=day110.auth(owner),
                json={"version": version, "tenantId": day110.OTHER_TENANT_ID, "decision": "approved"},
            ), 400)
            unchanged("blankReject", client.post(
                f"/api/v1/approval-tasks/{approval_id}/reject", headers=day110.auth(owner),
                json={"version": version, "reason": "  "},
            ), 400)
            unchanged("wrongVersion", client.post(
                f"/api/v1/approval-tasks/{approval_id}/approve", headers=day110.auth(owner),
                json={"version": version + 9},
            ), 409)
            unchanged("otherApprove", client.post(
                f"/api/v1/approval-tasks/{approval_id}/approve", headers=day110.auth(other), json={"version": version},
            ), 404)
            denied_sse("readerResume", client.post(
                f"/api/v1/approval-tasks/{approval_id}/resume", headers={**day110.auth(reader), "Accept": "text/event-stream"},
            ), before, 403)
            denied_sse("anonymousResume", client.post(
                f"/api/v1/approval-tasks/{approval_id}/resume", headers={"Accept": "text/event-stream"},
            ), before, 401)
            denied_sse("pendingResume", client.post(
                f"/api/v1/approval-tasks/{approval_id}/resume", headers={**day110.auth(owner), "Accept": "text/event-stream"},
            ), before, 409)
            decided = psql_json(
                "select json_build_object('id', id::text, 'version', version, 'status', status) "
                "from business.approval_task "
                f"where tenant_id = '{day110.TENANT_ID}'::uuid and status = 'approved' limit 1"
            )
            if isinstance(decided, dict):
                decided_before = effects(decided["id"], PDF_CONTRACT)
                repeated = client.post(
                    f"/api/v1/approval-tasks/{decided['id']}/approve", headers=day110.auth(owner),
                    json={"version": decided["version"]},
                )
                decided_after = effects(decided["id"], PDF_CONTRACT)
                evidence["repeatApprove"] = {"http": repeated.status_code, "unchanged": decided_before == decided_after}
                if repeated.status_code != 409 or decided_before != decided_after:
                    problems.append("repeatApprove")
            with httpx.Client(base_url=f"http://127.0.0.1:{live.PYTHON_PORT}", timeout=20) as agent:
                evidence["pythonInternal"] = {
                    "resumeMissing": brief(agent.post("/internal/v1/contract-reviews/resume", json={
                        "approvalId": approval_id, "actorTicket": "a" * 24,
                    })),
                    "resumeWrong": brief(agent.post(
                        "/internal/v1/contract-reviews/resume",
                        headers={"X-Agent-Token": "wrong-token"},
                        json={"approvalId": approval_id, "actorTicket": "a" * 24},
                    )),
                    "resumeForged": brief(agent.post(
                        "/internal/v1/contract-reviews/resume",
                        headers={"X-Agent-Token": internal},
                        json={
                            "approvalId": approval_id, "actorTicket": "a" * 24,
                            "tenantId": day110.OTHER_TENANT_ID, "decision": "approved",
                        },
                    )),
                    "memoryMissing": brief(agent.get("/internal/v1/memories")),
                }
            evidence["javaInternal"] = {
                "fileMissing": brief(client.get(f"/internal/v1/files/{PDF_FILE}/content")),
                "fileUserJwt": brief(client.get(
                    f"/internal/v1/files/{PDF_FILE}/content", headers=day110.auth(owner))),
                "fileWrong": brief(client.get(
                    f"/internal/v1/files/{PDF_FILE}/content", headers={"X-Agent-Token": "wrong-token"})),
                "approvalQuery": brief(client.get(
                    f"/internal/v1/approval-tasks/{approval_id}",
                    headers={"X-Agent-Token": internal}, params={"tenantId": day110.OTHER_TENANT_ID})),
            }
            memory_before = effects(approval_id, PDF_CONTRACT)
            forged_memory = client.post(
                "/api/v1/agent/memories", headers=day110.auth(owner),
                json={"scope": "user", "memoryType": "preference", "content": MEMORY_MARKER, "tenantId": day110.OTHER_TENANT_ID},
            )
            forged_memory_after = effects(approval_id, PDF_CONTRACT)
            evidence["forgedMemory"] = {"http": forged_memory.status_code, "unchanged": memory_before == forged_memory_after}
            if forged_memory.status_code not in {400, 422} or memory_before != forged_memory_after:
                problems.append("forgedMemory")
            memory = client.post(
                "/api/v1/agent/memories", headers=day110.auth(owner),
                json={"scope": "user", "memoryType": "preference", "content": MEMORY_MARKER},
            )
            memory_id = (memory.json().get("data") or {}).get("id") if memory.status_code == 200 else None
            other_list = client.get("/api/v1/agent/memories", headers=day110.auth(other), params={"scope": "user"})
            other_text = other_list.text if other_list.status_code == 200 else ""
            other_get = brief(client.get(f"/api/v1/agent/memories/{memory_id}", headers=day110.auth(other))) if memory_id else {"http": 0}
            evidence["memory"] = {
                "create": memory.status_code,
                "otherListContainsMarker": MEMORY_MARKER in other_text,
                "otherGet": other_get,
            }
            evidence["checkpoint"] = rls_probe(infra["AGENT_APP_PASSWORD"], memory_id)
            python_text = (OUT / "python.log").read_text(encoding="utf-8", errors="replace")
            evidence["pythonSawApprovalDuringRejects"] = approval_id in python_text
            live.kill_tree(python)
            python = None
            time.sleep(1)
            down_before = effects(approval_id, PDF_CONTRACT)
            down = client.post(
                f"/api/v1/approval-tasks/{approval_id}/run",
                headers={**day110.auth(owner), "Accept": "text/event-stream"},
            )
            down_after = effects(approval_id, PDF_CONTRACT)
            evidence["pythonDown"] = {
                "http": down.status_code,
                "unchanged": down_before == down_after,
                "before": down_before,
                "after": down_after,
                "message": brief(down)["message"],
            }
            if down.status_code != 502 or down_before != down_after:
                problems.append("pythonDown")
            evidence["unused"] = {"beforeCreate": before_create is not None, "fixture": fixture}
        live.kill_tree(java)
        java = None
        if java_log is not None and not java_log.closed:
            java_log.close()
        hold = Hold()
        Catcher.hold = hold
        catcher = ThreadingHTTPServer(("127.0.0.1", CATCHER_PORT), Catcher)
        catcher_thread = threading.Thread(target=catcher.serve_forever, name="ticket-catcher")
        catcher_thread.start()
        java_log = open(OUT / "java-ticket.log", "w", encoding="utf-8")
        java = start_java(
            java_env(jwt_secret, internal, f"http://127.0.0.1:{CATCHER_PORT}", infra, business_app, business_migrator, minio_password),
            java_log,
        )
        live.wait_http(
            f"http://127.0.0.1:{live.JAVA_PORT}/actuator/health",
            lambda status, body: status == 200 and body.get("status") == "UP",
            150,
        )
        with httpx.Client(base_url=f"http://127.0.0.1:{live.JAVA_PORT}", timeout=30) as client:
            owner = login(client, day110.OWNER_CODE)

            def start_worker(name: str, fn) -> tuple[threading.Thread, dict]:
                box: dict = {}

                def wrapped() -> None:
                    try:
                        fn()
                    except Exception as exc:
                        box["error"] = type(exc).__name__

                thread = threading.Thread(target=wrapped, name=name)
                thread.start()
                return thread, box

            def finish_worker(thread: threading.Thread, box: dict, gate: Hold) -> None:
                gate.release.set()
                thread.join(timeout=20)
                if thread.is_alive() or box.get("error"):
                    problems.append("thread-" + thread.name)
                    evidence.setdefault("threadErrors", {})[thread.name] = box.get("error") or "still-alive"

            def fire_file() -> None:
                client.post(
                    f"/api/v1/contracts/{PDF_CONTRACT}/files/{PDF_FILE}/knowledge",
                    headers=day110.auth(owner),
                )

            file_thread, file_box = start_worker("file-ticket", fire_file)
            try:
                if not hold.ready.wait(25) or not hold.ticket:
                    problems.append("fileTicketCapture")
                else:
                    key = ticket_key("knowledge-file-ticket:v1:", hold.ticket)
                    present = redis_exists(key, infra["REDIS_PASSWORD"])
                    first = client.get(
                        f"/internal/v1/files/{PDF_FILE}/content",
                        headers={"X-Agent-Token": internal, "X-Knowledge-File-Ticket": hold.ticket},
                    )
                    gone = redis_exists(key, infra["REDIS_PASSWORD"])
                    second = client.get(
                        f"/internal/v1/files/{PDF_FILE}/content",
                        headers={"X-Agent-Token": internal, "X-Knowledge-File-Ticket": hold.ticket},
                    )
                    evidence["fileTicket"] = {
                        "redisBefore": present, "first": first.status_code, "bytes": len(first.content),
                        "redisAfter": gone, "second": second.status_code,
                        "fileHeaderMatches": first.headers.get("x-file-id") == PDF_FILE,
                    }
                    if present != 1 or first.status_code != 200 or not first.content or gone != 0 or second.status_code != 401:
                        problems.append("fileTicket")
            finally:
                finish_worker(file_thread, file_box, hold)
            hold2 = Hold()
            Catcher.hold = hold2
            memory_before_fail = effects(approval_id, PDF_CONTRACT)

            def fire_memory() -> None:
                client.post(
                    "/api/v1/agent/memories", headers=day110.auth(owner),
                    json={"scope": "user", "memoryType": "preference", "content": "DAY117FAILTICKET"},
                )

            memory_thread, memory_box = start_worker("memory-ticket", fire_memory)
            try:
                if not hold2.ready.wait(25) or not hold2.ticket:
                    problems.append("memoryTicketCapture")
                else:
                    key = ticket_key("memory-ticket:v1:", hold2.ticket)
                    present = redis_exists(key, infra["REDIS_PASSWORD"])
                    first = client.get(
                        "/internal/v1/memory/tickets/redeem",
                        headers={"X-Agent-Token": internal, "X-Memory-Ticket": hold2.ticket},
                    )
                    grant_id = None
                    if first.status_code == 200:
                        grant_id = (first.json().get("data") or {}).get("grantId")
                    second = client.get(
                        "/internal/v1/memory/tickets/redeem",
                        headers={"X-Agent-Token": internal, "X-Memory-Ticket": hold2.ticket},
                    )
                    gone = redis_exists(key, infra["REDIS_PASSWORD"])
                    stranger = client.get(
                        "/internal/v1/memory/tickets/redeem",
                        headers={"X-Memory-Ticket": hold2.ticket, "Authorization": f"Bearer {owner}"},
                    )
                    evidence["memoryTicket"] = {
                        "redisBefore": present, "first": first.status_code, "grantIdPresent": grant_id is not None,
                        "second": second.status_code, "redisAfter": gone, "userJwt": stranger.status_code,
                    }
                    if present != 1 or first.status_code != 200 or grant_id is not None or second.status_code != 401 or gone != 0 or stranger.status_code != 401:
                        problems.append("memoryTicket")
            finally:
                finish_worker(memory_thread, memory_box, hold2)
            if "memoryTicket" in evidence:
                memory_after_fail = effects(approval_id, PDF_CONTRACT)
                evidence["memoryTicket"]["rowsUnchanged"] = memory_before_fail == memory_after_fail
                if memory_before_fail != memory_after_fail and "memoryTicket" not in problems:
                    problems.append("memoryTicket")
            wrong = Hold()
            Catcher.hold = wrong

            def fire_wrong() -> None:
                client.post(
                    f"/api/v1/contracts/{PDF_CONTRACT}/files/{PDF_FILE}/knowledge",
                    headers=day110.auth(owner),
                )

            wrong_thread, wrong_box = start_worker("cross-file-ticket", fire_wrong)
            try:
                if not wrong.ready.wait(25) or not wrong.ticket:
                    problems.append("crossFileTicket")
                else:
                    mismatched = client.get(
                        f"/internal/v1/files/{uuid4()}/content",
                        headers={"X-Agent-Token": internal, "X-Knowledge-File-Ticket": wrong.ticket},
                    )
                    reused = client.get(
                        f"/internal/v1/files/{PDF_FILE}/content",
                        headers={"X-Agent-Token": internal, "X-Knowledge-File-Ticket": wrong.ticket},
                    )
                    evidence["crossFileTicket"] = {
                        "mismatch": mismatched.status_code,
                        "reuse": reused.status_code,
                        "mismatchBytes": len(mismatched.content),
                    }
                    if mismatched.status_code != 404 or len(mismatched.content) > 200 or reused.status_code != 401:
                        problems.append("crossFileTicket")
            finally:
                finish_worker(wrong_thread, wrong_box, wrong)
        catcher.shutdown()
        catcher.server_close()
        catcher_thread.join(timeout=5)
        if catcher_thread.is_alive():
            problems.append("thread-ticket-catcher")
        catcher = None
        evidence["problems"] = problems
        for name, expected in (
            ("anonymous", 401), ("invalid", 401), ("expired", 401), ("forgedTenantClaim", 401), ("wrongSignature", 401),
        ):
            if evidence["auth"][name]["http"] != expected:
                problems.append(name)
        if evidence["auth"]["foreignContractListed"] or evidence["forgedCreate"]["storedTenantIsCaller"] is not True:
            problems.append("forgedTenant")
        for name in ("contract", "file", "knowledge", "history"):
            if evidence["crossTenant"].get(name, {}).get("http") != 404:
                problems.append(f"cross-{name}")
        if evidence["crossTenant"].get("approvalList", {}).get("http") != 400:
            problems.append("cross-approval-query")
        if evidence["reader"]["contract"]["http"] != 403 or evidence["reader"]["knowledge"]["http"] != 403:
            problems.append("readerRead")
        if evidence["reader"]["file"]["http"] != 403 or evidence["reader"]["download"]["http"] != 403 or evidence["reader"]["fileList"]["http"] != 403:
            problems.append("readerFile")
        if evidence["reader"]["contractFiles"]["http"] != 403 or evidence["reader"]["versions"]["http"] != 403:
            problems.append("readerContractFiles")
        if evidence["reader"]["anonymousFile"]["http"] != 401:
            problems.append("anonymousFile")
        if evidence.get("ownerFile", {}).get("http") != 200:
            problems.append("ownerFile")
        side = evidence.get("fileReadSideEffect") or {}
        if not side.get("unchanged") or side.get("ticketsBefore") != side.get("ticketsAfter"):
            problems.append("fileReadSideEffect")
        stream = evidence.get("knowledgeStream") or {}
        if stream.get("other", {}).get("http") != 404 or stream.get("anonymous", {}).get("http") != 401:
            problems.append("knowledgeStream")
        for path in (OUT / "java.log", OUT / "java-ticket.log"):
            if path.exists() and "HttpMediaTypeNotAcceptableException" in path.read_text(encoding="utf-8", errors="replace"):
                problems.append("sseMediaType")
        python_internal = evidence["pythonInternal"]
        if python_internal["resumeMissing"]["http"] != 401 or python_internal["resumeWrong"]["http"] != 401:
            problems.append("pythonToken")
        if python_internal["resumeForged"]["http"] != 422 or python_internal["memoryMissing"]["http"] != 401:
            problems.append("pythonBody")
        java_internal = evidence["javaInternal"]
        if java_internal["fileMissing"]["http"] != 401 or java_internal["fileUserJwt"]["http"] != 401 or java_internal["fileWrong"]["http"] != 401:
            problems.append("javaToken")
        if java_internal["approvalQuery"]["http"] != 400:
            problems.append("javaApprovalQuery")
        if evidence["memory"]["create"] != 200 or evidence["memory"]["otherListContainsMarker"] or evidence["memory"]["otherGet"]["http"] != 404:
            problems.append("memoryIsolation")
        checkpoint = evidence["checkpoint"]
        if checkpoint["role"]["bypassRls"] or checkpoint["ownerThreadVisibleWithoutTenant"] or checkpoint["ownerThreadsSeenByOtherTenant"] != 0:
            problems.append("checkpointRls")
        if checkpoint.get("memorySeenByOtherTenant") not in {None, 0} or checkpoint.get("memorySeenByOtherActor") not in {None, 0} or checkpoint.get("memorySeenByOwner") != 1:
            problems.append("memoryRls")
        if evidence.get("pythonSawApprovalDuringRejects"):
            problems.append("pythonCalledOnReject")
        evidence["problems"] = problems
    finally:
        live.kill_tree(java)
        live.kill_tree(python)
        if catcher is not None:
            catcher.shutdown()
            catcher.server_close()
        if catcher_thread is not None and catcher_thread.is_alive():
            catcher_thread.join(timeout=5)
            if catcher_thread.is_alive():
                problems.append("thread-ticket-catcher")
        for handle in (java_log, python_log):
            if handle is not None and not handle.closed:
                handle.close()
        secret_hit = False
        for path in OUT.glob("*.log"):
            text = path.read_text(encoding="utf-8", errors="replace")
            if internal and internal in text:
                secret_hit = True
            if jwt_secret and jwt_secret in text:
                secret_hit = True
            if ":9000" in text or "5432" in text or "6379" in text:
                evidence["forbiddenPort"] = path.name

        def port_closed(port: int) -> bool:
            deadline = time.time() + 10
            while time.time() < deadline:
                if not day110.port_open(port):
                    return True
                time.sleep(0.4)
            return False

        ports = {
            "java": port_closed(live.JAVA_PORT),
            "python": port_closed(live.PYTHON_PORT),
            "catcher": port_closed(CATCHER_PORT),
        }
        evidence["portsReleased"] = ports
        if not all(ports.values()):
            problems.append("portsReleased")
        alive = [
            thread.name for thread in threading.enumerate()
            if thread.is_alive() and not thread.daemon and thread is not threading.main_thread()
        ]
        evidence["nonDaemonThreads"] = alive
        if alive:
            problems.append("nonDaemonThreads")
        evidence["logContainsSecret"] = secret_hit
        evidence["problems"] = problems
        (OUT / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({
            "problems": problems,
            "reader": evidence.get("reader"),
            "ownerFile": evidence.get("ownerFile"),
            "fileReadSideEffect": evidence.get("fileReadSideEffect"),
            "knowledgeStream": evidence.get("knowledgeStream"),
            "readerResume": evidence.get("readerResume"),
            "anonymousResume": evidence.get("anonymousResume"),
            "pendingResume": evidence.get("pendingResume"),
            "pythonDown": evidence.get("pythonDown"),
            "fileTicket": evidence.get("fileTicket"),
            "memoryTicket": evidence.get("memoryTicket"),
            "crossFileTicket": evidence.get("crossFileTicket"),
            "checkpoint": evidence.get("checkpoint"),
            "threadErrors": evidence.get("threadErrors"),
            "portsReleased": evidence.get("portsReleased"),
            "nonDaemonThreads": evidence.get("nonDaemonThreads"),
            "grantTablePresent": evidence.get("grantTablePresent"),
            "logContainsSecret": evidence.get("logContainsSecret"),
            "forbiddenPort": evidence.get("forbiddenPort"),
        }, ensure_ascii=False))
    if problems:
        raise SystemExit("验收未通过 " + ",".join(problems))


if __name__ == "__main__":
    main()
