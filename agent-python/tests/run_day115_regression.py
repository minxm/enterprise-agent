"""End-to-end regression on the isolated stack.

The script reads the gitignored embedding env, never the repository-root .env.
It uses the product Java stream timeout of 60 seconds and does not print the API key.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from uuid import UUID, uuid4

import httpx

ROOT = Path(__file__).resolve().parents[2]
PY_DIR = ROOT / "agent-python"
TESTS = PY_DIR / "tests"
FRONTEND = ROOT / "frontend"
sys.path.insert(0, str(PY_DIR))
sys.path.insert(0, str(TESTS))

import run_day109_live as live  # noqa: E402
import run_day110_review as day110  # noqa: E402
from test_extract import _pdf_pages  # noqa: E402

OUT = TESTS / "_integration" / "day115"
EMBEDDING_ENV = TESTS / "_integration" / "day109" / "embedding.env"
BROWSER = OUT / "browser.mjs"
NODE_MODULES = TESTS / "_integration" / "day111" / "node_modules"
SAVED_MODEL_CONTRACT = "06ac21c1-ae25-4f9d-9226-f42f4855cf44"
SAVED_MODEL_APPROVAL = "c1307755-88d1-4271-94e7-0f18443d9f4e"
READER_ID = "b1150000-0000-4000-8000-000000000115"
CHAT_OK = re.compile(r'chat/completions "HTTP/1\.1 200 OK"')
CHAT_ELAPSED = re.compile(r"path=/v1/chat/completions elapsed=([0-9.]+)")


def chat_count(path: Path) -> int:
    if not path.is_file():
        return 0
    return len(CHAT_OK.findall(path.read_text(encoding="utf-8", errors="replace")))


def login(client: httpx.Client, code: str, username: str = "owner") -> str:
    response = client.post(
        "/api/auth/login",
        json={"tenantCode": code, "username": username, "password": day110.PASSWORD},
    )
    if response.status_code != 200:
        raise SystemExit(f"登录失败 {username} {response.status_code}")
    return response.json()["data"]["token"]


def create_contract(client: httpx.Client, token: str, number: str) -> str:
    response = client.post(
        "/api/v1/contracts",
        headers=day110.auth(token),
        json={
            "contractNo": number,
            "title": "回归验收合同",
            "contractType": "service",
            "counterpartyName": "隔离对手方",
            "amount": 1000,
            "currency": "CNY",
        },
    )
    if response.status_code != 200:
        raise SystemExit(f"创建合同失败 {response.status_code} {day110.message(response)}")
    return response.json()["data"]["id"]


def create_version(client: httpx.Client, token: str, contract_id: str, file_id: str) -> str:
    response = client.post(
        f"/api/v1/contracts/{contract_id}/versions",
        headers=day110.auth(token),
        json={"fileId": file_id, "changeSummary": "回归验收"},
    )
    if response.status_code != 200:
        raise SystemExit(f"创建版本失败 {response.status_code} {day110.message(response)}")
    return response.json()["data"]["versionId"]


def contract_of(client: httpx.Client, token: str, contract_id: str) -> dict:
    response = client.get(f"/api/v1/contracts/{contract_id}", headers=day110.auth(token))
    if response.status_code != 200:
        raise SystemExit(f"读取合同失败 {response.status_code}")
    return response.json()["data"]


def approval_of(client: httpx.Client, token: str, approval_id: str) -> dict:
    response = client.get(f"/api/v1/approval-tasks/{approval_id}", headers=day110.auth(token))
    if response.status_code != 200:
        raise SystemExit(f"读取审批失败 {response.status_code} {day110.message(response)}")
    data = response.json()["data"]
    raw = data.get("reviewResult")
    data["review"] = json.loads(raw) if isinstance(raw, str) else None
    return data


def bind_ready(client: httpx.Client, token: str, number: str) -> tuple[str, str]:
    contract_id = create_contract(client, token, number)
    live.link_file(client, token, contract_id, day110.READY_FILE_ID)
    version_id = create_version(client, token, contract_id, day110.READY_FILE_ID)
    return contract_id, version_id


def start_review(client: httpx.Client, token: str, contract_id: str, version_id: str) -> dict:
    created = client.post(
        f"/api/v1/contracts/{contract_id}/reviews",
        headers=day110.auth(token),
        json={"versionId": version_id},
    )
    if created.status_code != 200:
        raise SystemExit(f"创建审查失败 {created.status_code} {day110.message(created)}")
    approval = created.json()["data"]
    run = client.post(f"/api/v1/approval-tasks/{approval['approvalId']}/run", headers=day110.auth(token))
    events = day110.parse_sse(run.text) if run.status_code == 200 else []
    return {"http": run.status_code, "events": [item["event"] for item in events], "approval": approval, "applied": day110.applied_value(events)}


def resume(client: httpx.Client, token: str, approval_id: str) -> dict:
    response = client.post(f"/api/v1/approval-tasks/{approval_id}/resume", headers=day110.auth(token))
    events = day110.parse_sse(response.text) if response.status_code == 200 else []
    return {"http": response.status_code, "events": [item["event"] for item in events], "applied": day110.applied_value(events)}


def ask(client: httpx.Client, token: str, conversation_id: str, question: str) -> dict:
    response = client.post(
        "/api/v1/agent/knowledge-qa/stream",
        headers={**day110.auth(token), "Accept": "text/event-stream"},
        json={"conversationId": conversation_id, "question": question, "topK": 5, "retrievalStrategy": "vector"},
    )
    events = day110.parse_sse(response.text) if response.status_code == 200 else []
    message = next((item["data"] for item in events if item["event"] == "message"), {})
    raw_sources = message.get("sources") if isinstance(message, dict) else None
    sources = raw_sources if isinstance(raw_sources, list) else []
    return {
        "http": response.status_code,
        "events": [item["event"] for item in events],
        "retrieval": next((item["data"].get("retrieval_count") for item in events if item["event"] == "retrieval_completed"), None),
        "sources": [
            {"chunkId": item.get("chunk_id"), "chars": len(str(item.get("content") or ""))}
            for item in sources if isinstance(item, dict)
        ],
        "sourceChunkIds": [str(item.get("chunk_id")) for item in sources if isinstance(item, dict) and item.get("chunk_id")],
    }


def history(client: httpx.Client, token: str, conversation_id: str) -> dict:
    response = client.get(
        f"/api/v1/agent/conversations/{conversation_id}/messages",
        headers=day110.auth(token),
    )
    messages = []
    if response.status_code == 200:
        data = response.json().get("data") or {}
        messages = data.get("messages") if isinstance(data, dict) else []
    roles = [item.get("role") for item in messages if isinstance(item, dict)]
    return {"http": response.status_code, "count": len(messages), "roles": roles}


def chunk_tenant(chunk_id: str) -> str | None:
    try:
        UUID(chunk_id)
    except ValueError:
        return None
    result = live.docker(
        "exec", live.PG_NAME, "psql", "-U", "it_admin", "-d", "it_day104", "-At",
        "-c",
        "select tenant_id::text || '|' || (strpos(content, 'Payment term is clause three.') > 0)::text "
        f"from agent.knowledge_chunk where id = '{chunk_id}'",
        check=False,
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip()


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


def python_env(base: dict[str, str], *, model: bool, fallback: bool) -> dict[str, str]:
    env = dict(base)
    env["CONTRACT_REVIEW_MODEL_ENABLED"] = "true" if model else "false"
    if fallback:
        env["SILICONFLOW_BASE_URL"] = "http://127.0.0.1:9"
        env["CHAT_TIMEOUT_SECONDS"] = "2"
    return env


def run_browser(env: dict[str, str], mode: str) -> subprocess.CompletedProcess[str]:
    browser_env = dict(env)
    browser_env["DAY115_MODE"] = mode
    browser_env["NODE_PATH"] = str(NODE_MODULES)
    return subprocess.run(["node", str(BROWSER)], cwd=OUT, env=browser_env, text=True, capture_output=True)


def load_browser(name: str) -> dict:
    path = OUT / name
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    modules = OUT / "node_modules"
    if not modules.exists():
        linked = subprocess.run(["cmd", "/c", "mklink", "/J", str(modules), str(NODE_MODULES)], capture_output=True, text=True)
        if linked.returncode != 0:
            raise SystemExit("无法复用已安装的浏览器依赖")
    infra = live.load_env_file(live.ENV_FILE)
    if infra.get("POSTGRES_PORT") != "55600" or infra.get("POSTGRES_DB") != "it_day104":
        raise SystemExit("PostgreSQL 不是隔离实例")
    if day110.port_open(live.JAVA_PORT) or day110.port_open(live.PYTHON_PORT) or day110.port_open(5173):
        raise SystemExit("18080、18000 或 5173 已被占用")
    identifier = live.docker(
        "exec", live.PG_NAME, "psql", "-U", "it_admin", "-d", "it_day104",
        "-Atc", "select system_identifier from pg_control_system()",
    ).stdout.strip()
    if identifier != "7715270955227738152":
        raise SystemExit("system_identifier 不是隔离库")
    embedding = live.load_env_file(EMBEDDING_ENV)
    api_key = embedding.get("SILICONFLOW_API_KEY", "")
    if not api_key:
        raise SystemExit("隔离 embedding 配置缺少凭据")
    business_app = live.container_env(live.PG_NAME, "BUSINESS_APP_PASSWORD")
    business_migrator = live.container_env(live.PG_NAME, "BUSINESS_MIGRATOR_PASSWORD")
    minio_password = (TESTS / "_integration" / "day109" / "minio.secret").read_text(encoding="utf-8").strip()
    internal_token = os.urandom(18).hex()
    suffix = uuid4().hex[:8]
    evidence: dict = {
        "postgres": "127.0.0.1:55600/it_day104",
        "systemIdentifier": identifier,
        "rootEnvRead": False,
        "javaStreamReadTimeout": "60s",
        "testStreamOverride": False,
        "day114Observed": {"fourBatchWallSeconds": 17.6, "longestCallSeconds": 6.516, "batches": 4},
    }
    java_log = python_log = vite_log = None
    java = python = vite = None
    python_log_path = OUT / "python-off.log"
    try:
        java_env = day110.scrub(os.environ)
        java_env.update({
            "JAVA_HOME": str(live.JAVA.parent.parent),
            "PATH": str(live.JAVA.parent) + os.pathsep + os.environ.get("PATH", ""),
            "SPRING_PROFILES_ACTIVE": "dev",
            "SERVER_PORT": str(live.JAVA_PORT),
            "JWT_SECRET": os.urandom(36).hex(),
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
        base_python = day110.scrub(os.environ)
        base_python.update({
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
            "SILICONFLOW_API_KEY": api_key,
            "SILICONFLOW_BASE_URL": embedding.get("SILICONFLOW_BASE_URL") or "https://api.siliconflow.cn/v1",
            "PYTHONUNBUFFERED": "1",
        })
        ensure_reader()
        day110.grant_review_roles()
        java_log = open(OUT / "java.log", "w", encoding="utf-8")
        python_log = open(python_log_path, "w", encoding="utf-8")
        java = subprocess.Popen(
            [str(live.MVN), "-q", "spring-boot:run", "-Dspring-boot.run.profiles=dev"],
            cwd=live.JAVA_DIR, env=java_env, stdout=java_log, stderr=subprocess.STDOUT,
        )
        python = day110.start_python(python_env(base_python, model=False, fallback=False), python_log)
        live.wait_http(
            f"http://127.0.0.1:{live.JAVA_PORT}/actuator/health",
            lambda status, body: status == 200 and body.get("status") == "UP",
            150,
        )
        ready = day110.wait_ready()
        evidence["processes"] = {"java": "UP", "python": ready.get("status"), "modelEnabled": False}
        with httpx.Client(base_url=f"http://127.0.0.1:{live.JAVA_PORT}", timeout=180) as client:
            owner = login(client, day110.OWNER_CODE)
            other = login(client, day110.OTHER_CODE)
            reader = login(client, day110.OWNER_CODE, "reader115")
            owner_login = client.get("/api/v1/contracts", headers=day110.auth(owner))
            other_login = client.get(f"/api/v1/contracts/{SAVED_MODEL_CONTRACT}", headers=day110.auth(other))
            evidence["login"] = {"owner": owner_login.status_code, "otherTenantContract": other_login.status_code}

            not_ready = create_contract(client, owner, f"IT115-NR-{suffix}")
            uploaded = live.upload(client, owner, "not-ready.pdf", _pdf_pages(["This file is not ingested."]), "application/pdf")
            live.link_file(client, owner, not_ready, uploaded["id"])
            not_ready_version = create_version(client, owner, not_ready, uploaded["id"])
            blocked = client.post(
                f"/api/v1/contracts/{not_ready}/reviews",
                headers=day110.auth(owner),
                json={"versionId": not_ready_version},
            )
            evidence["notReady"] = {
                "http": blocked.status_code,
                "message": day110.message(blocked),
                "contractStatus": contract_of(client, owner, not_ready).get("status"),
            }

            reject_contract, reject_version = bind_ready(client, owner, f"IT115-RJ-{suffix}")
            reject_run = start_review(client, owner, reject_contract, reject_version)
            mismatch_contract, mismatch_version = bind_ready(client, owner, f"IT115-MM-{suffix}")
            mismatch_run = start_review(client, owner, mismatch_contract, mismatch_version)
            keyword_contract, _keyword_version = bind_ready(client, owner, f"IT115-KW-{suffix}")
            failure_contract, failure_version = bind_ready(client, owner, f"IT115-FL-{suffix}")
            failure_created = client.post(
                f"/api/v1/contracts/{failure_contract}/reviews",
                headers=day110.auth(owner),
                json={"versionId": failure_version},
            )
            failure_approval = failure_created.json()["data"]["approvalId"] if failure_created.status_code == 200 else None
            if chat_count(python_log_path) != 0:
                raise SystemExit("模型关闭时关键词审查调用了聊天模型")
            reject_view = approval_of(client, owner, reject_run["approval"]["approvalId"])
            evidence["keywordApi"] = {
                "events": reject_run["events"],
                "method": (reject_view.get("review") or {}).get("method"),
                "findingCodes": [
                    item.get("code") for item in (reject_view.get("review") or {}).get("findings") or [] if isinstance(item, dict)
                ],
                "excerpt": bool((reject_view.get("review") or {}).get("excerpts")),
                "contractStatus": contract_of(client, owner, reject_contract).get("status"),
            }

            created_conversation = client.post("/api/v1/agent/conversations", headers=day110.auth(owner))
            conversation_id = created_conversation.json().get("data", {}).get("conversationId")
            first = ask(client, owner, conversation_id, "What is the payment term in the contract?")
            second = ask(client, owner, conversation_id, "Repeat the payment sentence from the contract.")
            turns = history(client, owner, conversation_id)
            other_history = history(client, other, conversation_id)
            other_ask = ask(client, other, conversation_id, "What is the payment term in the contract?")
            other_conversation = client.post("/api/v1/agent/conversations", headers=day110.auth(other))
            other_conversation_id = other_conversation.json().get("data", {}).get("conversationId")
            other_own = ask(client, other, other_conversation_id, "What is the payment term in the contract?") if other_conversation_id else {}
            source_checks = []
            for chunk_id in first["sourceChunkIds"] + second["sourceChunkIds"]:
                located = chunk_tenant(chunk_id)
                source_checks.append({"chunkId": chunk_id, "located": located})
            other_source_checks = []
            for chunk_id in other_own.get("sourceChunkIds") or []:
                other_source_checks.append({"chunkId": chunk_id, "located": chunk_tenant(chunk_id)})
            evidence["rag"] = {
                "conversationId": conversation_id,
                "first": {key: value for key, value in first.items() if key != "sourceChunkIds"},
                "secondRetrieval": second["retrieval"],
                "history": turns,
                "otherHistory": other_history["http"],
                "otherSameConversation": other_ask["http"],
                "sourcesMatchTenant": all(
                    isinstance(item["located"], str) and item["located"].startswith(day110.TENANT_ID) for item in source_checks
                ) and len(source_checks) > 0,
                "paymentTextLocated": any(
                    isinstance(item["located"], str) and item["located"].endswith("|true") for item in source_checks
                ),
                "otherSources": other_source_checks,
            }

            vite_env = day110.scrub(os.environ)
            vite_env["JAVA_PROXY_TARGET"] = f"http://127.0.0.1:{live.JAVA_PORT}"
            vite_env["BROWSER"] = "none"
            vite_log = open(OUT / "vite.log", "w", encoding="utf-8")
            vite = subprocess.Popen(
                ["npm.cmd", "run", "dev", "--", "--host", "127.0.0.1", "--port", "5173", "--strictPort"],
                cwd=FRONTEND, env=vite_env, stdout=vite_log, stderr=subprocess.STDOUT,
            )
            live.wait_http("http://127.0.0.1:5173/", lambda status, body: status == 200, 90)
            chats_before_browser = chat_count(python_log_path)
            browser_env = day110.scrub(os.environ)
            browser_env.update({
                "DAY115_BASE": "http://127.0.0.1:5173",
                "DAY115_OUT": str(OUT),
                "DAY115_PASSWORD": day110.PASSWORD,
                "DAY115_OWNER_CODE": day110.OWNER_CODE,
                "DAY115_OTHER_CODE": day110.OTHER_CODE,
                "DAY115_KEYWORD_CONTRACT": keyword_contract,
                "DAY115_REJECT_CONTRACT": reject_contract,
                "DAY115_REJECT_APPROVAL": reject_run["approval"]["approvalId"],
                "DAY115_SAVED_MODEL_CONTRACT": SAVED_MODEL_CONTRACT,
                "DAY115_SAVED_MODEL_APPROVAL": SAVED_MODEL_APPROVAL,
                "DAY115_CONVERSATION": conversation_id,
            })
            business_browser = run_browser(browser_env, "business")
            evidence["businessBrowser"] = load_browser("business-browser.json")
            evidence["businessBrowserExit"] = business_browser.returncode
            evidence["keywordChatDelta"] = chat_count(python_log_path) - chats_before_browser
            if business_browser.returncode != 0:
                raise SystemExit((business_browser.stderr or business_browser.stdout or "浏览器验收失败")[-800:])
            keyword_approval_id = next(
                (step.get("approvalId") for step in evidence["businessBrowser"].get("steps", []) if step.get("approvalId")),
                None,
            )
            keyword_view = approval_of(client, owner, keyword_approval_id)
            keyword_resume = resume(client, owner, keyword_approval_id)
            reject_view = approval_of(client, owner, reject_run["approval"]["approvalId"])
            reject_resume = resume(client, owner, reject_run["approval"]["approvalId"])
            mismatch_id = mismatch_run["approval"]["approvalId"]
            wrong_version = client.post(
                f"/api/v1/approval-tasks/{mismatch_id}/approve",
                headers=day110.auth(owner),
                json={"version": 1},
            )
            blank = client.post(
                f"/api/v1/approval-tasks/{mismatch_id}/reject",
                headers=day110.auth(owner),
                json={"version": 0, "reason": "   "},
            )
            forbidden = client.post(
                f"/api/v1/approval-tasks/{mismatch_id}/approve",
                headers=day110.auth(reader),
                json={"version": 0},
            )
            foreign = client.post(
                f"/api/v1/approval-tasks/{mismatch_id}/approve",
                headers=day110.auth(other),
                json={"version": 0},
            )
            foreign_get = client.get(f"/api/v1/approval-tasks/{mismatch_id}", headers=day110.auth(other))
            repeat = client.post(
                f"/api/v1/approval-tasks/{keyword_approval_id}/approve",
                headers=day110.auth(owner),
                json={"version": keyword_view.get("version", 0)},
            )
            evidence["decisions"] = {
                "keyword": {
                    "status": keyword_view.get("status"),
                    "decision": keyword_view.get("decision"),
                    "method": (keyword_view.get("review") or {}).get("method"),
                    "modelStructured": (keyword_view.get("review") or {}).get("method") == "model_structured",
                    "findings": [
                        item.get("code") for item in (keyword_view.get("review") or {}).get("findings") or [] if isinstance(item, dict)
                    ],
                    "contract": contract_of(client, owner, keyword_contract).get("status"),
                    "repeatResume": keyword_resume,
                    "repeatApprove": {"http": repeat.status_code, "contract": contract_of(client, owner, keyword_contract).get("status")},
                },
                "reject": {
                    "status": reject_view.get("status"),
                    "decision": reject_view.get("decision"),
                    "reason": reject_view.get("reason"),
                    "contract": contract_of(client, owner, reject_contract).get("status"),
                    "repeatResume": reject_resume,
                },
                "conflict": {
                    "wrongVersion": wrong_version.status_code,
                    "blankReason": blank.status_code,
                    "forbidden": forbidden.status_code,
                    "otherTenantApprove": foreign.status_code,
                    "otherTenantGet": foreign_get.status_code,
                    "remains": contract_of(client, owner, mismatch_contract).get("status"),
                    "approvalRemains": approval_of(client, owner, mismatch_id).get("status"),
                },
            }

            live.kill_tree(python)
            python = None
            python_log.close()
            failed = client.post(f"/api/v1/approval-tasks/{failure_approval}/run", headers=day110.auth(owner))
            failed_view = approval_of(client, owner, failure_approval)
            evidence["reviewFailure"] = {
                "http": failed.status_code,
                "message": day110.message(failed),
                "status": failed_view.get("status"),
                "decision": failed_view.get("decision"),
                "reviewSaved": failed_view.get("review") is not None,
                "contract": contract_of(client, owner, failure_contract).get("status"),
            }

            python_log_path = OUT / "python-on.log"
            python_log = open(python_log_path, "w", encoding="utf-8")
            python = day110.start_python(python_env(base_python, model=True, fallback=False), python_log)
            day110.wait_ready()
            restored = history(client, owner, conversation_id)
            evidence["historyAfterRestart"] = restored
            model_contract, model_version = bind_ready(client, owner, f"IT115-MD-{suffix}")
            model_run = start_review(client, owner, model_contract, model_version)
            time.sleep(0.5)
            calls_after_model = chat_count(python_log_path)
            second = client.post(
                f"/api/v1/approval-tasks/{model_run['approval']['approvalId']}/run",
                headers=day110.auth(owner),
            )
            time.sleep(0.5)
            calls_after_restart = chat_count(python_log_path)
            model_view = approval_of(client, owner, model_run["approval"]["approvalId"])
            elapsed = [float(item) for item in CHAT_ELAPSED.findall(python_log_path.read_text(encoding="utf-8", errors="replace"))]
            evidence["modelOn"] = {
                "http": model_run["http"],
                "events": model_run["events"],
                "secondStart": second.status_code,
                "chatCalls": calls_after_model,
                "chatCallsAfterSecondStart": calls_after_restart,
                "elapsedSeconds": elapsed,
                "method": (model_view.get("review") or {}).get("method"),
                "riskCount": len((model_view.get("review") or {}).get("risks") or []),
                "idsMatch": (
                    (model_view.get("review") or {}).get("contractId") == model_contract
                    and (model_view.get("review") or {}).get("fileId") == day110.READY_FILE_ID
                    and (model_view.get("review") or {}).get("versionId") == model_version
                ),
            }
            browser_env.update({
                "DAY115_MODEL_CONTRACT": model_contract,
                "DAY115_MODEL_APPROVAL": model_run["approval"]["approvalId"],
                "DAY115_MODEL_FILE": day110.READY_FILE_ID,
            })
            model_browser = run_browser(browser_env, "model")
            evidence["modelBrowserExit"] = model_browser.returncode
            evidence["modelBrowser"] = load_browser("model-browser.json")
            evidence["modelChatAfterBrowser"] = chat_count(python_log_path)
            model_after = approval_of(client, owner, model_run["approval"]["approvalId"])
            model_repeat = resume(client, owner, model_run["approval"]["approvalId"])
            evidence["modelDecision"] = {
                "status": model_after.get("status"),
                "decision": model_after.get("decision"),
                "contract": contract_of(client, owner, model_contract).get("status"),
                "repeatResume": model_repeat,
                "chatCalls": chat_count(python_log_path),
            }
            if model_browser.returncode != 0:
                raise SystemExit((model_browser.stderr or model_browser.stdout or "模型页面验收失败")[-800:])

            live.kill_tree(python)
            python = None
            python_log.close()
            python_log_path = OUT / "python-fallback.log"
            python_log = open(python_log_path, "w", encoding="utf-8")
            python = day110.start_python(python_env(base_python, model=True, fallback=True), python_log)
            day110.wait_ready()
            fallback_contract, fallback_version = bind_ready(client, owner, f"IT115-FB-{suffix}")
            fallback_run = start_review(client, owner, fallback_contract, fallback_version)
            fallback_view = approval_of(client, owner, fallback_run["approval"]["approvalId"])
            evidence["fallback"] = {
                "http": fallback_run["http"],
                "events": fallback_run["events"],
                "method": (fallback_view.get("review") or {}).get("method"),
                "risks": (fallback_view.get("review") or {}).get("risks"),
                "findingCodes": [
                    item.get("code") for item in (fallback_view.get("review") or {}).get("findings") or [] if isinstance(item, dict)
                ],
                "chat200": chat_count(python_log_path),
                "contract": contract_of(client, owner, fallback_contract).get("status"),
            }
            browser_env.update({
                "DAY115_FALLBACK_CONTRACT": fallback_contract,
                "DAY115_FALLBACK_APPROVAL": fallback_run["approval"]["approvalId"],
            })
            fallback_browser = run_browser(browser_env, "fallback")
            evidence["fallbackBrowserExit"] = fallback_browser.returncode
            evidence["fallbackBrowser"] = load_browser("fallback-browser.json")
            if fallback_browser.returncode != 0:
                raise SystemExit((fallback_browser.stderr or fallback_browser.stdout or "降级页面验收失败")[-800:])
            problems = []
            if evidence["notReady"]["http"] != 409 or evidence["notReady"]["contractStatus"] != "draft":
                problems.append("not-ready")
            if evidence["keywordChatDelta"] != 0 or evidence["decisions"]["keyword"]["modelStructured"]:
                problems.append("model-off")
            if evidence["decisions"]["keyword"]["contract"] != "approved" or evidence["decisions"]["keyword"]["repeatResume"]["applied"] != 1:
                problems.append("approve")
            if evidence["decisions"]["reject"]["contract"] != "rejected" or evidence["decisions"]["reject"]["reason"] != "账期需要缩短":
                problems.append("reject")
            conflict = evidence["decisions"]["conflict"]
            if (conflict["wrongVersion"], conflict["blankReason"], conflict["forbidden"], conflict["otherTenantApprove"], conflict["otherTenantGet"]) != (409, 400, 403, 404, 404):
                problems.append("conflict")
            if conflict["remains"] != "pending_review" or conflict["approvalRemains"] != "pending":
                problems.append("conflict-state")
            if evidence["reviewFailure"]["reviewSaved"] or evidence["reviewFailure"]["decision"] or evidence["reviewFailure"]["contract"] != "pending_review":
                problems.append("failure")
            if not evidence["rag"]["sourcesMatchTenant"] or not evidence["rag"]["paymentTextLocated"] or evidence["rag"]["otherHistory"] != 404:
                problems.append("rag")
            if any(str(item.get("located") or "").startswith(day110.TENANT_ID) for item in evidence["rag"]["otherSources"]):
                problems.append("rag-tenant")
            if evidence["historyAfterRestart"]["count"] != evidence["rag"]["history"]["count"] or evidence["historyAfterRestart"]["count"] < 4:
                problems.append("history")
            if evidence["modelOn"]["method"] != "model_structured" or evidence["modelOn"]["chatCalls"] != 1 or evidence["modelOn"]["chatCallsAfterSecondStart"] != 1:
                problems.append("model-on")
            if evidence["modelDecision"]["contract"] != "approved" or evidence["modelDecision"]["chatCalls"] != 1:
                problems.append("model-decision")
            if evidence["fallback"]["method"] != "keyword_fallback" or evidence["fallback"]["risks"] or evidence["fallback"]["chat200"] != 0:
                problems.append("fallback")
            evidence["problems"] = problems
            if problems:
                raise SystemExit("回归未通过 " + ",".join(problems))
    finally:
        live.kill_tree(vite)
        live.kill_tree(java)
        live.kill_tree(python)
        for handle in (java_log, python_log, vite_log):
            if handle is not None and not handle.closed:
                handle.close()
        secret_hit = False
        for path in OUT.glob("*.log"):
            text = path.read_text(encoding="utf-8", errors="replace")
            if api_key and api_key in text:
                secret_hit = True
            if re.search(r"(?<!\d)5432(?!\d)", text) or re.search(r"(?<!\d)6379(?!\d)", text) or ":9000" in text:
                evidence["forbiddenPort"] = path.name
        evidence["logContainsSecret"] = secret_hit
        (OUT / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({
            "problems": evidence.get("problems"),
            "notReady": evidence.get("notReady"),
            "keywordChatDelta": evidence.get("keywordChatDelta"),
            "decisions": evidence.get("decisions"),
            "reviewFailure": evidence.get("reviewFailure"),
            "rag": evidence.get("rag"),
            "historyAfterRestart": evidence.get("historyAfterRestart"),
            "modelOn": evidence.get("modelOn"),
            "modelDecision": evidence.get("modelDecision"),
            "fallback": evidence.get("fallback"),
            "browsers": {
                "business": evidence.get("businessBrowserExit"),
                "model": evidence.get("modelBrowserExit"),
                "fallback": evidence.get("fallbackBrowserExit"),
            },
            "logContainsSecret": evidence.get("logContainsSecret"),
            "forbiddenPort": evidence.get("forbiddenPort"),
        }, ensure_ascii=False))


if __name__ == "__main__":
    main()
