"""Live Java process, Python process, isolated MinIO, and isolated PostgreSQL.

The script never reads the repository-root .env. Database passwords come from
the day104 integration file and the isolated container environment. Nothing
secret is written to the evidence file.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg

ROOT = Path(__file__).resolve().parents[2]
JAVA_DIR = ROOT / "backend-java"
PY_DIR = ROOT / "agent-python"
ENV_FILE = PY_DIR / "tests" / "_integration" / "it.env"
OUT = PY_DIR / "tests" / "_integration" / "day109"
JAVA = Path(r"D:\Programs\PyCharm 2026.2.1\jbr\bin\java.exe")
JAVAC = Path(r"D:\Programs\PyCharm 2026.2.1\jbr\bin\javac.exe")
MVN = Path(r"D:\Programs\maven\apache-maven-3.9.11\bin\mvn.cmd")
DOCKER = Path(r"C:\Users\kongmo\AppData\Local\Programs\DockerDesktop\resources\bin\docker.exe")
MINIO_IMAGE = "ghcr.io/tsouza/cerberus-mirror/minio/minio:RELEASE.2025-09-07T16-13-09Z"
MINIO_NAME = "enterprise-agent-it-minio"
PG_NAME = "enterprise-agent-it-pg"
JAVA_PORT = 18080
PYTHON_PORT = 18000
MINIO_PORT = 9100
FORBIDDEN_PORTS = {"5432", "6379", "9000", "55540", "56390"}
KNOWN_IDENTIFIERS = {"7706444388902686758", "7713836660027031590"}


def load_env_file(path: Path) -> dict[str, str]:
    if path.name == ".env" or path.resolve() == (ROOT / ".env").resolve():
        raise SystemExit("拒绝读取仓库根目录 .env")
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def docker(*args: str, check: bool = True, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [str(DOCKER), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise SystemExit(f"docker {args[0]} 失败: {detail[:240]}")
    return result


def container_env(name: str, key: str) -> str:
    result = docker("exec", name, "printenv", key)
    value = result.stdout.strip()
    if not value:
        raise SystemExit(f"隔离容器缺少 {key}")
    return value


def ensure_minio(password: str) -> str:
    secret_path = OUT / "minio.secret"
    state = docker("inspect", "-f", "{{.State.Status}}", MINIO_NAME, check=False)
    if state.returncode == 0:
        label = docker(
            "inspect", "-f", '{{index .Config.Labels "enterprise-agent.purpose"}}', MINIO_NAME
        ).stdout.strip()
        if label != "day109-integration":
            raise SystemExit("同名 MinIO 容器没有本次隔离标签，拒绝使用")
        if secret_path.is_file():
            password = secret_path.read_text(encoding="utf-8").strip()
            if state.stdout.strip() != "running":
                docker("start", MINIO_NAME)
            wait_minio()
            return password
        docker("rm", "-f", MINIO_NAME)
    secret_path.write_text(password, encoding="utf-8")
    docker(
        "run", "-d", "--name", MINIO_NAME, "--label", "enterprise-agent.purpose=day109-integration",
        "-e", "MINIO_ROOT_USER=itminio",
        "-e", f"MINIO_ROOT_PASSWORD={password}",
        "--tmpfs", "/data:rw",
        "-p", f"127.0.0.1:{MINIO_PORT}:9000",
        "-p", "127.0.0.1:9101:9001",
        MINIO_IMAGE, "server", "/data", "--console-address", ":9001",
    )
    wait_minio()
    return password


def wait_minio() -> None:
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{MINIO_PORT}/minio/health/live", timeout=2) as response:
                if response.status == 200:
                    return
        except (urllib.error.URLError, TimeoutError, OSError, ConnectionError):
            time.sleep(1)
    raise SystemExit("隔离 MinIO 没有就绪")


def wait_http(url: str, predicate, timeout: float) -> dict:
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=3) as response:
                body = response.read().decode("utf-8", errors="replace")
                parsed = json.loads(body) if body.startswith("{") else {"raw": body[:200]}
                if predicate(response.status, parsed):
                    return parsed
                last = body[:200]
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            last = exc.__class__.__name__
        time.sleep(1)
    raise SystemExit(f"等待 {url} 超时: {last}")


def bcrypt_hash(password: str) -> str:
    jar_root = Path.home() / ".m2" / "repository" / "org" / "springframework" / "security" / "spring-security-crypto"
    jars = sorted(path for path in jar_root.glob("*/*.jar") if "sources" not in path.name and "javadoc" not in path.name)
    logging_jars = sorted(
        (Path.home() / ".m2" / "repository" / "commons-logging" / "commons-logging").glob("*/*.jar")
    )
    logging_jars = [path for path in logging_jars if "sources" not in path.name and "javadoc" not in path.name]
    if not jars or not logging_jars:
        raise SystemExit("本机 Maven 仓库没有 spring-security-crypto，无法生成登录口令散列")
    source = OUT / "HashPass.java"
    source.write_text(
        "import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;\n"
        "public class HashPass {\n"
        "  public static void main(String[] args) {\n"
        "    System.out.print(new BCryptPasswordEncoder().encode(args[0]));\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )
    classpath = os.pathsep.join([str(OUT), str(jars[-1]), str(logging_jars[-1])])
    subprocess.run(
        [str(JAVAC), "-cp", classpath, str(source)],
        cwd=OUT, check=True, capture_output=True, text=True,
    )
    result = subprocess.run(
        [str(JAVA), "-cp", classpath, "HashPass", password],
        cwd=OUT, check=True, capture_output=True, text=True,
    )
    hashed = result.stdout.strip()
    if not hashed.startswith("$2"):
        raise SystemExit("登录口令散列生成失败")
    return hashed


def connect(env: dict[str, str]):
    return psycopg.connect(
        host=env["POSTGRES_HOST"],
        port=int(env["POSTGRES_PORT"]),
        dbname=env["POSTGRES_DB"],
        user=env["POSTGRES_ADMIN_USER"],
        password=env["POSTGRES_ADMIN_PASSWORD"],
        connect_timeout=5,
    )


def insert_account(connection, code: str, password_hash: str) -> tuple[str, str]:
    tenant_id = str(uuid4())
    user_id = str(uuid4())
    with connection.cursor() as cursor:
        cursor.execute(
            "insert into business.tenant (id, code, name, status) values (%s, %s, %s, 'active')",
            (tenant_id, code, code),
        )
        cursor.execute(
            """
            insert into business.app_user
                (id, tenant_id, login_name, password_hash, display_name, status)
            values (%s, %s, 'owner', %s, 'owner', 'active')
            """,
            (user_id, tenant_id, password_hash),
        )
    connection.commit()
    return tenant_id, user_id


def login(client: httpx.Client, code: str, password: str) -> str:
    response = client.post(
        "/api/auth/login",
        json={"tenantCode": code, "username": "owner", "password": password},
    )
    response.raise_for_status()
    return response.json()["data"]["token"]


def upload(client: httpx.Client, token: str, name: str, content: bytes, media: str) -> dict:
    response = client.post(
        "/api/v1/files/upload",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": (name, content, media)},
    )
    if response.status_code != 200:
        raise SystemExit(f"上传失败 {response.status_code} {response.text[:240]}")
    return response.json()["data"]


def create_contract(client: httpx.Client, token: str) -> str:
    response = client.post(
        "/api/v1/contracts",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "contractNo": f"IT109-{uuid4().hex[:8]}",
            "title": "隔离验收合同",
            "contractType": "service",
            "counterpartyName": "隔离对手方",
            "amount": 1000,
            "currency": "CNY",
        },
    )
    if response.status_code != 200:
        raise SystemExit(f"创建合同失败 {response.status_code} {response.text[:240]}")
    return response.json()["data"]["id"]


def link_file(client: httpx.Client, token: str, contract_id: str, file_id: str) -> None:
    response = client.post(
        f"/api/v1/contracts/{contract_id}/files",
        headers={"Authorization": f"Bearer {token}"},
        json={"fileId": file_id, "fileRole": "original"},
    )
    if response.status_code != 200:
        raise SystemExit(f"关联文件失败 {response.status_code} {response.text[:240]}")


def trigger(client: httpx.Client, token: str, contract_id: str, file_id: str) -> dict:
    response = client.post(
        f"/api/v1/contracts/{contract_id}/files/{file_id}/knowledge",
        headers={"Authorization": f"Bearer {token}"},
    )
    return {"status": response.status_code, "body": response.json()}


def knowledge_status(client: httpx.Client, token: str, contract_id: str, file_id: str) -> dict:
    response = client.get(
        f"/api/v1/contracts/{contract_id}/files/{file_id}/knowledge",
        headers={"Authorization": f"Bearer {token}"},
    )
    return {"status": response.status_code, "body": response.json()}


def poll_knowledge(client: httpx.Client, token: str, contract_id: str, file_id: str) -> dict:
    deadline = time.monotonic() + 40
    last = {}
    while time.monotonic() < deadline:
        last = knowledge_status(client, token, contract_id, file_id)
        data = (last.get("body") or {}).get("data") or {}
        if data.get("knowledgeStatus") in {"ready", "failed"}:
            return last
        time.sleep(0.4)
    return last


def counts(connection, tenant_id: str, file_id: str) -> dict:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            select id::text
            from agent.knowledge_document
            where tenant_id = %s and file_id = %s
            """,
            (tenant_id, file_id),
        )
        documents = [row[0] for row in cursor.fetchall()]
        chunks = 0
        vectors = 0
        width = 0
        model = None
        if documents:
            cursor.execute(
                """
                select content, embedding::text, embedding_model
                from agent.knowledge_chunk
                where tenant_id = %s and document_id = %s
                order by chunk_index
                """,
                (tenant_id, documents[0]),
            )
            rows = cursor.fetchall()
            chunks = len(rows)
            for content, embedding, embedding_model in rows:
                del content
                if embedding:
                    vectors += 1
                    width = len([part for part in embedding.strip()[1:-1].split(",") if part.strip()])
                    model = embedding_model
        cursor.execute(
            """
            select status, stage, attempt, error_message, document_id::text
            from agent.knowledge_ingestion
            where tenant_id = %s and file_id = %s
            """,
            (tenant_id, file_id),
        )
        job = cursor.fetchone()
    return {
        "documents": len(documents),
        "documentId": documents[0] if documents else None,
        "chunks": chunks,
        "vectors": vectors,
        "vectorWidth": width,
        "embeddingModel": model,
        "jobStatus": None if job is None else job[0],
        "stage": None if job is None else job[1],
        "attempt": None if job is None else job[2],
        "error": None if job is None else job[3],
        "jobDocumentId": None if job is None else job[4],
    }


