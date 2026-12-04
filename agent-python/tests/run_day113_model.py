"""Live model review on the isolated stack, then a forced keyword fallback.

The script reads the gitignored embedding env, never the repository-root .env.
It does not print the API key.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import UUID, uuid4

import httpx

ROOT = Path(__file__).resolve().parents[2]
PY_DIR = ROOT / "agent-python"
TESTS = PY_DIR / "tests"
sys.path.insert(0, str(TESTS))

import run_day109_live as live  # noqa: E402
import run_day110_review as day110  # noqa: E402

OUT = TESTS / "_integration" / "day113"
EMBEDDING_ENV = TESTS / "_integration" / "day109" / "embedding.env"


def create_contract(client: httpx.Client, token: str, number: str) -> str:
    response = client.post(
        "/api/v1/contracts",
        headers=day110.auth(token),
        json={
            "contractNo": number,
            "title": "模型审查验收合同",
            "contractType": "service",
            "counterpartyName": "隔离对手方",
            "amount": 1000,
            "currency": "CNY",
        },
    )
    if response.status_code != 200:
        raise SystemExit(f"创建合同失败 {response.status_code} {day110.message(response)}")
    return response.json()["data"]["id"]


def create_version(client: httpx.Client, token: str, contract_id: str) -> str:
    response = client.post(
        f"/api/v1/contracts/{contract_id}/versions",
        headers=day110.auth(token),
        json={"fileId": day110.READY_FILE_ID, "changeSummary": "模型审查"},
    )
    if response.status_code != 200:
        raise SystemExit(f"创建版本失败 {response.status_code} {day110.message(response)}")
    return response.json()["data"]["versionId"]


def chunk_text(chunk_id: str) -> str:
    UUID(chunk_id)
    result = live.docker(
        "exec", live.PG_NAME, "psql", "-U", "it_admin", "-d", "it_day104", "-At",
        "-c",
        "select content from agent.knowledge_chunk "
        f"where id = '{chunk_id}' and tenant_id = '{day110.TENANT_ID}'",
    )
    return result.stdout.strip()


def python_env(base: dict[str, str], *, fallback: bool) -> dict[str, str]:
    env = dict(base)
    env["CONTRACT_REVIEW_MODEL_ENABLED"] = "true"
    if fallback:
        env["SILICONFLOW_BASE_URL"] = "http://127.0.0.1:9"
        env["CHAT_TIMEOUT_SECONDS"] = "2"
    return env


def start_review(client: httpx.Client, token: str, contract_id: str) -> dict:
    version_id = create_version(client, token, contract_id)
    created = client.post(
        f"/api/v1/contracts/{contract_id}/reviews",
        headers=day110.auth(token),
        json={"versionId": version_id},
    )
    if created.status_code != 200:
        raise SystemExit(f"审查启动失败 {created.status_code} {day110.message(created)}")
    approval = created.json()["data"]
    run = client.post(f"/api/v1/approval-tasks/{approval['approvalId']}/run", headers=day110.auth(token))
    events = day110.parse_sse(run.text)
    stored = client.get(f"/api/v1/approval-tasks/{approval['approvalId']}", headers=day110.auth(token))
    review_text = stored.json().get("data", {}).get("reviewResult") if stored.status_code == 200 else None
    review = json.loads(review_text) if isinstance(review_text, str) else None
    return {
        "http": run.status_code,
        "events": [item["event"] for item in events],
        "approval": approval,
        "versionId": version_id,
        "review": review,
        "sseReview": day110.review_event(events),
    }


def verify_quotes(review: dict) -> list[dict]:
    checked = []
    for risk in review.get("risks") or []:
        if risk.get("evidence_status") != "verified_contract_text":
            checked.append({"status": risk.get("evidence_status"), "matched": False})
            continue
        content = chunk_text(str(risk.get("chunk_id")))
        excerpt = str(risk.get("original_text") or "")
        checked.append({
            "chunkId": risk.get("chunk_id"),
            "chunkIndex": risk.get("chunk_index"),
            "matched": bool(excerpt) and excerpt in content,
            "excerpt": excerpt[:180],
        })
    return checked


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    infra = live.load_env_file(live.ENV_FILE)
    if infra.get("POSTGRES_PORT") != "55600" or infra.get("POSTGRES_DB") != "it_day104":
        raise SystemExit("PostgreSQL 不是隔离实例")
    if day110.port_open(live.JAVA_PORT) or day110.port_open(live.PYTHON_PORT):
        raise SystemExit("18080 或 18000 已被占用")
    identifier = live.docker(
        "exec", live.PG_NAME, "psql", "-U", "it_admin", "-d", "it_day104",
        "-Atc", "select system_identifier from pg_control_system()",
    ).stdout.strip()
    if identifier != "7715270955227738152":
        raise SystemExit("system_identifier 不是隔离库")
    embedding = live.load_env_file(EMBEDDING_ENV)
    api_key = embedding.get("SILICONFLOW_API_KEY", "")
    if not api_key:
        raise SystemExit("隔离 embedding 配置缺少聊天凭据")
    business_app = live.container_env(live.PG_NAME, "BUSINESS_APP_PASSWORD")
    business_migrator = live.container_env(live.PG_NAME, "BUSINESS_MIGRATOR_PASSWORD")
    minio_password = (TESTS / "_integration" / "day109" / "minio.secret").read_text(encoding="utf-8").strip()
    internal_token = os.urandom(18).hex()
    suffix = uuid4().hex[:8]
    evidence: dict = {
        "postgres": "127.0.0.1:55600/it_day104",
        "systemIdentifier": identifier,
        "rootEnvRead": False,
        "modelEnabled": True,
    }
    java_log = python_log = None
    java = python = None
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
        java_log = open(OUT / "java.log", "w", encoding="utf-8")
        python_log = open(OUT / "python.log", "w", encoding="utf-8")
        java = subprocess.Popen(
            [str(live.MVN), "-q", "spring-boot:run", "-Dspring-boot.run.profiles=dev"],
            cwd=live.JAVA_DIR, env=java_env, stdout=java_log, stderr=subprocess.STDOUT,
        )
        python = day110.start_python(python_env(base_python, fallback=False), python_log)
        live.wait_http(
            f"http://127.0.0.1:{live.JAVA_PORT}/actuator/health",
            lambda status, body: status == 200 and body.get("status") == "UP",
            150,
        )
        ready = day110.wait_ready()
        evidence["processes"] = {"java": "UP", "python": ready.get("status"), "postgres": ready.get("postgres")}
        with httpx.Client(base_url=f"http://127.0.0.1:{live.JAVA_PORT}", timeout=180) as client:
            token = live.login(client, day110.OWNER_CODE, day110.PASSWORD)
            model_contract = create_contract(client, token, f"IT113-MD-{suffix}")
            live.link_file(client, token, model_contract, day110.READY_FILE_ID)
            model_run = start_review(client, token, model_contract)
            review = model_run["review"] or {}
            quotes = verify_quotes(review) if review.get("method") == "model_structured" else []
            evidence["model"] = {
                "contractId": model_contract,
                "approvalId": model_run["approval"]["approvalId"],
                "events": model_run["events"],
                "http": model_run["http"],
                "method": review.get("method"),
                "source": review.get("source"),
                "contractMatches": review.get("contractId") == model_run["approval"].get("contractId"),
                "fileMatches": review.get("fileId") == model_run["approval"].get("fileId") == day110.READY_FILE_ID,
                "versionMatches": review.get("versionId") == model_run["approval"].get("versionId") == model_run["versionId"],
                "riskCount": len(review.get("risks") or []),
                "quotes": quotes,
                "sseMatchesStored": model_run["sseReview"] == review if review else False,
            }
            if review.get("method") != "model_structured" or not quotes or not all(item.get("matched") for item in quotes):
                raise SystemExit("真实模型审查没有通过原文校验")
            approved = client.post(
                f"/api/v1/approval-tasks/{model_run['approval']['approvalId']}/approve",
                headers=day110.auth(token),
                json={"version": 0, "reason": "模型审查验收"},
            )
            resumed = client.post(
                f"/api/v1/approval-tasks/{model_run['approval']['approvalId']}/resume",
                headers=day110.auth(token),
            )
            resume_events = day110.parse_sse(resumed.text)
            evidence["resume"] = {
                "approve": approved.status_code,
                "resume": resumed.status_code,
                "events": [item["event"] for item in resume_events],
                "applied": day110.applied_value(resume_events),
            }
            if evidence["resume"]["events"] != ["run_resumed", "approval_completed", "run_completed"]:
                raise SystemExit("批准后的恢复事件不正确")
            if evidence["resume"]["applied"] != 1:
                raise SystemExit("恢复没有按一次审批完成")
            live.kill_tree(python)
            python = None
            python_log.close()
            fallback_log = open(OUT / "python-fallback.log", "w", encoding="utf-8")
            python_log = fallback_log
            python = day110.start_python(python_env(base_python, fallback=True), python_log)
            day110.wait_ready()
            fallback_contract = create_contract(client, token, f"IT113-FB-{suffix}")
            live.link_file(client, token, fallback_contract, day110.READY_FILE_ID)
            fallback_run = start_review(client, token, fallback_contract)
            fallback_review = fallback_run["review"] or {}
            evidence["fallback"] = {
                "contractId": fallback_contract,
                "events": fallback_run["events"],
                "http": fallback_run["http"],
                "method": fallback_review.get("method"),
                "hasPaymentFinding": any(
                    isinstance(item, dict) and item.get("code") == "payment_term"
                    for item in fallback_review.get("findings") or []
                ),
                "risks": fallback_review.get("risks"),
            }
            if fallback_review.get("method") != "keyword_fallback" or fallback_review.get("risks"):
                raise SystemExit("模型失败后没有降级到关键词审查")
    finally:
        live.kill_tree(java)
        live.kill_tree(python)
        if java_log is not None and not java_log.closed:
            java_log.close()
        if python_log is not None and not python_log.closed:
            python_log.close()
        secret_hit = False
        for name in ("java.log", "python.log", "python-fallback.log"):
            path = OUT / name
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if api_key and api_key in text:
                secret_hit = True
            if "5432" in text or "6379" in text or ":9000" in text:
                evidence["forbiddenPort"] = name
        evidence["logContainsSecret"] = secret_hit
        (OUT / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({
            "method": (evidence.get("model") or {}).get("method"),
            "quotes": (evidence.get("model") or {}).get("quotes"),
            "resume": evidence.get("resume"),
            "fallback": evidence.get("fallback"),
            "logContainsSecret": evidence.get("logContainsSecret"),
            "forbiddenPort": evidence.get("forbiddenPort"),
        }, ensure_ascii=False))


if __name__ == "__main__":
    main()
