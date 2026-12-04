"""New PDF and DOCX ingestion on the isolated stack.

The embedding key comes from the gitignored day109 file, never the repository-root
.env. The script talks to Java only and does not print the key.
"""

from __future__ import annotations

import hashlib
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
from app.documents.extract import extract_document  # noqa: E402
from test_extract import _docx, _pdf_pages  # noqa: E402

OUT = TESTS / "_integration" / "day116"
EMBEDDING_ENV = TESTS / "_integration" / "day109" / "embedding.env"
BROWSER = OUT / "browser.mjs"
NODE_MODULES = TESTS / "_integration" / "day111" / "node_modules"
PDF_MARKER = "DAY116BPDFMARKER4C8E1A77"
DOCX_MARKER = "DAY116BDOCXMARKER9D2F6B05"
EMBED_OK = re.compile(r'/embeddings "HTTP/1\.1 200 OK"')
CONTENT_GET = "/internal/v1/files/{file_id}/content"


def filler(label: str, number: int) -> str:
    sentence = f"{label} section {number} records the commercial terms and the delivery schedule. "
    return sentence * 8


def build_files() -> dict[str, bytes]:
    pdf = _pdf_pages(
        [f"The unique marker {PDF_MARKER} belongs to this pdf only. " + filler("PDF", 1)]
        + [filler("PDF", number) for number in range(2, 7)]
    )
    docx = _docx(
        paragraphs=[f"The unique marker {DOCX_MARKER} belongs to this docx only. " + filler("DOCX", 1)]
        + [filler("DOCX", number) for number in range(2, 6)]
    )
    return {"pdf": pdf, "docx": docx}


def file_facts(kind: str, content: bytes) -> dict:
    extracted = extract_document(content, kind)
    return {
        "sha256": hashlib.sha256(content).hexdigest(),
        "bytes": len(content),
        "type": kind,
        "extractedChars": len(extracted.text),
        "pages": extracted.page_count,
        "paragraphs": extracted.paragraph_count,
        "markerPresent": (PDF_MARKER if kind == "pdf" else DOCX_MARKER) in extracted.text,
    }


def login(client: httpx.Client, code: str) -> str:
    response = client.post(
        "/api/auth/login",
        json={"tenantCode": code, "username": "owner", "password": day110.PASSWORD},
    )
    if response.status_code != 200:
        raise SystemExit(f"登录失败 {response.status_code}")
    return response.json()["data"]["token"]