def business_rows(connection, file_id: str) -> dict:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            select status, extension, bucket_name, (object_key <> '') , checksum_sha256
            from business.stored_file
            where id = %s
            """,
            (file_id,),
        )
        stored = cursor.fetchone()
        cursor.execute(
            "select count(*) from business.contract_file where file_id = %s",
            (file_id,),
        )
        links = cursor.fetchone()[0]
    return {
        "storageStatus": None if stored is None else stored[0],
        "extension": None if stored is None else stored[1],
        "bucket": None if stored is None else stored[2],
        "objectKeyPresent": None if stored is None else bool(stored[3]),
        "checksum": None if stored is None else stored[4],
        "contractLinks": int(links),
    }


def minio_objects() -> list[str]:
    result = docker(
        "exec", MINIO_NAME, "sh", "-c",
        'mc alias set local http://127.0.0.1:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null && mc ls -r local/it-knowledge',
        check=False,
    )
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def ticket_key(ticket: str) -> str:
    return "knowledge-file-ticket:v1:" + hashlib.sha256(ticket.encode("utf-8")).hexdigest()


def redis_set(key: str, value: str) -> None:
    docker("exec", "enterprise-agent-it-redis", "redis-cli", "SET", key, value, "EX", "180")


def redis_exists(key: str) -> bool:
    result = docker("exec", "enterprise-agent-it-redis", "redis-cli", "EXISTS", key, check=False)
    return result.stdout.strip() == "1"


def content_status(token: str, ticket: str | None, file_id: str) -> int:
    headers = {}
    if token:
        headers["X-Agent-Token"] = token
    if ticket is not None:
        headers["X-Knowledge-File-Ticket"] = ticket
    response = httpx.get(
        f"http://127.0.0.1:{JAVA_PORT}/internal/v1/files/{file_id}/content",
        headers=headers,
        timeout=10,
    )
    return response.status_code


def python_status(token: str | None, body: dict) -> int:
    headers = {}
    if token:
        headers["X-Agent-Token"] = token
    response = httpx.post(
        f"http://127.0.0.1:{PYTHON_PORT}/internal/v1/knowledge/ingestions",
        headers=headers,
        json=body,
        timeout=10,
    )
    return response.status_code


def kill_tree(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    subprocess.run(
        ["taskkill", "/F", "/T", "/PID", str(process.pid)],
        capture_output=True, text=True,
    )


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    env = load_env_file(ENV_FILE)
    if env.get("POSTGRES_PORT") in FORBIDDEN_PORTS or env.get("REDIS_PORT") in FORBIDDEN_PORTS:
        raise SystemExit("隔离配置指向了禁止端口")
    if env.get("POSTGRES_DB") in {"enterprise", "postgres"}:
        raise SystemExit("隔离配置指向了禁止的数据库名")
    business_app = container_env(PG_NAME, "BUSINESS_APP_PASSWORD")
    business_migrator = container_env(PG_NAME, "BUSINESS_MIGRATOR_PASSWORD")
    identifier = docker(
        "exec", PG_NAME, "psql", "-U", env["POSTGRES_ADMIN_USER"], "-d", env["POSTGRES_DB"],
        "-Atc", "select system_identifier from pg_control_system()",
    ).stdout.strip()
    if identifier in KNOWN_IDENTIFIERS:
        raise SystemExit("system_identifier 与生产或 Shadow 相同，停止")
    minio_password = secrets.token_urlsafe(24)
    internal_token = secrets.token_urlsafe(24)
    jwt_secret = secrets.token_urlsafe(48)
    minio_password = ensure_minio(minio_password)
    password = "day109-isolation-pass"
    password_hash = bcrypt_hash(password)

    java_log = open(OUT / "java.log", "w", encoding="utf-8")
    python_log = open(OUT / "python.log", "w", encoding="utf-8")
    java = python = None
    evidence: dict = {
        "postgres": {
            "host": env["POSTGRES_HOST"],
            "port": int(env["POSTGRES_PORT"]),
            "database": env["POSTGRES_DB"],
            "systemIdentifier": identifier,
        },
        "redis": {"host": env["REDIS_HOST"], "port": int(env["REDIS_PORT"])},
        "minio": {"endpoint": f"http://127.0.0.1:{MINIO_PORT}", "bucket": "it-knowledge", "tmpfs": True},
        "java": {"port": JAVA_PORT},
        "python": {"port": PYTHON_PORT},
        "embeddingKeyConfigured": False,
    }
    try:
        java_env = os.environ.copy()
        java_env.update({
            "JAVA_HOME": str(JAVA.parent.parent),
            "SPRING_PROFILES_ACTIVE": "dev",
            "SERVER_PORT": str(JAVA_PORT),
            "JWT_SECRET": jwt_secret,
            "POSTGRES_HOST": env["POSTGRES_HOST"],
            "POSTGRES_PORT": env["POSTGRES_PORT"],
            "POSTGRES_DB": env["POSTGRES_DB"],
            "BUSINESS_APP_PASSWORD": business_app,
            "BUSINESS_MIGRATOR_PASSWORD": business_migrator,
            "REDIS_HOST": env["REDIS_HOST"],
            "REDIS_PORT": env["REDIS_PORT"],
            "REDIS_PASSWORD": env["REDIS_PASSWORD"],
            "MINIO_ENDPOINT": f"http://127.0.0.1:{MINIO_PORT}",
            "MINIO_ROOT_USER": "itminio",
            "MINIO_ROOT_PASSWORD": minio_password,
            "MINIO_BUCKET": "it-knowledge",
            "AGENT_INTERNAL_TOKEN": internal_token,
            "AGENT_SERVICE_BASE_URL": f"http://127.0.0.1:{PYTHON_PORT}",
            "ENTERPRISE_MEMORY_AUTHORIZATION_MODE": "legacy",
            "SERVER_TOMCAT_ACCESSLOG_ENABLED": "true",
            "SERVER_TOMCAT_ACCESSLOG_DIRECTORY": str(OUT / "java-access"),
            "SERVER_TOMCAT_ACCESSLOG_PREFIX": "access",
            "SERVER_TOMCAT_ACCESSLOG_SUFFIX": ".log",
            "SERVER_TOMCAT_ACCESSLOG_PATTERN": "%m %U %s",
        })
        java_env["PATH"] = str(JAVA.parent) + os.pathsep + java_env.get("PATH", "")
        java = subprocess.Popen(
            [str(MVN), "-q", "spring-boot:run", "-Dspring-boot.run.profiles=dev"],
            cwd=JAVA_DIR, env=java_env, stdout=java_log, stderr=subprocess.STDOUT,
        )
        python_env = os.environ.copy()
        python_env["PATH"] = str(PY_DIR / ".venv" / "Scripts") + os.pathsep + python_env.get("PATH", "")
        python_env.update({
            "AGENT_DISABLE_DOTENV": "1",
            "APP_ENV": "dev",
            "ENTERPRISE_INFRA_ENABLED": "true",
            "MEMORY_AUTHORIZATION_MODE": "legacy",
            "POSTGRES_HOST": env["POSTGRES_HOST"],
            "POSTGRES_PORT": env["POSTGRES_PORT"],
            "POSTGRES_DB": env["POSTGRES_DB"],
            "AGENT_APP_PASSWORD": env["AGENT_APP_PASSWORD"],
            "AGENT_MIGRATOR_PASSWORD": env["AGENT_MIGRATOR_PASSWORD"],
            "REDIS_HOST": env["REDIS_HOST"],
            "REDIS_PORT": env["REDIS_PORT"],
            "REDIS_PASSWORD": env["REDIS_PASSWORD"],
            "AGENT_INTERNAL_TOKEN": internal_token,
            "JAVA_BASE_URL": f"http://127.0.0.1:{JAVA_PORT}",
            "PYTHONUNBUFFERED": "1",
        })
        for name in list(python_env):
            if name.startswith("MINIO"):
                python_env.pop(name, None)
        evidence["pythonEnvHasMinio"] = any(name.startswith("MINIO") for name in python_env)
        python = subprocess.Popen(
            [str(PY_DIR / ".venv" / "Scripts" / "python.exe"), "-m", "uvicorn",
             "app.main:app", "--host", "127.0.0.1", "--port", str(PYTHON_PORT)],
            cwd=PY_DIR, env=python_env, stdout=python_log, stderr=subprocess.STDOUT,
        )
        java_health = wait_http(
            f"http://127.0.0.1:{JAVA_PORT}/actuator/health",
            lambda status, body: status == 200 and body.get("status") == "UP",
            150,
        )
        python_health = wait_http(
            f"http://127.0.0.1:{PYTHON_PORT}/api/v1/ready",
            lambda status, body: body.get("status") == "ready",
            90,
        )
        evidence["javaHealth"] = java_health.get("status")
        evidence["pythonReadiness"] = {
            "status": python_health.get("status"),
            "postgres": python_health.get("postgres"),
            "redis": python_health.get("redis"),
            "models": python_health.get("models"),
        }
        evidence["embeddingKeyConfigured"] = (
            (python_health.get("models") or {}).get("status") == "configured"
        )
        with connect(env) as connection:
            password_hash_ready = password_hash
            owner_code = "it109-" + uuid4().hex[:8]
            other_code = "it109b-" + uuid4().hex[:8]
            tenant_id, user_id = insert_account(connection, owner_code, password_hash_ready)
            other_tenant, _other_user = insert_account(connection, other_code, password_hash_ready)
            evidence["tenantId"] = tenant_id
            evidence["otherTenantId"] = other_tenant
            from test_extract import _docx, _pdf_pages

            pdf = _pdf_pages(["Payment term is clause three."])
            docx = _docx(paragraphs=["Confidentiality lasts two years."])
            with httpx.Client(base_url=f"http://127.0.0.1:{JAVA_PORT}", timeout=30) as client:
                token = login(client, owner_code, password)
                other_token = login(client, other_code, password)
                pdf_file = upload(client, token, "contract.pdf", pdf, "application/pdf")
                docx_file = upload(client, token, "contract.docx", docx, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
                contract_id = create_contract(client, token)
                link_file(client, token, contract_id, pdf_file["id"])
                link_file(client, token, contract_id, docx_file["id"])
                evidence["upload"] = {
                    "contractId": contract_id,
                    "pdf": {"fileId": pdf_file["id"], "status": pdf_file["status"], "checksum": pdf_file["checksumSha256"]},
                    "docx": {"fileId": docx_file["id"], "status": docx_file["status"], "checksum": docx_file["checksumSha256"]},
                }
                evidence["businessPdf"] = business_rows(connection, pdf_file["id"])
                evidence["businessDocx"] = business_rows(connection, docx_file["id"])
                evidence["minioObjects"] = len(minio_objects())
                evidence["ticketChecks"] = ticket_checks(
                    internal_token, tenant_id, user_id, contract_id, pdf_file, docx_file["id"]
                )
                denied = knowledge_status(client, other_token, contract_id, pdf_file["id"])
                evidence["crossTenantStatus"] = denied["status"]
                evidence["crossTenantMessage"] = (denied.get("body") or {}).get("message")
                pdf_trigger = trigger(client, token, contract_id, pdf_file["id"])
                evidence["pdfTriggerHttp"] = pdf_trigger["status"]
                evidence["pdfTriggerBody"] = (pdf_trigger.get("body") or {}).get("data")
                evidence["pdfFinal"] = (poll_knowledge(client, token, contract_id, pdf_file["id"]).get("body") or {}).get("data")
                evidence["pdfRowsBeforeRepeat"] = counts(connection, tenant_id, pdf_file["id"])
                repeat = trigger(client, token, contract_id, pdf_file["id"])
                evidence["pdfRepeatHttp"] = repeat["status"]
                evidence["pdfFinalAfterRepeat"] = (poll_knowledge(client, token, contract_id, pdf_file["id"]).get("body") or {}).get("data")
                evidence["pdfRowsAfterRepeat"] = counts(connection, tenant_id, pdf_file["id"])
                docx_trigger = trigger(client, token, contract_id, docx_file["id"])
                evidence["docxTriggerHttp"] = docx_trigger["status"]
                evidence["docxFinal"] = (poll_knowledge(client, token, contract_id, docx_file["id"]).get("body") or {}).get("data")
                evidence["docxRows"] = counts(connection, tenant_id, docx_file["id"])
                evidence["lease"] = lease_check(connection, client, token, contract_id, tenant_id, pdf_file["id"])
        evidence["javaAccess"] = read_access()
        evidence["pythonLogHas202"] = " 202" in (OUT / "python.log").read_text(encoding="utf-8", errors="replace")
    finally:
        (OUT / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        kill_tree(java)
        kill_tree(python)
        java_log.close()
        python_log.close()
    print(json.dumps({key: evidence[key] for key in evidence if "password" not in key.lower()}, ensure_ascii=False, indent=2))


def ticket_checks(token: str, tenant_id: str, user_id: str, contract_id: str, pdf_file: dict, other_file_id: str) -> dict:
    file_id = pdf_file["id"]
    checksum = pdf_file["checksumSha256"]
    missing_token = content_status("", "ticket-value-0123456789", file_id)
    missing_ticket = content_status(token, None, file_id)
    bad_ticket = content_status(token, "ticket-value-0123456789", file_id)
    expired = "expired-ticket-value-01"
    future = "future-ticket-value-001"
    now_ms = int(time.time() * 1000)
    redis_set(
        ticket_key(expired),
        f"v1|{tenant_id}|{user_id}|{file_id}|{contract_id}|{checksum}|{now_ms - 1000}",
    )
    redis_set(
        ticket_key(future),
        f"v1|{tenant_id}|{user_id}|{file_id}|{contract_id}|{checksum}|{now_ms + 120000}",
    )
    first = content_status(token, future, file_id)
    second = content_status(token, future, file_id)
    wrong_file_ticket = "wrong-file-ticket-00001"
    redis_set(
        ticket_key(wrong_file_ticket),
        f"v1|{tenant_id}|{user_id}|{file_id}|{contract_id}|{checksum}|{now_ms + 120000}",
    )
    wrong_file = content_status(token, wrong_file_ticket, other_file_id)
    expired_status = content_status(token, expired, file_id)
    body_tenant = python_status(token, {
        "ticket": "ticket-value-0123456789",
        "fileId": file_id,
        "contractId": contract_id,
        "tenantId": tenant_id,
    })
    no_python_token = python_status(None, {
        "ticket": "ticket-value-0123456789",
        "fileId": file_id,
        "contractId": contract_id,
    })
    return {
        "missingToken": missing_token,
        "missingTicket": missing_ticket,
        "badTicket": bad_ticket,
        "expiredTicket": expired_status,
        "validOnce": first,
        "replay": second,
        "otherFile": wrong_file,
        "bodyTenantRejected": body_tenant,
        "pythonMissingToken": no_python_token,
    }


def lease_check(connection, client, token, contract_id, tenant_id, file_id) -> dict:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            update agent.knowledge_ingestion
            set status = 'processing', stage = 'parse', error_message = null,
                lease_until = now() + interval '120 seconds'
            where tenant_id = %s and file_id = %s
            returning attempt
            """,
            (tenant_id, file_id),
        )
        row = cursor.fetchone()
    connection.commit()
    if row is None:
        return {"updated": False}
    attempt = row[0]
    trigger(client, token, contract_id, file_id)
    time.sleep(1.5)
    busy = counts(connection, tenant_id, file_id)
    with connection.cursor() as cursor:
        cursor.execute(
            """
            update agent.knowledge_ingestion
            set lease_until = now() - interval '1 second', status = 'processing',
                stage = 'parse', error_message = null
            where tenant_id = %s and file_id = %s
            """,
            (tenant_id, file_id),
        )
    connection.commit()
    trigger(client, token, contract_id, file_id)
    final = poll_knowledge(client, token, contract_id, file_id)
    return {
        "updated": True,
        "attemptWhileBusy": attempt,
        "rowsWhileBusy": busy,
        "afterExpiredLease": (final.get("body") or {}).get("data"),
        "rowsAfterExpiredLease": counts(connection, tenant_id, file_id),
        "automaticScanner": False,
    }


def read_access() -> list[str]:
    directory = OUT / "java-access"
    if not directory.exists():
        return []
    lines: list[str] = []
    for path in directory.glob("access*.log"):
        lines.extend(path.read_text(encoding="utf-8", errors="replace").splitlines())
    return [line.strip() for line in lines if "/internal/v1/files/" in line or "/api/v1/" in line][:40]


if __name__ == "__main__":
    main()
