"""Long-contract model review on the isolated stack.

The script reads the gitignored embedding env, never the repository-root .env.
It does not print the API key. Default batch size stays 6000 characters.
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
from app.agents.contract_review.model_review import plan_batches  # noqa: E402
from app.agents.contract_review.text import ContractChunk  # noqa: E402
from app.documents.extract import extract_document  # noqa: E402
from app.knowledge.chunking import chunk_text  # noqa: E402
from test_extract import _pdf_pages  # noqa: E402

OUT = TESTS / "_integration" / "day114"
EMBEDDING_ENV = TESTS / "_integration" / "day109" / "embedding.env"
BROWSER = OUT / "browser.mjs"
NODE_PATH = str(TESTS / "_integration" / "day111" / "node_modules")
BATCH_CHARS = 6000
PIECE_LINE = re.compile(r"合同模型批次 index=(\d+) total=(\d+) pieces=(\S+)")


def page_text(number: int) -> str:
    head = (
        f"CLAUSE {number:02d}. Payment term is clause {number:02d}. "
        "Confidentiality lasts two years. Liability remains with the supplier. "
    )
    filler = "The parties shall review commercial terms and keep written records of each change. "
    return head + filler * 5


def build_pdf() -> bytes:
    return _pdf_pages([page_text(number) for number in range(1, 37)])


def estimate_batches(content: bytes) -> dict:
    extracted = extract_document(content, "pdf")
    pieces = chunk_text(extracted.text)
    wrapped = [
        ContractChunk("doc", "sum", f"chunk-{item.chunk_index}", item.chunk_index, item.content)
        for item in pieces
    ]
    batches = plan_batches(wrapped, BATCH_CHARS)
    return {
        "extractedChars": len(extracted.text),
        "pages": extracted.page_count,
        "chunks": len(pieces),
        "batches": len(batches),
    }


def create_contract(client: httpx.Client, token: str, number: str) -> str:
    response = client.post(
        "/api/v1/contracts",
        headers=day110.auth(token),
        json={
            "contractNo": number,
            "title": "长合同模型审查",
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
        json={"fileId": file_id, "changeSummary": "长合同模型审查"},
    )
    if response.status_code != 200:
        raise SystemExit(f"创建版本失败 {response.status_code} {day110.message(response)}")
    return response.json()["data"]["versionId"]


def poll_knowledge(client: httpx.Client, token: str, contract_id: str, file_id: str) -> dict:
    deadline = time.monotonic() + 300
    last: dict = {}
    while time.monotonic() < deadline:
        last = live.knowledge_status(client, token, contract_id, file_id)
        data = (last.get("body") or {}).get("data") or {}
        if data.get("knowledgeStatus") in {"ready", "failed"}:
            return last
        time.sleep(1)
    return last


def query_json(sql: str):
    result = live.docker(
        "exec", live.PG_NAME, "psql", "-U", "it_admin", "-d", "it_day104", "-At", "-c", sql,
    )
    if result.returncode != 0:
        raise SystemExit("隔离库查询失败")
    return json.loads(result.stdout)


def load_chunks(file_id: str) -> list[ContractChunk]:
    UUID(file_id)
    rows = query_json(
        "select coalesce(json_agg(json_build_object("
        "'chunk_index', chunk_index, 'chunk_id', chunk_id, 'content', content, "
        "'document_id', document_id, 'checksum', checksum) "
        "order by chunk_index, chunk_id), '[]'::json) "
        "from ("
        "select c.chunk_index, c.id::text as chunk_id, c.content, "
        "d.id::text as document_id, d.file_checksum as checksum "
        "from agent.knowledge_chunk c "
        "join agent.knowledge_document d on d.id = c.document_id "
        f"where d.file_id = '{file_id}' and c.tenant_id = '{day110.TENANT_ID}' "
        "order by c.chunk_index, c.id) chunk_rows"
    )
    return [
        ContractChunk(row["document_id"], row["checksum"], row["chunk_id"], row["chunk_index"], row["content"])
        for row in rows
    ]


def parse_batches(log_text: str) -> list[dict]:
    found = []
    for match in PIECE_LINE.finditer(log_text):
        pieces = []
        for raw in match.group(3).split(","):
            index_text, chunk_id, length_text = raw.split(":", 2)
            pieces.append({"chunkIndex": int(index_text), "chunkId": chunk_id, "length": int(length_text)})
        found.append({"index": int(match.group(1)), "total": int(match.group(2)), "pieces": pieces})
    return found


def quote_in_database(chunk_id: str, excerpt: str) -> dict:
    UUID(chunk_id)
    if not excerpt or "$excerpt$" in excerpt:
        return {"cited": False, "others": None}
    rows = query_json(
        "select json_build_object('cited', strpos(content, $excerpt$"
        + excerpt
        + "$excerpt$) > 0, 'others', ("
        "select count(*) from agent.knowledge_chunk other "
        "where other.tenant_id = cited.tenant_id and other.id <> cited.id "
        "and strpos(other.content, $excerpt$"
        + excerpt
        + "$excerpt$) > 0)) "
        "from agent.knowledge_chunk cited "
        f"where cited.id = '{chunk_id}' and cited.tenant_id = '{day110.TENANT_ID}'"
    )
    return rows


def python_env(base: dict[str, str], *, fallback: bool) -> dict[str, str]:
    env = dict(base)
    env["CONTRACT_REVIEW_MODEL_ENABLED"] = "true"
    if fallback:
        env["SILICONFLOW_BASE_URL"] = "http://127.0.0.1:9"
        env["CHAT_TIMEOUT_SECONDS"] = "2"
    return env


def run_browser(env: dict[str, str], mode: str) -> subprocess.CompletedProcess[str]:
    browser_env = dict(env)
    browser_env["DAY114_MODE"] = mode
    browser_env["NODE_PATH"] = NODE_PATH
    return subprocess.run(
        ["node", str(BROWSER)],
        cwd=OUT, env=browser_env, text=True, capture_output=True,
    )


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    modules = OUT / "node_modules"
    if not modules.exists():
        linked = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(modules), NODE_PATH],
            capture_output=True, text=True,
        )
        if linked.returncode != 0:
            raise SystemExit("无法复用已安装的浏览器依赖")
    pdf = build_pdf()
    estimate = estimate_batches(pdf)
    if estimate["batches"] < 2 or estimate["chunks"] < 2:
        raise SystemExit(f"测试合同不足以产生多个批次 {estimate}")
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
        "batchChars": BATCH_CHARS,
        "javaStreamReadTimeout": "240s test process only",
        "estimate": estimate,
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
            "AGENT_SERVICE_STREAM_READ_TIMEOUT": "240s",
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
        day110.grant_review_roles()
        with httpx.Client(base_url=f"http://127.0.0.1:{live.JAVA_PORT}", timeout=120) as client:
            token = live.login(client, day110.OWNER_CODE, day110.PASSWORD)
            other_token = live.login(client, day110.OTHER_CODE, day110.PASSWORD)
            contract_id = create_contract(client, token, f"IT114-MD-{suffix}")
            uploaded = live.upload(client, token, "long-contract.pdf", pdf, "application/pdf")
            file_id = uploaded["id"]
            live.link_file(client, token, contract_id, file_id)
            started = live.trigger(client, token, contract_id, file_id)
            knowledge = poll_knowledge(client, token, contract_id, file_id)
            knowledge_data = (knowledge.get("body") or {}).get("data") or {}
            evidence["knowledge"] = {
                "trigger": started.get("status"),
                "status": knowledge_data.get("knowledgeStatus"),
                "fileId": file_id,
            }
            if knowledge_data.get("knowledgeStatus") != "ready":
                raise SystemExit(f"长合同入库未完成 {knowledge_data.get('knowledgeStatus')}")
            chunks = load_chunks(file_id)
            expected = plan_batches(chunks, BATCH_CHARS)
            evidence["storedChunks"] = {
                "chunks": len(chunks),
                "batches": len(expected),
                "chars": sum(len(chunk.content) for chunk in chunks),
            }
            if len(chunks) < 2 or len(expected) < 2:
                raise SystemExit("入库后的合同没有产生多个模型批次")
            version_id = create_version(client, token, contract_id, file_id)
            denied = client.get(f"/api/v1/contracts/{contract_id}", headers=day110.auth(other_token))
            evidence["crossTenantBeforeBrowser"] = denied.status_code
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
                "DAY114_BASE": "http://127.0.0.1:5173",
                "DAY114_OUT": str(OUT),
                "DAY114_PASSWORD": day110.PASSWORD,
                "DAY114_OWNER_CODE": day110.OWNER_CODE,
                "DAY114_OTHER_CODE": day110.OTHER_CODE,
                "DAY114_CONTRACT": contract_id,
                "DAY114_FILE": file_id,
            })
            completed = run_browser(browser_env, "model")
            evidence["browserExit"] = completed.returncode
            evidence["browserError"] = (completed.stderr or completed.stdout or "")[-800:]
            if (OUT / "browser.json").is_file():
                evidence["browser"] = json.loads((OUT / "browser.json").read_text(encoding="utf-8"))
            time.sleep(1)
            python_log.flush()
            log_text = (OUT / "python.log").read_text(encoding="utf-8", errors="replace")
            logged = parse_batches(log_text)
            chat_calls = len(re.findall(r'chat/completions "HTTP/1\.1 200 OK"', log_text))
            approval_id = next(
                (
                    step.get("approvalId")
                    for step in (evidence.get("browser") or {}).get("steps") or []
                    if step.get("approvalId")
                ),
                None,
            )
            task = None
            review = {}
            if approval_id:
                stored_task = client.get(
                    f"/api/v1/approval-tasks/{approval_id}",
                    headers=day110.auth(token),
                )
                if stored_task.status_code == 200:
                    task = stored_task.json().get("data") or {}
            if task and task.get("approvalId"):
                stored = client.get(
                    f"/api/v1/approval-tasks/{task['approvalId']}",
                    headers=day110.auth(token),
                )
                if stored.status_code == 200:
                    task = stored.json().get("data") or task
                    raw_review = task.get("reviewResult")
                    review = json.loads(raw_review) if isinstance(raw_review, str) else {}
            expected_pieces = [
                [
                    {"chunkIndex": piece.chunk_index, "chunkId": piece.chunk_id, "length": len(piece.content)}
                    for piece in batch
                ]
                for batch in expected
            ]
            logged_pieces = [item["pieces"] for item in logged]
            coverage = []
            for chunk in chunks:
                related = [piece for batch in expected for piece in batch if piece.chunk_id == chunk.chunk_id]
                coverage.append({
                    "chunkIndex": chunk.chunk_index,
                    "length": len(chunk.content),
                    "pieceLengths": [len(piece.content) for piece in related],
                    "joined": "".join(piece.content for piece in related) == chunk.content,
                    "batches": sorted({
                        index for index, batch in enumerate(expected, start=1)
                        if any(piece.chunk_id == chunk.chunk_id for piece in batch)
                    }),
                })
            quotes = []
            for risk in review.get("risks") or []:
                if risk.get("evidence_status") != "verified_contract_text":
                    continue
                checked = quote_in_database(str(risk.get("chunk_id")), str(risk.get("original_text") or ""))
                quotes.append({
                    "chunkId": risk.get("chunk_id"),
                    "chunkIndex": risk.get("chunk_index"),
                    "database": checked,
                    "excerptChars": len(str(risk.get("original_text") or "")),
                })
            evidence["model"] = {
                "contractId": contract_id,
                "fileId": file_id,
                "versionId": version_id,
                "approvalId": (task or {}).get("approvalId"),
                "approvalStatus": (task or {}).get("status"),
                "decision": (task or {}).get("decision"),
                "method": review.get("method"),
                "source": review.get("source"),
                "idsMatch": (
                    review.get("contractId") == contract_id
                    and review.get("fileId") == file_id
                    and review.get("versionId") == version_id
                    and (task or {}).get("contractId") == contract_id
                    and (task or {}).get("fileId") == file_id
                    and (task or {}).get("versionId") == version_id
                ),
                "chunkCount": len(chunks),
                "expectedBatches": len(expected),
                "loggedBatches": len(logged),
                "loggedTotals": [item["total"] for item in logged],
                "loggedOrder": [item["index"] for item in logged],
                "piecesMatchPlan": logged_pieces == expected_pieces,
                "coverageComplete": all(item["joined"] and len(item["batches"]) == 1 for item in coverage),
                "chatCalls": chat_calls,
                "chatCallsMatchBatches": chat_calls == len(expected) == len(logged),
                "riskCount": len(review.get("risks") or []),
                "quotes": quotes,
            }
            live.kill_tree(python)
            python = None
            python_log.close()
            fallback_log = open(OUT / "python-fallback.log", "w", encoding="utf-8")
            python_log = fallback_log
            python = day110.start_python(python_env(base_python, fallback=True), python_log)
            day110.wait_ready()
            fallback_contract = create_contract(client, token, f"IT114-FB-{suffix}")
            live.link_file(client, token, fallback_contract, day110.READY_FILE_ID)
            fallback_version = create_version(client, token, fallback_contract, day110.READY_FILE_ID)
            created = client.post(
                f"/api/v1/contracts/{fallback_contract}/reviews",
                headers=day110.auth(token),
                json={"versionId": fallback_version},
            )
            approval_id = created.json().get("data", {}).get("approvalId") if created.status_code == 200 else None
            run = client.post(f"/api/v1/approval-tasks/{approval_id}/run", headers=day110.auth(token)) if approval_id else None
            stored = client.get(f"/api/v1/approval-tasks/{approval_id}", headers=day110.auth(token)) if approval_id else None
            fallback_review = {}
            if stored is not None and stored.status_code == 200:
                raw_review = stored.json().get("data", {}).get("reviewResult")
                fallback_review = json.loads(raw_review) if isinstance(raw_review, str) else {}
            evidence["fallback"] = {
                "contractId": fallback_contract,
                "http": None if run is None else run.status_code,
                "method": fallback_review.get("method"),
                "risks": fallback_review.get("risks"),
                "hasPaymentFinding": any(
                    isinstance(item, dict) and item.get("code") == "payment_term"
                    for item in fallback_review.get("findings") or []
                ),
            }
            browser_env.update({
                "DAY114_CONTRACT": fallback_contract,
                "DAY114_APPROVAL": approval_id or "",
                "DAY114_FILE": day110.READY_FILE_ID,
            })
            fallback_browser = run_browser(browser_env, "fallback")
            evidence["fallbackBrowserExit"] = fallback_browser.returncode
            if (OUT / "fallback-browser.json").is_file():
                evidence["fallbackBrowser"] = json.loads((OUT / "fallback-browser.json").read_text(encoding="utf-8"))
            if completed.returncode != 0:
                raise SystemExit(evidence["browserError"] or "浏览器验收失败")
            model = evidence["model"]
            if not model["chatCallsMatchBatches"] or not model["piecesMatchPlan"] or not model["coverageComplete"]:
                raise SystemExit("模型批次与入库分块不一致")
            if model["method"] != "model_structured" or not model["idsMatch"] or not model["quotes"]:
                raise SystemExit("模型结果没有保存为可追溯的结构化风险")
            if not all(item.get("database", {}).get("cited") for item in model["quotes"]):
                raise SystemExit("原文摘录不是对应分块的连续子串")
            if evidence["fallback"]["method"] != "keyword_fallback" or evidence["fallback"]["risks"]:
                raise SystemExit("模型失败后没有降级到关键词审查")
            if fallback_browser.returncode != 0:
                raise SystemExit("关键词降级页面验收失败")
    finally:
        live.kill_tree(vite)
        live.kill_tree(java)
        live.kill_tree(python)
        for handle in (java_log, python_log, vite_log):
            if handle is not None and not handle.closed:
                handle.close()
        secret_hit = False
        for name in ("java.log", "python.log", "python-fallback.log", "vite.log"):
            path = OUT / name
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if api_key and api_key in text:
                secret_hit = True
            if re.search(r"(?<!\d)5432(?!\d)", text) or re.search(r"(?<!\d)6379(?!\d)", text) or ":9000" in text:
                evidence["forbiddenPort"] = name
        evidence["logContainsSecret"] = secret_hit
        (OUT / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({
            "estimate": evidence.get("estimate"),
            "storedChunks": evidence.get("storedChunks"),
            "model": {
                key: value for key, value in (evidence.get("model") or {}).items() if key != "quotes"
            } | {"quoteCount": len((evidence.get("model") or {}).get("quotes") or [])},
            "browserExit": evidence.get("browserExit"),
            "fallback": evidence.get("fallback"),
            "fallbackBrowserExit": evidence.get("fallbackBrowserExit"),
            "logContainsSecret": evidence.get("logContainsSecret"),
            "forbiddenPort": evidence.get("forbiddenPort"),
            "error": evidence.get("browserError"),
        }, ensure_ascii=False))


if __name__ == "__main__":
    main()
