"""Browser acceptance for the contract review pages.

Java 18080, Python 18000, and Vite 5173 use the isolated database, Redis, and
MinIO. The browser talks only to Vite, which proxies /api to Java.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
PY_DIR = ROOT / "agent-python"
TESTS = PY_DIR / "tests"
FRONTEND = ROOT / "frontend"
sys.path.insert(0, str(TESTS))

import run_day109_live as live  # noqa: E402
import run_day110_review as day110  # noqa: E402
from test_extract import _pdf_pages  # noqa: E402

OUT = TESTS / "_integration" / "day111"
READY_FILE_ID = day110.READY_FILE_ID
PASSWORD = day110.PASSWORD


def start_python(env: dict[str, str], log) -> subprocess.Popen:
    return subprocess.Popen(
        [str(PY_DIR / ".venv" / "Scripts" / "python.exe"), "-m", "uvicorn",
         "app.main:app", "--host", "127.0.0.1", "--port", str(live.PYTHON_PORT)],
        cwd=PY_DIR, env=env, stdout=log, stderr=subprocess.STDOUT,
    )


def create_contract(client: httpx.Client, token: str, number: str) -> str:
    response = client.post(
        "/api/v1/contracts",
        headers=day110.auth(token),
        json={
            "contractNo": number,
            "title": "浏览器验收合同",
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
        json={"fileId": file_id, "changeSummary": "浏览器验收"},
    )
    if response.status_code != 200:
        raise SystemExit(f"创建版本失败 {response.status_code} {day110.message(response)}")
    return response.json()["data"]["versionId"]


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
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
    business_app = live.container_env(live.PG_NAME, "BUSINESS_APP_PASSWORD")
    business_migrator = live.container_env(live.PG_NAME, "BUSINESS_MIGRATOR_PASSWORD")
    minio_password = (TESTS / "_integration" / "day109" / "minio.secret").read_text(encoding="utf-8").strip()
    internal_token = os.urandom(18).hex()
    jwt_secret = os.urandom(36).hex()
    suffix = os.urandom(3).hex()
    evidence: dict = {
        "postgres": "127.0.0.1:55600/it_day104",
        "redis": "127.0.0.1:56400",
        "minio": "127.0.0.1:9100",
        "systemIdentifier": identifier,
        "frontendProxy": "http://127.0.0.1:18080",
        "rootEnvRead": False,
    }
    java_log = python_log = vite_log = None
    java = python = vite = None
    try:
        java_env = day110.scrub(os.environ)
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
        python_env = day110.scrub(os.environ)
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
        java_log = open(OUT / "java.log", "w", encoding="utf-8")
        python_log = open(OUT / "python.log", "w", encoding="utf-8")
        java = subprocess.Popen(
            [str(live.MVN), "-q", "spring-boot:run", "-Dspring-boot.run.profiles=dev"],
            cwd=live.JAVA_DIR, env=java_env, stdout=java_log, stderr=subprocess.STDOUT,
        )
        python = start_python(python_env, python_log)
        live.wait_http(
            f"http://127.0.0.1:{live.JAVA_PORT}/actuator/health",
            lambda status, body: status == 200 and body.get("status") == "UP",
            150,
        )
        python_health = live.wait_http(
            f"http://127.0.0.1:{live.PYTHON_PORT}/api/v1/ready",
            lambda status, body: status == 200 and body.get("status") == "ready",
            90,
        )
        evidence["processes"] = {"java": "UP", "python": python_health.get("status"), "postgres": python_health.get("postgres")}
        day110.grant_review_roles()
        with httpx.Client(base_url=f"http://127.0.0.1:{live.JAVA_PORT}", timeout=60) as client:
            token = live.login(client, day110.OWNER_CODE, PASSWORD)
            not_ready_contract = create_contract(client, token, f"IT111-NR-{suffix}")
            uploaded = live.upload(client, token, "not-ready.pdf", _pdf_pages(["This file is not ingested."]), "application/pdf")
            live.link_file(client, token, not_ready_contract, uploaded["id"])
            create_version(client, token, not_ready_contract, uploaded["id"])
            ready_contract = create_contract(client, token, f"IT111-RD-{suffix}")
            live.link_file(client, token, ready_contract, READY_FILE_ID)
            create_version(client, token, ready_contract, READY_FILE_ID)
            ready_knowledge = client.get(
                f"/api/v1/contracts/{ready_contract}/files/{READY_FILE_ID}/knowledge",
                headers=day110.auth(token),
            )
            not_ready_knowledge = client.get(
                f"/api/v1/contracts/{not_ready_contract}/files/{uploaded['id']}/knowledge",
                headers=day110.auth(token),
            )
        evidence["seed"] = {
            "notReadyContract": not_ready_contract,
            "readyContract": ready_contract,
            "readyKnowledge": ready_knowledge.json().get("data", {}).get("knowledgeStatus"),
            "notReadyKnowledge": not_ready_knowledge.json().get("data", {}).get("knowledgeStatus"),
        }
        if evidence["seed"]["readyKnowledge"] != "ready" or evidence["seed"]["notReadyKnowledge"] == "ready":
            raise SystemExit("验收数据的知识状态不符合预期")
        vite_env = day110.scrub(os.environ)
        vite_env["JAVA_PROXY_TARGET"] = f"http://127.0.0.1:{live.JAVA_PORT}"
        vite_env["BROWSER"] = "none"
        vite_log = open(OUT / "vite.log", "w", encoding="utf-8")
        vite = subprocess.Popen(
            ["npm.cmd", "run", "dev", "--", "--host", "127.0.0.1", "--port", "5173", "--strictPort"],
            cwd=FRONTEND, env=vite_env, stdout=vite_log, stderr=subprocess.STDOUT,
        )
        live.wait_http("http://127.0.0.1:5173/", lambda status, body: status == 200, 90)
        browser_env = day110.scrub(os.environ)
        browser_env.update({
            "DAY111_BASE": "http://127.0.0.1:5173",
            "DAY111_OUT": str(OUT),
            "DAY111_PASSWORD": PASSWORD,
            "DAY111_OWNER_CODE": day110.OWNER_CODE,
            "DAY111_OTHER_CODE": day110.OTHER_CODE,
            "DAY111_NOT_READY_CONTRACT": not_ready_contract,
            "DAY111_READY_CONTRACT": ready_contract,
            "DAY111_NOT_READY_NO": f"IT111-NR-{suffix}",
            "DAY111_READY_NO": f"IT111-RD-{suffix}",
            "DAY111_READY_FILE": READY_FILE_ID,
        })
        completed = subprocess.run(
            ["node", str(OUT / "browser.mjs")],
            cwd=OUT, env=browser_env, text=True, capture_output=True,
        )
        evidence["browserExit"] = completed.returncode
        evidence["browserError"] = (completed.stderr or completed.stdout or "")[-500:]
        browser_path = OUT / "browser.json"
        if browser_path.is_file():
            evidence["browser"] = json.loads(browser_path.read_text(encoding="utf-8"))
        if completed.returncode != 0:
            raise SystemExit(evidence["browserError"] or "浏览器验收失败")
    finally:
        live.kill_tree(vite)
        live.kill_tree(java)
        live.kill_tree(python)
        for handle in (java_log, python_log, vite_log):
            if handle is not None and not handle.closed:
                handle.close()
        public = {
            "postgres": evidence.get("postgres"),
            "systemIdentifier": evidence.get("systemIdentifier"),
            "processes": evidence.get("processes"),
            "seed": evidence.get("seed"),
            "browserExit": evidence.get("browserExit"),
            "browser": evidence.get("browser"),
            "browserError": evidence.get("browserError"),
        }
        (OUT / "evidence.json").write_text(json.dumps(public, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({
            "seed": evidence.get("seed"),
            "browserExit": evidence.get("browserExit"),
            "passed": (evidence.get("browser") or {}).get("passed"),
            "error": (evidence.get("browser") or {}).get("error") or evidence.get("browserError"),
        }, ensure_ascii=False))


if __name__ == "__main__":
    main()
