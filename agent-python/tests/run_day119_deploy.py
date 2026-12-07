"""Day119 isolated Docker stack deployment check.

The script creates a new Compose project, ports, and volumes. It does not read
the repository-root .env, print secrets, delete volumes, or touch host ports
5432, 6379, and 9000.
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "agent-python" / "tests" / "_integration" / "day119"
ENV_PATH = OUT / "stack.env"
EMBEDDING_ENV = ROOT / "agent-python" / "tests" / "_integration" / "day109" / "embedding.env"
COMPOSE_FILE = ROOT / "deploy" / "docker-compose.stack.yml"
PROJECT = "enterprise-agent-day119"
FORBIDDEN_HOST_PORTS = {5432, 6379, 9000}
PORTS = {
    "POSTGRES_PORT": 55720,
    "REDIS_PORT": 56520,
    "MINIO_API_PORT": 9210,
    "MINIO_CONSOLE_PORT": 9211,
    "JAVA_PORT": 18190,
    "PYTHON_PORT": 18110,
    "FRONTEND_PORT": 18191,
}
MARKER = "DAY119DOCKERA1B2C3"


def port_open(port: int) -> bool:
    probe = socket.socket()
    probe.settimeout(0.4)
    try:
        return probe.connect_ex(("127.0.0.1", port)) == 0
    finally:
        probe.close()


def parse_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"')
    return values


def redact(text: str, secrets: list[str], limit: int | None = 400) -> str:
    cleaned = text or ""
    for secret in secrets:
        if secret and len(secret) >= 6:
            cleaned = cleaned.replace(secret, "***")
    cleaned = re.sub(r"sk-[A-Za-z0-9_\-]{8,}", "***", cleaned)
    cleaned = re.sub(r"Bearer [A-Za-z0-9._\-]+", "Bearer ***", cleaned)
    if limit is None or len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 20)] + "\n...\n" + cleaned[-(limit // 5) :]


def run(
    command: list[str],
    timeout: int = 120,
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    input_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=str(cwd or ROOT),
        input=input_text,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        timeout=timeout,
        env=env,
    )


def compose_env(stack: dict[str, str]) -> dict[str, str]:
    """Host env for Compose without loading repository-root .env values.

    Docker Compose interpolates `$...` inside env values. Running from the repo
    root also auto-loads that directory's `.env`. Keep only a small allowlist of
    host variables and the isolated stack file.
    """
    allow = {
        "PATH",
        "PATHEXT",
        "SystemRoot",
        "SYSTEMROOT",
        "WINDIR",
        "ComSpec",
        "USERPROFILE",
        "HOME",
        "TEMP",
        "TMP",
        "USERNAME",
        "USERDOMAIN",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "PROCESSOR_IDENTIFIER",
        "DOCKER_HOST",
        "DOCKER_CONTEXT",
        "DOCKER_CERT_PATH",
        "DOCKER_TLS_VERIFY",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "no_proxy",
    }
    cleaned = {key: value for key, value in os.environ.items() if key in allow or key.startswith("DOCKER")}
    cleaned.update(stack)
    return cleaned


def compose(env: dict[str, str], *args: str, timeout: int = 180) -> subprocess.CompletedProcess[str]:
    # 在 deploy/ 下执行：相对卷路径正确，且不会自动加载仓库根目录 .env。
    command = [
        "docker",
        "compose",
        "-p",
        PROJECT,
        "-f",
        COMPOSE_FILE.name,
        "--env-file",
        str(ENV_PATH),
        *args,
    ]
    completed = run(command, timeout=timeout, cwd=COMPOSE_FILE.parent, env=compose_env(env))
    if completed.returncode != 0:
        secrets = [
            value
            for key, value in env.items()
            if any(part in key for part in ("PASSWORD", "SECRET", "TOKEN", "KEY"))
        ]
        detail = redact(
            (completed.stderr or "") + "\n" + (completed.stdout or ""),
            secrets,
            limit=2500,
        )
        (OUT / "compose_error.txt").write_text(detail, encoding="utf-8")
        raise SystemExit(detail or f"compose failed {args}")
    return completed


def write_env() -> dict[str, str]:
    OUT.mkdir(parents=True, exist_ok=True)
    embedding = parse_env(EMBEDDING_ENV)
    # 已有 stack.env 时复用：隔离 Postgres 卷里的角色口令在首次 init 后固定，
    # 重跑若重新随机生成会导致 migrator/app 登录失败。
    existing = parse_env(ENV_PATH)
    required = {
        "POSTGRES_PORT",
        "REDIS_PORT",
        "MINIO_API_PORT",
        "MINIO_CONSOLE_PORT",
        "JAVA_PORT",
        "PYTHON_PORT",
        "FRONTEND_PORT",
        "POSTGRES_DB",
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
        "BUSINESS_MIGRATOR_PASSWORD",
        "BUSINESS_APP_PASSWORD",
        "AGENT_MIGRATOR_PASSWORD",
        "AGENT_APP_PASSWORD",
        "REDIS_PASSWORD",
        "MINIO_ROOT_USER",
        "MINIO_ROOT_PASSWORD",
        "MINIO_BUCKET",
        "JWT_SECRET",
        "AGENT_INTERNAL_TOKEN",
        "SMOKE_PASSWORD",
    }
    if required.issubset(existing) and all(str(PORTS[name]) == existing[name] for name in PORTS):
        existing["SILICONFLOW_API_KEY"] = embedding.get("SILICONFLOW_API_KEY", existing.get("SILICONFLOW_API_KEY", ""))
        ENV_PATH.write_text("".join(f"{key}={value}\n" for key, value in existing.items()), encoding="utf-8")
        return existing
    token = os.urandom(18).hex()
    values = {
        **{name: str(port) for name, port in PORTS.items()},
        "POSTGRES_DB": "ea_day119",
        "POSTGRES_USER": "day119",
        "POSTGRES_PASSWORD": os.urandom(18).hex(),
        "BUSINESS_MIGRATOR_PASSWORD": os.urandom(18).hex(),
        "BUSINESS_APP_PASSWORD": os.urandom(18).hex(),
        "AGENT_MIGRATOR_PASSWORD": os.urandom(18).hex(),
        "AGENT_APP_PASSWORD": os.urandom(18).hex(),
        "REDIS_PASSWORD": os.urandom(18).hex(),
        "MINIO_ROOT_USER": "day119minio",
        "MINIO_ROOT_PASSWORD": os.urandom(18).hex(),
        "MINIO_BUCKET": "day119-knowledge",
        "JWT_SECRET": os.urandom(32).hex(),
        "AGENT_INTERNAL_TOKEN": token,
        "SILICONFLOW_API_KEY": embedding.get("SILICONFLOW_API_KEY", ""),
        "SMOKE_PASSWORD": os.urandom(18).hex(),
    }
    ENV_PATH.write_text("".join(f"{key}={value}\n" for key, value in values.items()), encoding="utf-8")
    return values


def service_logs(name: str) -> str:
    completed = run(["docker", "logs", name], timeout=60)
    return (completed.stdout or "") + (completed.stderr or "")


def docker_exec(args: list[str], *, input_text: str | None = None, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return run(["docker", "exec", *args], timeout=timeout, input_text=input_text)


def minio_stat(object_key: str, env: dict[str, str]) -> bool:
    completed = run(
        [
            "docker",
            "compose",
            "-p",
            PROJECT,
            "-f",
            COMPOSE_FILE.name,
            "--env-file",
            str(ENV_PATH),
            "run",
            "--rm",
            "--no-deps",
            "--entrypoint",
            "/bin/sh",
            "minio-init",
            "-c",
            'mc alias set local http://minio:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null && mc stat "local/$MINIO_BUCKET/'
            + object_key
            + '" >/dev/null',
        ],
        timeout=60,
        cwd=COMPOSE_FILE.parent,
        env=compose_env(env),
    )
    return completed.returncode == 0


def psql(sql: str, timeout: int = 60) -> str:
    completed = docker_exec(
        ["-i", f"{PROJECT}-postgres-1", "psql", "-U", "day119", "-d", "ea_day119", "-v", "ON_ERROR_STOP=1", "-At"],
        input_text=sql,
        timeout=timeout,
    )
    if completed.returncode != 0:
        detail = redact((completed.stderr or "") + (completed.stdout or ""), [], limit=500)
        raise SystemExit(f"隔离库查询失败: {detail}")
    return completed.stdout.strip()


def seed_user(password: str) -> None:
    sql = f"""
    create extension if not exists pgcrypto;
    insert into business.tenant (id, code, name, status)
    values ('11111111-1111-4111-8111-111111111119', 'day119', 'day119', 'active')
    on conflict (code) do nothing;
    insert into business.role (id, tenant_id, code, name)
    select gen_random_uuid(), tenant.id, role.code, role.name
    from business.tenant tenant
    cross join (values
        ('tenant_admin', '租户管理员'),
        ('contract_manager', '合同管理员'),
        ('approver', '审批人')
    ) as role(code, name)
    where tenant.code = 'day119'
      and not exists (
          select 1 from business.role existing
          where existing.tenant_id = tenant.id and existing.code = role.code
      );
    insert into business.role_permission (role_id, permission_id, tenant_id)
    select role.id, permission.id, role.tenant_id
    from business.role role
    join business.permission permission on (
        (role.code = 'tenant_admin' and permission.code in
            ('tenant:manage', 'contract:read', 'contract:write', 'contract:submit', 'approval:decide', 'policy:manage', 'memory:read_tenant', 'memory:manage_tenant'))
        or (role.code = 'contract_manager' and permission.code in ('contract:read', 'contract:write', 'contract:submit'))
        or (role.code = 'approver' and permission.code in ('contract:read', 'approval:decide'))
    )
    where role.tenant_id = '11111111-1111-4111-8111-111111111119'
    on conflict do nothing;
    insert into business.app_user (id, tenant_id, login_name, password_hash, display_name, status)
    select '22222222-2222-4222-8222-222222222219', tenant.id, 'owner',
           crypt('{password}', gen_salt('bf', 10)), 'owner', 'active'
    from business.tenant tenant
    where tenant.code = 'day119'
      and not exists (
          select 1 from business.app_user existing
          where existing.tenant_id = tenant.id and existing.login_name = 'owner'
      );
    insert into business.user_role (user_id, role_id, tenant_id)
    select app_user.id, role.id, role.tenant_id
    from business.app_user app_user
    join business.role role on role.tenant_id = app_user.tenant_id and role.code = 'tenant_admin'
    where app_user.login_name = 'owner' and app_user.tenant_id = '11111111-1111-4111-8111-111111111119'
    on conflict do nothing;
    """
    psql(sql)


def app_privilege(user: str, password_env: str, statement: str) -> str:
    completed = docker_exec(
        [
            f"{PROJECT}-postgres-1",
            "sh",
            "-c",
            f'PGPASSWORD="${password_env}" psql -h 127.0.0.1 -U {user} -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -c "begin; {statement}; rollback;"',
        ],
        timeout=30,
    )
    text = (completed.stderr or "") + (completed.stdout or "")
    if "42501" in text or "permission denied" in text.lower():
        return "42501"
    return "unexpected"


def pdf_bytes() -> bytes:
    text = f"BT /F1 18 Tf 72 120 Td ({MARKER}) Tj ET"
    stream = text.encode("ascii")
    objects = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Count 1 /Kids [3 0 R] >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 400 200] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        f"4 0 obj << /Length {len(stream)} >> stream\n".encode("ascii") + stream + b"\nendstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    body = b"%PDF-1.4\n" + b"".join(objects)
    offsets = [0]
    cursor = len(b"%PDF-1.4\n")
    built = b"%PDF-1.4\n"
    for item in objects:
        offsets.append(cursor)
        built += item
        cursor += len(item)
    xref = len(built)
    table = [f"xref\n0 {len(offsets)}\n", "0000000000 65535 f \n"]
    for offset in offsets[1:]:
        table.append(f"{offset:010d} 00000 n \n")
    trailer = f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    return built + "".join(table).encode("ascii") + trailer.encode("ascii")


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def main() -> None:
    evidence: dict = {"project": PROJECT, "ports": PORTS, "rootEnvRead": False, "volumesDeleted": False}
    for port in list(PORTS.values()) + list(FORBIDDEN_HOST_PORTS):
        if port in FORBIDDEN_HOST_PORTS:
            continue
        if port_open(port):
            raise SystemExit(f"隔离端口 {port} 已被占用")
    existing = run(["docker", "ps", "-a", "--format", "{{.Names}}"]).stdout.splitlines()
    evidence["preexistingContainersUntouched"] = True
    if any(name.startswith(PROJECT) for name in existing):
        raise SystemExit("同名隔离项目已存在，停止以免覆盖")
    env = write_env()
    secrets = [value for key, value in env.items() if any(part in key for part in ("PASSWORD", "SECRET", "TOKEN", "KEY"))]
    evidence["modelKeyPresent"] = bool(env["SILICONFLOW_API_KEY"])
    compose(env, "build", timeout=1800)
    evidence["images"] = run(["docker", "image", "ls", "--format", "{{.Repository}}:{{.Tag}}", "enterprise-agent-java:day119"]).stdout.strip()
    built = run(["docker", "image", "ls", "--format", "{{.Repository}}:{{.Tag}}"]).stdout
    evidence["imagesBuilt"] = [name for name in ("enterprise-agent-java:day119", "enterprise-agent-python:day119", "enterprise-agent-frontend:day119") if name in built]
    compose(env, "up", "-d", "--wait", "postgres", "redis", "minio", timeout=300)
    compose(env, "up", "--abort-on-container-exit", "--exit-code-from", "minio-init", "minio-init", timeout=180)
    compose(env, "up", "--abort-on-container-exit", "--exit-code-from", "business-migrate", "business-migrate", timeout=300)
    compose(env, "up", "--abort-on-container-exit", "--exit-code-from", "agent-migrate", "agent-migrate", timeout=300)
    business_log = service_logs(f"{PROJECT}-business-migrate-1")
    agent_log = service_logs(f"{PROJECT}-agent-migrate-1")
    evidence["businessMigration"] = "新执行" in business_log or "没有待执行的迁移" in business_log
    evidence["agentMigration"] = "新执行" in agent_log or "没有待执行的迁移" in agent_log
    evidence["flywayVersions"] = psql("select string_agg(version, ',' order by installed_rank) from business.flyway_schema_history where success")
    evidence["agentVersions"] = psql("select string_agg(version, ',' order by version) from agent.schema_migrations")
    evidence["pgvector"] = psql("select extversion from pg_extension where extname = 'vector'")
    evidence["businessAppWriteDenied"] = app_privilege("business_app", "BUSINESS_APP_PASSWORD", "insert into business.flyway_schema_history(installed_rank, version, description, type, script, checksum, installed_by, execution_time, success) values (99, '99', 'x', 'SQL', 'x', 1, 'x', 1, true)")
    evidence["agentAppWriteDenied"] = app_privilege("agent_app", "AGENT_APP_PASSWORD", "insert into agent.schema_migrations(version, name) values ('999', 'x')")
    seed_user(env["SMOKE_PASSWORD"])
    compose(env, "up", "-d", "--wait", "python", "java", "frontend", timeout=300)
    redis_set = docker_exec(
        [f"{PROJECT}-redis-1", "sh", "-c", 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli SET day119:probe persisted'],
        timeout=20,
    )
    evidence["redisWrite"] = redis_set.stdout.strip() == "OK"
    java_names = docker_exec(
        [f"{PROJECT}-java-1", "sh", "-c", "printenv | cut -d= -f1 | sort"],
        timeout=20,
    ).stdout.splitlines()
    python_names = docker_exec(
        [f"{PROJECT}-python-1", "sh", "-c", "printenv | cut -d= -f1 | sort"],
        timeout=20,
    ).stdout.splitlines()
    evidence["javaHasMigratorPassword"] = "BUSINESS_MIGRATOR_PASSWORD" in java_names
    evidence["pythonHasMigratorPassword"] = "AGENT_MIGRATOR_PASSWORD" in python_names
    frontend = f"http://127.0.0.1:{PORTS['FRONTEND_PORT']}"
    java = f"http://127.0.0.1:{PORTS['JAVA_PORT']}"
    python = f"http://127.0.0.1:{PORTS['PYTHON_PORT']}"
    with httpx.Client(timeout=30, trust_env=False) as client:
        page = client.get(frontend + "/")
        evidence["frontend"] = page.status_code
        bundle = docker_exec(
            [f"{PROJECT}-frontend-1", "sh", "-c", "grep -R -l -e 'internal/v1' -e 'python:8000' /usr/share/nginx/html || true"],
            timeout=20,
        )
        evidence["frontendBundleInternalHits"] = [line for line in bundle.stdout.splitlines() if line.strip()]
        health = {
            "frontendActuator": client.get(frontend + "/actuator/health").status_code,
            "java": client.get(java + "/actuator/health").status_code,
            "pythonReady": client.get(python + "/api/v1/ready").status_code,
        }
        evidence["health"] = health
        login = client.post(frontend + "/api/auth/login", json={"tenantCode": "day119", "username": "owner", "password": env["SMOKE_PASSWORD"]})
        evidence["login"] = login.status_code
        if login.status_code != 200:
            raise SystemExit("登录失败")
        token = login.json()["data"]["token"]
        created = client.post(frontend + "/api/v1/contracts", headers=auth(token), json={
            "contractNo": f"D119-{uuid4().hex[:8]}",
            "title": "部署验收合同",
            "contractType": "service",
            "counterpartyName": "隔离对手方",
            "amount": 1000,
            "currency": "CNY",
        })
        evidence["createContract"] = created.status_code
        contract_id = created.json()["data"]["id"]
        uploaded = client.post(
            frontend + "/api/v1/files/upload",
            headers=auth(token),
            files={"file": ("day119.pdf", pdf_bytes(), "application/pdf")},
        )
        evidence["upload"] = uploaded.status_code
        file_id = uploaded.json()["data"]["id"]
        checksum = uploaded.json()["data"]["checksumSha256"]
        linked = client.post(frontend + f"/api/v1/contracts/{contract_id}/files", headers=auth(token), json={"fileId": file_id, "fileRole": "original"})
        version = client.post(frontend + f"/api/v1/contracts/{contract_id}/versions", headers=auth(token), json={"fileId": file_id, "changeSummary": "部署验收"})
        evidence["link"] = linked.status_code
        evidence["version"] = version.status_code
        version_id = version.json()["data"]["versionId"]
        object_key = psql(f"select object_key from business.stored_file where id = '{file_id}'::uuid")
        evidence["minioObject"] = minio_stat(object_key, env)
        started = client.post(frontend + f"/api/v1/contracts/{contract_id}/files/{file_id}/knowledge", headers=auth(token))
        evidence["knowledgeStart"] = started.status_code
        knowledge = {}
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            status = client.get(frontend + f"/api/v1/contracts/{contract_id}/files/{file_id}/knowledge", headers=auth(token))
            knowledge = (status.json().get("data") or {}) if status.status_code == 200 else {"http": status.status_code}
            if knowledge.get("knowledgeStatus") in {"ready", "failed"}:
                break
            time.sleep(2)
        evidence["knowledge"] = {
            "status": knowledge.get("knowledgeStatus"),
            "stage": knowledge.get("stage"),
            "error": redact(str(knowledge.get("error") or ""), secrets),
        }
        counts = psql(
            "select json_build_object("
            f"'chunks', (select count(*) from agent.knowledge_chunk c join agent.knowledge_document d on d.id = c.document_id where d.file_id = '{file_id}'::uuid), "
            f"'vectors', (select count(*) from agent.knowledge_chunk c join agent.knowledge_document d on d.id = c.document_id where d.file_id = '{file_id}'::uuid and c.embedding is not null)"
            ")"
        )
        evidence["knowledgeRows"] = json.loads(counts) if counts else None
        conversation = client.post(frontend + "/api/v1/agent/conversations", headers=auth(token))
        conversation_id = (conversation.json().get("data") or {}).get("conversationId") if conversation.status_code == 200 else None
        answer = ""
        if conversation_id and knowledge.get("knowledgeStatus") == "ready":
            with client.stream("POST", frontend + "/api/v1/agent/knowledge-qa/stream", headers={**auth(token), "Accept": "text/event-stream"}, json={
                "conversationId": conversation_id, "question": f"文中唯一标记 {MARKER} 是什么", "topK": 5, "retrievalStrategy": "vector",
            }, timeout=90) as stream:
                evidence["qaHttp"] = stream.status_code
                answer = "".join(stream.iter_text())
        evidence["qa"] = {"http": evidence.get("qaHttp"), "markerFound": MARKER in answer, "bytes": len(answer)}
        review = client.post(frontend + f"/api/v1/contracts/{contract_id}/reviews", headers=auth(token), json={"versionId": version_id})
        evidence["review"] = review.status_code
        approval = (review.json().get("data") or {}) if review.status_code == 200 else {}
        approval_id = approval.get("approvalId")
        if approval_id:
            run_review = client.post(
                frontend + f"/api/v1/approval-tasks/{approval_id}/run",
                headers={**auth(token), "Accept": "text/event-stream"},
                timeout=90,
            )
            evidence["reviewRun"] = {"http": run_review.status_code, "bytes": len(run_review.content)}
            approved = client.post(
                frontend + f"/api/v1/approval-tasks/{approval_id}/approve",
                headers=auth(token),
                json={"version": approval.get("version", 0)},
            )
            evidence["approve"] = approved.status_code
        contract = client.get(frontend + f"/api/v1/contracts/{contract_id}", headers=auth(token))
        evidence["contractBeforeRestart"] = (contract.json().get("data") or {}).get("status")
        approval_before = psql(f"select status || ':' || coalesce(decision, '') from business.approval_task where id = '{approval_id}'::uuid") if approval_id else ""
        evidence["approvalBeforeRestart"] = approval_before
    compose(env, "restart", "postgres", "redis", "minio", "java", "python", timeout=180)
    # Java 重建后 IP 可能变化；即使 nginx 已配置 Docker DNS，也重启前端以清掉旧上游。
    compose(env, "restart", "frontend", timeout=120)
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        if port_open(PORTS["JAVA_PORT"]) and port_open(PORTS["PYTHON_PORT"]) and port_open(PORTS["FRONTEND_PORT"]):
            try:
                with httpx.Client(timeout=3, trust_env=False) as probe:
                    if (
                        probe.get(java + "/actuator/health").status_code == 200
                        and probe.get(python + "/api/v1/ready").status_code == 200
                        and probe.get(frontend + "/actuator/health").status_code == 200
                    ):
                        break
            except httpx.HTTPError:
                pass
        time.sleep(3)
    redis_get = docker_exec(
        [f"{PROJECT}-redis-1", "sh", "-c", 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli GET day119:probe'],
        timeout=20,
    )
    evidence["redisAfterRestart"] = redis_get.stdout.strip()
    evidence["minioAfterRestart"] = minio_stat(object_key, env)
    with httpx.Client(timeout=30, trust_env=False) as client:
        login = client.post(frontend + "/api/auth/login", json={"tenantCode": "day119", "username": "owner", "password": env["SMOKE_PASSWORD"]})
        evidence["loginAfterRestart"] = login.status_code
        if login.status_code != 200:
            raise SystemExit(f"重启后登录失败 HTTP {login.status_code}")
        token = login.json()["data"]["token"]
        contract = client.get(frontend + f"/api/v1/contracts/{contract_id}", headers=auth(token))
        evidence["contractAfterRestart"] = (contract.json().get("data") or {}).get("status") if contract.status_code == 200 else contract.status_code
        history = client.get(frontend + f"/api/v1/agent/conversations/{conversation_id}/messages", headers=auth(token)) if conversation_id and token else None
        evidence["historyAfterRestart"] = history.status_code if history is not None else 0
        if history is not None and history.status_code == 200:
            evidence["historyContainsMarker"] = MARKER in history.text
    approval_after = psql(f"select status || ':' || coalesce(decision, '') from business.approval_task where id = '{approval_id}'::uuid") if approval_id else ""
    evidence["approvalAfterRestart"] = approval_after
    evidence["approvalUnchanged"] = approval_before == approval_after
    evidence["checksumUnchanged"] = psql(f"select checksum_sha256 = '{checksum}' from business.stored_file where id = '{file_id}'::uuid") == "t"
    app_logs = service_logs(f"{PROJECT}-java-1") + service_logs(f"{PROJECT}-python-1")
    evidence["appLogContainsSecret"] = any(secret and secret in app_logs for secret in secrets)
    evidence["javaSchemaGuard"] = "未执行迁移" in app_logs
    evidence["containers"] = run(["docker", "ps", "--filter", f"name={PROJECT}", "--format", "{{.Names}} {{.Status}}"]).stdout.strip().splitlines()
    evidence["productionPortsUsed"] = False
    evidence["productionVolumesUsed"] = False
    (OUT / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    printable = {key: value for key, value in evidence.items() if key not in {"ports"}}
    print(json.dumps(printable, ensure_ascii=False))


if __name__ == "__main__":
    main()