def create_contract(client: httpx.Client, token: str, number: str) -> str:
    response = client.post(
        "/api/v1/contracts",
        headers=day110.auth(token),
        json={
            "contractNo": number,
            "title": "新文件入库验收",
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
        json={"fileId": file_id, "changeSummary": "新文件入库"},
    )
    if response.status_code != 200:
        raise SystemExit(f"创建版本失败 {response.status_code} {day110.message(response)}")
    return response.json()["data"]["versionId"]


def poll_knowledge(client: httpx.Client, token: str, contract_id: str, file_id: str) -> dict:
    deadline = time.monotonic() + 180
    last: dict = {}
    while time.monotonic() < deadline:
        last = live.knowledge_status(client, token, contract_id, file_id)
        data = (last.get("body") or {}).get("data") or {}
        if data.get("knowledgeStatus") in {"ready", "failed"}:
            return data
        time.sleep(1)
    return (last.get("body") or {}).get("data") or {"knowledgeStatus": "timeout"}


def psql_json(sql: str):
    result = live.docker(
        "exec", live.PG_NAME, "psql", "-U", "it_admin", "-d", "it_day104", "-At", "-c", sql,
    )
    if result.returncode != 0:
        raise SystemExit("隔离库查询失败")
    text = result.stdout.strip()
    if not text:
        return None
    return json.loads(text)


def snapshot(file_id: str, marker: str) -> dict:
    UUID(file_id)
    return psql_json(
        "select json_build_object("
        "'documents', count(distinct d.id), "
        "'chunks', count(c.id), "
        "'vectors', count(c.embedding), "
        "'minDims', min(vector_dims(c.embedding)), "
        "'maxDims', max(vector_dims(c.embedding)), "
        "'model', min(c.embedding_model), "
        "'markerChunks', count(*) filter (where strpos(c.content, "
        f"'{marker}') > 0), "
        "'tenantMismatch', count(*) filter (where c.tenant_id is not null and c.tenant_id <> "
        f"'{day110.TENANT_ID}'::uuid), "
        "'fileMismatch', count(*) filter (where d.file_id <> "
        f"'{file_id}'::uuid), "
        "'documentIds', coalesce(json_agg(distinct d.id::text) filter (where d.id is not null), '[]'::json)"
        ") from agent.knowledge_document d "
        "left join agent.knowledge_chunk c on c.document_id = d.id and c.tenant_id = d.tenant_id "
        f"where d.file_id = '{file_id}'::uuid and d.tenant_id = '{day110.TENANT_ID}'::uuid"
    )


def stored_file(file_id: str) -> dict:
    UUID(file_id)
    return psql_json(
        "select json_build_object('checksum', checksum_sha256, 'bucket', bucket_name, "
        "'objectKey', object_key, 'status', status, 'bytes', byte_size) "
        f"from business.stored_file where id = '{file_id}'::uuid"
    )


def job_row(file_id: str) -> dict:
    UUID(file_id)
    found = psql_json(
        "select coalesce(json_agg(json_build_object("
        "'status', status, 'stage', stage, 'checksum', checksum, 'attempt', attempt, "
        "'documentId', document_id::text)), '[]'::json) "
        f"from agent.knowledge_ingestion where file_id = '{file_id}'::uuid "
        f"and tenant_id = '{day110.TENANT_ID}'::uuid"
    )
    if not found:
        return {}
    return found[0]


def same_rows(left: dict, right: dict) -> bool:
    keys = ("documents", "chunks", "vectors", "minDims", "maxDims", "markerChunks", "tenantMismatch", "fileMismatch", "model")
    return all(left.get(key) == right.get(key) for key in keys) and sorted(left.get("documentIds") or []) == sorted(right.get("documentIds") or [])


def chunk_file(chunk_id: str) -> dict | None:
    try:
        UUID(chunk_id)
    except ValueError:
        return None
    rows = psql_json(
        "select json_build_object('fileId', d.file_id::text, 'tenantId', c.tenant_id::text, "
        "'documentId', d.id::text, 'chunkIndex', c.chunk_index) "
        "from agent.knowledge_chunk c join agent.knowledge_document d "
        "on d.id = c.document_id and d.tenant_id = c.tenant_id "
        f"where c.id = '{chunk_id}'::uuid"
    )
    return rows if isinstance(rows, dict) else None


def marker_elsewhere(file_id: str, marker: str) -> int:
    UUID(file_id)
    if not re.fullmatch(r"[A-Z0-9]+", marker):
        return -1
    row = psql_json(
        "select json_build_object('foreign', count(*)) "
        "from agent.knowledge_chunk c join agent.knowledge_document d "
        "on d.id = c.document_id and d.tenant_id = c.tenant_id "
        f"where strpos(c.content, '{marker}') > 0 and d.file_id <> '{file_id}'::uuid"
    )
    if not isinstance(row, dict):
        return -1
    return int(row["foreign"])


def chunk_has_marker(chunk_id: str, marker: str) -> bool:
    try:
        UUID(chunk_id)
    except ValueError:
        return False
    if not re.fullmatch(r"[A-Z0-9]+", marker):
        return False
    row = psql_json(
        "select json_build_object('hit', strpos(content, "
        f"'{marker}') > 0) from agent.knowledge_chunk "
        f"where id = '{chunk_id}'::uuid and tenant_id = '{day110.TENANT_ID}'::uuid"
    )
    return bool(isinstance(row, dict) and row.get("hit"))


def embed_count(path: Path) -> int:
    if not path.is_file():
        return 0
    return len(EMBED_OK.findall(path.read_text(encoding="utf-8", errors="replace")))


def content_gets(path: Path, file_id: str) -> int:
    if not path.is_file():
        return 0
    return path.read_text(encoding="utf-8", errors="replace").count(CONTENT_GET.format(file_id=file_id))


def minio_has(object_key: str) -> bool:
    listed = live.minio_objects()
    return any(object_key and object_key in line for line in listed)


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
    checked = []
    for item in sources:
        if not isinstance(item, dict) or not item.get("chunk_id"):
            continue
        located = chunk_file(str(item.get("chunk_id")))
        checked.append({
            "chunkId": item.get("chunk_id"),
            "fileId": None if not isinstance(located, dict) else located.get("fileId"),
            "tenantId": None if not isinstance(located, dict) else located.get("tenantId"),
            "documentId": None if not isinstance(located, dict) else located.get("documentId"),
        })
    return {"http": response.status_code, "sources": checked}


def prepare(client: httpx.Client, token: str, number: str, name: str, content: bytes, media: str) -> dict:
    contract_id = create_contract(client, token, number)
    uploaded = live.upload(client, token, name, content, media)
    file_id = uploaded["id"]
    live.link_file(client, token, contract_id, file_id)
    version_id = create_version(client, token, contract_id, file_id)
    return {
        "contractId": contract_id,
        "fileId": file_id,
        "versionId": version_id,
        "uploadChecksum": uploaded.get("checksumSha256"),
        "uploadStatus": uploaded.get("status"),
    }


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    modules = OUT / "node_modules"
    if not modules.exists():
        linked = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(modules), str(NODE_MODULES)],
            capture_output=True, text=True,
        )
        if linked.returncode != 0:
            raise SystemExit("无法复用已安装的浏览器依赖")
    infra = live.load_env_file(live.ENV_FILE)
    if infra.get("POSTGRES_PORT") != "55600" or infra.get("POSTGRES_DB") != "it_day104":
        raise SystemExit("PostgreSQL 不是隔离实例")
    if infra.get("REDIS_PORT") != "56400":
        raise SystemExit("Redis 不是隔离实例")
    if day110.port_open(live.JAVA_PORT) or day110.port_open(live.PYTHON_PORT) or day110.port_open(5173):
        raise SystemExit("18080、18000 或 5173 已被占用")
    identifier = live.docker(
        "exec", live.PG_NAME, "psql", "-U", "it_admin", "-d", "it_day104",
        "-Atc", "select system_identifier from pg_control_system()",
    ).stdout.strip()
    if identifier != "7715270955227738152":
        raise SystemExit("system_identifier 不是隔离库，停止")
    embedding = live.load_env_file(EMBEDDING_ENV)
    api_key = embedding.get("SILICONFLOW_API_KEY", "")
    if not api_key:
        raise SystemExit("隔离 embedding 配置缺少凭据")
    files = build_files()
    facts = {"pdf": file_facts("pdf", files["pdf"]), "docx": file_facts("docx", files["docx"])}
    if not facts["pdf"]["markerPresent"] or not facts["docx"]["markerPresent"]:
        raise SystemExit("测试标记没有进入解析文本")
    if PDF_MARKER.encode() in files["docx"] or DOCX_MARKER.encode() in files["pdf"]:
        raise SystemExit("测试标记串到了另一个文件")
    business_app = live.container_env(live.PG_NAME, "BUSINESS_APP_PASSWORD")
    business_migrator = live.container_env(live.PG_NAME, "BUSINESS_MIGRATOR_PASSWORD")
    minio_password = (TESTS / "_integration" / "day109" / "minio.secret").read_text(encoding="utf-8").strip()
    internal_token = os.urandom(18).hex()
    suffix = uuid4().hex[:8]
    evidence: dict = {
        "postgres": "127.0.0.1:55600/it_day104",
        "systemIdentifier": identifier,
        "rootEnvRead": False,
        "files": facts,
    }
    java_log = python_log = vite_log = None
    java = python = vite = None
    python_path = OUT / "python.log"
    java_path = OUT / "java.log"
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
            "AGENT_INTERNAL_TOKEN": internal_token,
            "JAVA_BASE_URL": f"http://127.0.0.1:{live.JAVA_PORT}",
            "SILICONFLOW_API_KEY": api_key,
            "SILICONFLOW_BASE_URL": embedding.get("SILICONFLOW_BASE_URL") or "https://api.siliconflow.cn/v1",
            "PYTHONUNBUFFERED": "1",
        })
        java_log = open(java_path, "w", encoding="utf-8")
        python_log = open(python_path, "w", encoding="utf-8")
        java = subprocess.Popen(
            [str(live.MVN), "-q", "spring-boot:run", "-Dspring-boot.run.profiles=dev"],
            cwd=live.JAVA_DIR, env=java_env, stdout=java_log, stderr=subprocess.STDOUT,
        )
        python = day110.start_python(python_env, python_log)
        live.wait_http(
            f"http://127.0.0.1:{live.JAVA_PORT}/actuator/health",
            lambda status, body: status == 200 and body.get("status") == "UP",
            150,
        )
        ready = day110.wait_ready()
        evidence["processes"] = {"java": "UP", "python": ready.get("status"), "postgres": ready.get("postgres")}
        with httpx.Client(base_url=f"http://127.0.0.1:{live.JAVA_PORT}", timeout=180) as client:
            owner = login(client, day110.OWNER_CODE)
            other = login(client, day110.OTHER_CODE)
            pdf = prepare(
                client, owner, f"IT116-PDF-{suffix}", "day116.pdf", files["pdf"], "application/pdf",
            )
            docx = prepare(
                client, owner, f"IT116-DOC-{suffix}", "day116.docx", files["docx"],
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
            pdf_stored = stored_file(pdf["fileId"])
            docx_stored = stored_file(docx["fileId"])
            evidence["uploaded"] = {
                "pdf": {**pdf, "stored": {key: value for key, value in pdf_stored.items() if key != "objectKey"},
                        "minio": minio_has(pdf_stored.get("objectKey") or ""),
                        "checksumMatches": pdf["uploadChecksum"] == facts["pdf"]["sha256"] == pdf_stored.get("checksum")},
                "docx": {**docx, "stored": {key: value for key, value in docx_stored.items() if key != "objectKey"},
                         "minio": minio_has(docx_stored.get("objectKey") or ""),
                         "checksumMatches": docx["uploadChecksum"] == facts["docx"]["sha256"] == docx_stored.get("checksum")},
            }
            embeds_before = embed_count(python_path)
            pdf_gets_before = content_gets(java_path, pdf["fileId"])
            pdf_trigger = live.trigger(client, owner, pdf["contractId"], pdf["fileId"])
            pdf_status = poll_knowledge(client, owner, pdf["contractId"], pdf["fileId"])
            time.sleep(0.5)
            pdf_rows = snapshot(pdf["fileId"], PDF_MARKER)
            evidence["pdfIngest"] = {
                "trigger": pdf_trigger["status"],
                "status": pdf_status.get("knowledgeStatus"),
                "stage": pdf_status.get("stage"),
                "documentId": pdf_status.get("documentId"),
                "contentGets": content_gets(java_path, pdf["fileId"]) - pdf_gets_before,
                "embeddingCalls": embed_count(python_path) - embeds_before,
                "rows": pdf_rows,
                "job": job_row(pdf["fileId"]),
            }
            embeds_before = embed_count(python_path)
            docx_gets_before = content_gets(java_path, docx["fileId"])
            docx_trigger = live.trigger(client, owner, docx["contractId"], docx["fileId"])
            docx_status = poll_knowledge(client, owner, docx["contractId"], docx["fileId"])
            time.sleep(0.5)
            docx_rows = snapshot(docx["fileId"], DOCX_MARKER)
            evidence["docxIngest"] = {
                "trigger": docx_trigger["status"],
                "status": docx_status.get("knowledgeStatus"),
                "stage": docx_status.get("stage"),
                "documentId": docx_status.get("documentId"),
                "contentGets": content_gets(java_path, docx["fileId"]) - docx_gets_before,
                "embeddingCalls": embed_count(python_path) - embeds_before,
                "rows": docx_rows,
                "job": job_row(docx["fileId"]),
            }
            embeds_before = embed_count(python_path)
            pdf_repeat = live.trigger(client, owner, pdf["contractId"], pdf["fileId"])
            docx_repeat = live.trigger(client, owner, docx["contractId"], docx["fileId"])
            pdf_repeat_status = poll_knowledge(client, owner, pdf["contractId"], pdf["fileId"])
            docx_repeat_status = poll_knowledge(client, owner, docx["contractId"], docx["fileId"])
            time.sleep(0.5)
            evidence["repeat"] = {
                "pdfHttp": pdf_repeat["status"],
                "docxHttp": docx_repeat["status"],
                "pdfStatus": pdf_repeat_status.get("knowledgeStatus"),
                "docxStatus": docx_repeat_status.get("knowledgeStatus"),
                "embeddingCalls": embed_count(python_path) - embeds_before,
                "pdfRows": snapshot(pdf["fileId"], PDF_MARKER),
                "docxRows": snapshot(docx["fileId"], DOCX_MARKER),
                "pdfJob": job_row(pdf["fileId"]),
                "docxJob": job_row(docx["fileId"]),
            }
            created = client.post("/api/v1/agent/conversations", headers=day110.auth(owner))
            conversation_id = created.json().get("data", {}).get("conversationId")
            embeds_before = embed_count(python_path)
            pdf_hits = ask(client, owner, conversation_id, PDF_MARKER)
            docx_hits = ask(client, owner, conversation_id, DOCX_MARKER)
            evidence["retrieval"] = {
                "queryEmbeddingCalls": embed_count(python_path) - embeds_before,
                "pdf": pdf_hits,
                "docx": docx_hits,
            }
            other_created = client.post("/api/v1/agent/conversations", headers=day110.auth(other))
            other_conversation = other_created.json().get("data", {}).get("conversationId")
            other_pdf = ask(client, other, other_conversation, PDF_MARKER) if other_conversation else {"http": 0, "sources": []}
            other_docx = ask(client, other, other_conversation, DOCX_MARKER) if other_conversation else {"http": 0, "sources": []}
            evidence["isolation"] = {
                "filePdf": client.get(f"/api/v1/files/{pdf['fileId']}", headers=day110.auth(other)).status_code,
                "fileDocx": client.get(f"/api/v1/files/{docx['fileId']}", headers=day110.auth(other)).status_code,
                "knowledgePdf": client.get(
                    f"/api/v1/contracts/{pdf['contractId']}/files/{pdf['fileId']}/knowledge",
                    headers=day110.auth(other),
                ).status_code,
                "knowledgeDocx": client.get(
                    f"/api/v1/contracts/{docx['contractId']}/files/{docx['fileId']}/knowledge",
                    headers=day110.auth(other),
                ).status_code,
                "contractPdf": client.get(f"/api/v1/contracts/{pdf['contractId']}", headers=day110.auth(other)).status_code,
                "retrievalPdf": other_pdf,
                "retrievalDocx": other_docx,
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
            browser_env = day110.scrub(os.environ)
            browser_env.update({
                "DAY116_BASE": "http://127.0.0.1:5173",
                "DAY116_OUT": str(OUT),
                "DAY116_PASSWORD": day110.PASSWORD,
                "DAY116_OWNER_CODE": day110.OWNER_CODE,
                "DAY116_PDF_CONTRACT": pdf["contractId"],
                "DAY116_DOCX_CONTRACT": docx["contractId"],
                "NODE_PATH": str(NODE_MODULES),
            })
            completed = subprocess.run(["node", str(BROWSER)], cwd=OUT, env=browser_env, text=True, capture_output=True)
            evidence["browserExit"] = completed.returncode
            browser_json = OUT / "browser.json"
            if browser_json.is_file():
                evidence["browser"] = json.loads(browser_json.read_text(encoding="utf-8"))
            if completed.returncode != 0:
                raise SystemExit((completed.stderr or completed.stdout or "浏览器验收失败")[-800:])
            problems = []
            for kind in ("pdf", "docx"):
                uploaded = evidence["uploaded"][kind]
                if not uploaded["minio"] or not uploaded["checksumMatches"]:
                    problems.append(f"{kind}-upload")
            for name in ("pdfIngest", "docxIngest"):
                item = evidence[name]
                rows = item["rows"]
                if item["trigger"] != 200 or item["status"] != "ready" or item["contentGets"] < 1 or item["embeddingCalls"] < 1:
                    problems.append(name)
                if rows["chunks"] < 1 or rows["vectors"] != rows["chunks"] or rows["minDims"] != 1024 or rows["maxDims"] != 1024 or rows["model"] != "Qwen/Qwen3-Embedding-0.6B":
                    problems.append(f"{name}-vectors")
                if rows["markerChunks"] < 1 or rows["tenantMismatch"] or rows["fileMismatch"] or rows["documents"] != 1:
                    problems.append(f"{name}-identity")
                if item["job"].get("status") != "ready" or item["job"].get("checksum") != evidence["files"][name[:3] if name.startswith("pdf") else "docx"]["sha256"]:
                    problems.append(f"{name}-job")
            if evidence["repeat"]["embeddingCalls"] != 0:
                problems.append("repeat-embedding")
            if not same_rows(evidence["repeat"]["pdfRows"], evidence["pdfIngest"]["rows"]) or not same_rows(evidence["repeat"]["docxRows"], evidence["docxIngest"]["rows"]):
                problems.append("repeat-rows")
            pdf_sources = evidence["retrieval"]["pdf"]["sources"]
            docx_sources = evidence["retrieval"]["docx"]["sources"]
            pdf_top = pdf_sources[0] if pdf_sources else {}
            docx_top = docx_sources[0] if docx_sources else {}
            if pdf_top.get("fileId") != pdf["fileId"] or pdf_top.get("tenantId") != day110.TENANT_ID or not chunk_has_marker(str(pdf_top.get("chunkId")), PDF_MARKER) or marker_elsewhere(pdf["fileId"], PDF_MARKER) != 0:
                problems.append("retrieve-pdf")
            if docx_top.get("fileId") != docx["fileId"] or docx_top.get("tenantId") != day110.TENANT_ID or not chunk_has_marker(str(docx_top.get("chunkId")), DOCX_MARKER) or marker_elsewhere(docx["fileId"], DOCX_MARKER) != 0:
                problems.append("retrieve-docx")
            if any(item.get("tenantId") != day110.TENANT_ID for item in pdf_sources + docx_sources):
                problems.append("retrieve-tenant")
            isolation = evidence["isolation"]
            if (isolation["filePdf"], isolation["fileDocx"], isolation["knowledgePdf"], isolation["knowledgeDocx"], isolation["contractPdf"]) != (404, 404, 404, 404, 404):
                problems.append("tenant-api")
            owned = {pdf["fileId"], docx["fileId"]}
            leaked = [
                item for item in isolation["retrievalPdf"]["sources"] + isolation["retrievalDocx"]["sources"]
                if item.get("fileId") in owned or item.get("tenantId") == day110.TENANT_ID
            ]
            if leaked:
                problems.append("tenant-retrieval")
            evidence["problems"] = problems
            if problems:
                raise SystemExit("验收未通过 " + ",".join(problems))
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
            "uploaded": evidence.get("uploaded"),
            "pdfIngest": evidence.get("pdfIngest"),
            "docxIngest": evidence.get("docxIngest"),
            "repeat": {
                key: value for key, value in (evidence.get("repeat") or {}).items() if "Rows" not in key and "Job" not in key
            },
            "retrieval": evidence.get("retrieval"),
            "isolation": {
                key: value for key, value in (evidence.get("isolation") or {}).items() if not key.startswith("retrieval")
            },
            "browserExit": evidence.get("browserExit"),
            "logContainsSecret": evidence.get("logContainsSecret"),
            "forbiddenPort": evidence.get("forbiddenPort"),
        }, ensure_ascii=False))


if __name__ == "__main__":
    main()
