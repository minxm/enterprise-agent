"""Day83 shadow drill: Java, Redis, Python, and PostgreSQL as separate processes.

The shadow database and Redis are new containers. This driver does not apply
migrations 006, 007, or 009, does not flush Redis, and does not change the
production database.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psycopg
from psycopg.rows import tuple_row

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
sys.path.insert(0, str(ROOT / "agent-python"))

from app.persistence.authorization_transaction import (  # noqa: E402
    AuthorizationTransactionFailed,
    FailClosedConnection,
)

CONTAINER = "enterprise-agent-day83-auth-shadow"
REDIS_CONTAINER = "enterprise-agent-day83-redis-shadow"
VOLUME = "day83_auth_shadow_data"
DB = "day83_auth_shadow"
ADMIN = "day83_admin"
IMAGE = "pgvector/pgvector:0.8.7-pg16"
REDIS_IMAGE = "redis:7.4.12-alpine"
JAVA_HOME = r"D:\Program Files\Java\jdk-25.0.4.1+1"
MAVEN = r"D:\Programs\maven\apache-maven-3.9.11\bin"
PYTHON = ROOT / "agent-python" / ".venv" / "Scripts" / "python.exe"
BCRYPT_JAR = Path(r"C:\Users\kongmo\.m2\repository\org\springframework\security\spring-security-crypto\6.5.11\spring-security-crypto-6.5.11.jar")
TA = "11111111-1111-4111-8111-111111111111"
TB = "22222222-2222-4222-8222-222222222222"
UA = "33333333-3333-4333-8333-333333333331"
UB = "44444444-4444-4444-8444-444444444441"
UC = "55555555-5555-4555-8555-555555555551"
UD = "66666666-6666-4666-8666-666666666661"
FORMAL = (
    "agent_auth_owner", "agent_auth_grant_owner", "agent_auth_context_owner",
    "agent_auth_run_owner", "agent_authorizer",
)
PRODUCTION_TABLES = (
    "agent.memory_item", "agent.memory_audit", "agent.checkpoints", "agent.checkpoint_blobs",
    "agent.checkpoint_writes", "agent.thread_run", "agent.knowledge_document", "agent.knowledge_chunk",
    "agent.schema_migrations", "business.contract", "business.flyway_schema_history",
)
PROTECTED_VOLUMES = (
    "enterprise-agent_postgres-data", "day72_auth_shadow_data", "day73_auth_migration_data",
    "day74_auth_shadow_data", "day75_auth_shadow_data", "day76_auth_shadow_data",
    "day77_auth_shadow_data", "day78_auth_shadow_data", "day79_auth_shadow_data",
    "day80_auth_shadow_data", "day81_auth_shadow_data", "day82_auth_shadow_data",
)
PASSWORD = "day83-password"


class RedisError(RuntimeError):
    pass


class ShadowRedis:
    def __init__(self, port: int, password: str) -> None:
        if port in {6379}:
            raise RuntimeError("refusing production redis port")
        self.port = port
        self.password = password

    def call(self, *args: str) -> object:
        if self.port == 6379:
            raise RuntimeError("refusing production redis port")
        banned = {"FLUSHDB", "FLUSHALL"}
        if args and args[0].upper() in banned:
            raise RuntimeError("refusing redis flush")
        with socket.create_connection(("127.0.0.1", self.port), 5) as sock:
            sock.sendall(_resp(("AUTH", self.password)))
            if _read_resp(sock) != "OK":
                raise RedisError("auth failed")
            sock.sendall(_resp(args))
            return _read_resp(sock)


def _resp(args: tuple[str, ...]) -> bytes:
    parts = [f"*{len(args)}\r\n".encode()]
    for arg in args:
        raw = arg.encode()
        parts.append(f"${len(raw)}\r\n".encode() + raw + b"\r\n")
    return b"".join(parts)


def _read_line(sock: socket.socket, pending: bytearray) -> str:
    while b"\r\n" not in pending:
        chunk = sock.recv(4096)
        if not chunk:
            raise RedisError("redis closed")
        pending.extend(chunk)
    line, _, rest = pending.partition(b"\r\n")
    pending[:] = rest
    return line.decode()


def _read_resp(sock: socket.socket) -> object:
    pending = bytearray()
    return _read_value(sock, pending)


def _read_value(sock: socket.socket, pending: bytearray) -> object:
    while not pending:
        chunk = sock.recv(4096)
        if not chunk:
            raise RedisError("redis closed")
        pending.extend(chunk)
    prefix = chr(pending.pop(0))
    if prefix == "+":
        return _read_line(sock, pending)
    if prefix == "-":
        raise RedisError(_read_line(sock, pending))
    if prefix == ":":
        return int(_read_line(sock, pending))
    if prefix == "$":
        size = int(_read_line(sock, pending))
        if size < 0:
            return None
        while len(pending) < size + 2:
            chunk = sock.recv(4096)
            if not chunk:
                raise RedisError("redis closed")
            pending.extend(chunk)
        value = bytes(pending[:size])
        del pending[: size + 2]
        return value.decode()
    if prefix == "*":
        count = int(_read_line(sock, pending))
        return [_read_value(sock, pending) for _ in range(count)]
    raise RedisError("unrecognized redis response")


def choose_port(start: int, stop: int, refused: set[int]) -> int:
    for port in range(start, stop):
        if port in refused:
            continue
        probe = socket.socket()
        probe.settimeout(0.2)
        busy = probe.connect_ex(("127.0.0.1", port)) == 0
        probe.close()
        if not busy:
            return port
    raise RuntimeError(f"no free port in {start}-{stop}")


def docker(*args: str) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(["docker", *args], capture_output=True, text=True)
    if completed.returncode != 0:
        message = (completed.stderr or completed.stdout or "docker failed")[-1500:]
        raise RuntimeError(message)
    return completed


def docker_names() -> list[str]:
    return [line for line in docker("ps", "-a", "--format", "{{.Names}}").stdout.split() if line]


def docker_volumes() -> list[str]:
    return docker("volume", "ls", "--format", "{{.Name}}").stdout.split()


def load_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def production_snapshot(env: dict[str, str]) -> dict[str, object]:
    connection = psycopg.connect(
        host=env.get("POSTGRES_HOST", "127.0.0.1"), port=int(env.get("POSTGRES_PORT", "5432")),
        dbname=env["POSTGRES_DB"], user=env["POSTGRES_USER"], password=env["POSTGRES_PASSWORD"],
        connect_timeout=5, autocommit=True,
    )
    if int(connection.info.port) != 5432 or connection.info.dbname != "enterprise":
        connection.close()
        raise RuntimeError("production snapshot target is not enterprise on port 5432")
    connection.execute("SET default_transaction_read_only = on")
    try:
        counts = {}
        for table in PRODUCTION_TABLES:
            present = connection.execute("SELECT to_regclass(%s)", (table,)).fetchone()
            counts[table] = None if present is None or present[0] is None else connection.execute(
                f"SELECT count(*) FROM {table}"
            ).fetchone()[0]
        policies = connection.execute(
            """
            SELECT count(*) FROM pg_policy AS policy
            JOIN pg_class AS relation ON relation.oid = policy.polrelid
            JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
            WHERE namespace.nspname IN ('agent', 'business')
            """
        ).fetchone()[0]
        roles = [row[0] for row in connection.execute(
            "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s) ORDER BY 1", (list(FORMAL),)
        ).fetchall()]
        auth = connection.execute("SELECT to_regnamespace('auth')").fetchone()[0]
        identity = connection.execute("SELECT system_identifier::text FROM pg_control_system()").fetchone()[0]
        return {
            "system_identifier": identity, "database": "enterprise", "port": 5432,
            "counts": counts, "policy_count": policies, "formal_roles": roles, "auth": auth,
        }
    finally:
        connection.close()


def connect(password: str, user: str, port: int, *, autocommit: bool) -> psycopg.Connection:
    if port == 5432 or DB in {"enterprise", "day71_auth_shadow", "day72_auth_shadow"}:
        raise RuntimeError("refusing a protected database")
    connection = psycopg.connect(
        host="127.0.0.1", port=port, dbname=DB, user=user, password=password,
        connect_timeout=5, autocommit=autocommit, row_factory=tuple_row,
    )
    if int(connection.info.port) == 5432 or connection.info.dbname != DB:
        connection.close()
        raise RuntimeError("shadow connection left the day83 database")
    return connection


def ensure_postgres(port: int, password: str) -> None:
    if port == 5432:
        raise RuntimeError("refusing production postgres port")
    names = docker_names()
    if CONTAINER in names:
        raise RuntimeError("day83 postgres container already exists; it was not removed")
    if VOLUME in docker_volumes():
        raise RuntimeError("day83 volume already exists; it was not deleted")
    for protected in PROTECTED_VOLUMES:
        if protected == VOLUME:
            raise RuntimeError("refusing to use a protected volume name")
    docker(
        "run", "-d", "--name", CONTAINER, "-p", f"127.0.0.1:{port}:5432",
        "-e", f"POSTGRES_USER={ADMIN}", "-e", f"POSTGRES_PASSWORD={password}", "-e", f"POSTGRES_DB={DB}",
        "-v", f"{VOLUME}:/var/lib/postgresql/data", IMAGE,
    )


def ensure_redis(port: int, password: str) -> None:
    if port == 6379:
        raise RuntimeError("refusing production redis port")
    if REDIS_CONTAINER in docker_names():
        raise RuntimeError("day83 redis container already exists; it was not removed")
    docker(
        "run", "-d", "--name", REDIS_CONTAINER, "-p", f"127.0.0.1:{port}:6379", REDIS_IMAGE,
        "redis-server", "--requirepass", password, "--protected-mode", "yes",
        "--save", "", "--appendonly", "no",
    )


def wait_postgres(port: int, password: str) -> None:
    for _ in range(60):
        try:
            connection = connect(password, ADMIN, port, autocommit=True)
            connection.execute("SELECT 1")
            connection.close()
            return
        except psycopg.Error:
            time.sleep(1)
    raise RuntimeError("day83 postgres shadow did not become ready")


def wait_redis(client: ShadowRedis) -> None:
    for _ in range(40):
        try:
            if client.call("PING") == "PONG":
                return
        except (OSError, RedisError):
            time.sleep(0.5)
    raise RuntimeError("day83 redis shadow did not become ready")


def psql(port: int, admin_password: str, script: str, variables: dict[str, str] | None = None) -> None:
    local = HERE / "_day83_driver.sql"
    local.write_text(script, encoding="utf-8")
    try:
        docker("exec", CONTAINER, "mkdir", "-p", "/draft")
        subprocess.run(["docker", "cp", f"{HERE}/.", f"{CONTAINER}:/draft"], check=True, capture_output=True)
        arguments = [
            "docker", "exec", "-e", f"PGPASSWORD={admin_password}", CONTAINER,
            "psql", "-U", ADMIN, "-d", DB, "-v", "ON_ERROR_STOP=1",
        ]
        for key, value in (variables or {}).items():
            arguments.extend(["-v", f"{key}={value}"])
        arguments.extend(["-f", "/draft/_day83_driver.sql"])
        completed = subprocess.run(arguments, capture_output=True, text=True)
        if completed.returncode != 0:
            raise RuntimeError((completed.stderr or completed.stdout)[-1500:])
    finally:
        local.unlink(missing_ok=True)


def install_roles(admin: psycopg.Connection, passwords: dict[str, str]) -> None:
    admin.execute("CREATE EXTENSION IF NOT EXISTS vector")
    for role, password in passwords.items():
        admin.execute(
            psycopg.sql.SQL(
                "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS"
            ).format(psycopg.sql.Identifier(role), psycopg.sql.Literal(password))
        )
    admin.execute("CREATE SCHEMA IF NOT EXISTS business AUTHORIZATION business_migrator")
    admin.execute("CREATE SCHEMA IF NOT EXISTS agent AUTHORIZATION agent_migrator")
    admin.execute(
        "REVOKE CREATE ON SCHEMA public FROM PUBLIC"
    )
    admin.execute(psycopg.sql.SQL("GRANT CONNECT, TEMP ON DATABASE {} TO business_migrator, business_app, agent_migrator, agent_app").format(psycopg.sql.Identifier(DB)))
    admin.execute("GRANT USAGE ON SCHEMA business TO business_app")
    admin.execute("GRANT USAGE ON SCHEMA agent TO agent_app, agent_migrator")
    admin.execute("ALTER ROLE business_migrator SET search_path = business")
    admin.execute("ALTER ROLE business_app SET search_path = business")
    admin.execute("ALTER ROLE agent_migrator SET search_path = agent")
    admin.execute("ALTER ROLE agent_app SET search_path = agent")
    admin.execute(
        """
        ALTER DEFAULT PRIVILEGES FOR ROLE business_migrator IN SCHEMA business
            GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO business_app
        """
    )
    admin.execute(
        """
        ALTER DEFAULT PRIVILEGES FOR ROLE business_migrator IN SCHEMA business
            GRANT USAGE, SELECT ON SEQUENCES TO business_app
        """
    )
    admin.execute(
        """
        ALTER DEFAULT PRIVILEGES FOR ROLE agent_migrator IN SCHEMA agent
            GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO agent_app
        """
    )
    admin.execute(
        """
        ALTER DEFAULT PRIVILEGES FOR ROLE agent_migrator IN SCHEMA agent
            GRANT USAGE, SELECT ON SEQUENCES TO agent_app
        """
    )


def bcrypt_hash() -> str:
    source = HERE / "Day83Hash.java"
    source.write_text(
        "import org.springframework.security.crypto.bcrypt.BCrypt;\n"
        "public class Day83Hash {\n"
        "  public static void main(String[] args) {\n"
        "    System.out.println(BCrypt.hashpw(args[0], BCrypt.gensalt(4)));\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )
    try:
        completed = subprocess.run(
            [str(Path(JAVA_HOME) / "bin" / "java"), "-cp", str(BCRYPT_JAR), "--source", "21", str(source), PASSWORD],
            capture_output=True, text=True, check=False,
        )
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr[-500:])
        value = completed.stdout.strip().splitlines()[-1]
        if not value.startswith("$2a$"):
            raise RuntimeError("bcrypt hash was not produced")
        return value
    finally:
        source.unlink(missing_ok=True)


def seed_users(admin: psycopg.Connection, password_hash: str) -> None:
    admin.execute(
        """
        INSERT INTO business.tenant (id, code, name, status) VALUES
            (%s, 'day83a', 'Day83 A', 'active'),
            (%s, 'day83b', 'Day83 B', 'active')
        """,
        (TA, TB),
    )
    permissions = {
        row[0]: row[1]
        for row in admin.execute("SELECT code, id FROM business.permission").fetchall()
    }
    role_grants = {
        "tenant_admin": [
            "tenant:manage", "contract:read", "contract:write", "contract:submit",
            "approval:decide", "policy:manage", "memory:read_tenant", "memory:manage_tenant",
        ],
        "contract_manager": ["contract:read", "contract:write", "contract:submit"],
        "approver": ["contract:read", "approval:decide"],
    }
    names = {"tenant_admin": "租户管理员", "contract_manager": "合同管理员", "approver": "审批人"}
    role_ids: dict[tuple[str, str], str] = {}
    for tenant in (TA, TB):
        for code, title in names.items():
            role_id = str(secrets_uuid())
            role_ids[(tenant, code)] = role_id
            admin.execute(
                "INSERT INTO business.role (id, tenant_id, code, name) VALUES (%s, %s, %s, %s)",
                (role_id, tenant, code, title),
            )
            for permission in role_grants[code]:
                admin.execute(
                    "INSERT INTO business.role_permission (role_id, permission_id, tenant_id) VALUES (%s, %s, %s)",
                    (role_id, permissions[permission], tenant),
                )
    users = (
        (UA, TA, "ada", "Ada"),
        (UB, TA, "bob", "Bob"),
        (UC, TA, "cara", "Cara"),
        (UD, TB, "dave", "Dave"),
    )
    for user_id, tenant, login, display in users:
        admin.execute(
            """
            INSERT INTO business.app_user (id, tenant_id, login_name, password_hash, display_name, status)
            VALUES (%s, %s, %s, %s, %s, 'active')
            """,
            (user_id, tenant, login, password_hash, display),
        )
    assignments = (
        (UA, TA, "tenant_admin"),
        (UB, TA, "tenant_admin"),
        (UC, TA, "contract_manager"),
        (UD, TB, "tenant_admin"),
    )
    for user_id, tenant, code in assignments:
        admin.execute(
            "INSERT INTO business.user_role (user_id, role_id, tenant_id) VALUES (%s, %s, %s)",
            (user_id, role_ids[(tenant, code)], tenant),
        )


def secrets_uuid() -> str:
    import uuid
    return str(uuid.uuid4())


def http_json(method: str, url: str, body: object | None = None, headers: dict[str, str] | None = None, timeout: float = 30) -> tuple[int, object]:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method=method)
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    if body is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        status = exc.code
    if not raw:
        return status, None
    try:
        return status, json.loads(raw.decode())
    except json.JSONDecodeError:
        return status, raw.decode(errors="replace")[:300]


def wait_http(url: str, seconds: int) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            status, _payload = http_json("GET", url, timeout=3)
            if status < 500:
                return True
        except (OSError, urllib.error.URLError):
            time.sleep(1)
    return False


class Bridge:
    def __init__(self, python_port: int, java_port: int, token: str) -> None:
        self.python_port = python_port
        self.java_port = java_port
        self.token = token
        self.mode = "forward"
        self.last_ticket: str | None = None
        self.held = threading.Event()
        self.release = threading.Event()
        self.server: ThreadingHTTPServer | None = None

    def serve(self, port: int) -> None:
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                bridge.handle(self)

            def do_GET(self) -> None:  # noqa: N802
                bridge.handle(self)

            def do_PUT(self) -> None:  # noqa: N802
                bridge.handle(self)

            def do_DELETE(self) -> None:  # noqa: N802
                bridge.handle(self)

            def log_message(self, fmt: str, *args: object) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def handle(self, handler: BaseHTTPRequestHandler) -> None:
        length = int(handler.headers.get("Content-Length", "0") or 0)
        body = handler.rfile.read(length) if length else b""
        ticket = handler.headers.get("X-Memory-Ticket")
        if ticket:
            self.last_ticket = ticket
        mode = self.mode
        if mode == "reject":
            self._reply(handler, 500, b"")
            return
        if mode == "hold":
            self.held.set()
            self.release.wait(20)
            self._reply(handler, 500, b"")
            return
        if mode == "redeem-and-drop":
            self._redeem(ticket)
            self._reply(handler, 500, b"")
            return
        self._forward(handler, body)

    def _redeem(self, ticket: str | None) -> None:
        if not ticket:
            return
        http_json(
            "GET",
            f"http://127.0.0.1:{self.java_port}/internal/v1/memory/tickets/redeem",
            headers={"X-Agent-Token": self.token, "X-Memory-Ticket": ticket},
            timeout=10,
        )

    def _forward(self, handler: BaseHTTPRequestHandler, body: bytes) -> None:
        import http.client
        headers = {
            key: value
            for key, value in handler.headers.items()
            if key.lower() not in {"host", "content-length"}
        }
        connection = http.client.HTTPConnection("127.0.0.1", self.python_port, timeout=25)
        try:
            connection.request(handler.command, handler.path, body=body, headers=headers)
            response = connection.getresponse()
            payload = response.read()
            status = response.status
            response_headers = response.getheaders()
        finally:
            connection.close()
        handler.send_response(status)
        for key, value in response_headers:
            if key.lower() not in {"transfer-encoding", "connection", "content-length"}:
                handler.send_header(key, value)
        handler.send_header("Content-Length", str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)

    def _reply(self, handler: BaseHTTPRequestHandler, status: int, payload: bytes) -> None:
        handler.send_response(status)
        handler.send_header("Content-Length", str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)

    def close(self) -> None:
        if self.server is not None:
            self.server.shutdown()


def grant_status(admin: psycopg.Connection, request_id: str) -> str | None:
    row = admin.execute(
        "SELECT status FROM auth.authorization_request WHERE request_id = %s", (request_id,)
    ).fetchone()
    return None if row is None else row[0]


def memory_count(admin: psycopg.Connection) -> int:
    return int(admin.execute("SELECT count(*) FROM agent.memory_item").fetchone()[0])


def memory_version(admin: psycopg.Connection, memory_id: str) -> int | None:
    row = admin.execute("SELECT version FROM agent.memory_item WHERE id = %s", (memory_id,)).fetchone()
    return None if row is None else int(row[0])


def issuer(redis: ShadowRedis, request_id: str) -> tuple[str, str, str] | None:
    raw = redis.call("GET", f"memory-grant-secret:v1:{request_id}")
    if not isinstance(raw, str):
        return None
    parts = raw.split("|")
    if len(parts) != 4 or parts[0] != "v1":
        return None
    return parts[1], parts[2], parts[3]


def sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def main() -> int:
    env = load_env(ROOT / ".env")
    production_redis = int(env.get("REDIS_PORT", "6379"))
    postgres_port = choose_port(55540, 55550, {5432})
    redis_port = choose_port(56390, 56400, {6379, production_redis})
    java_port = choose_port(18080, 18090, set())
    python_port = choose_port(18090, 18100, {java_port})
    bridge_port = choose_port(18100, 18110, {java_port, python_port})
    if postgres_port == 5432 or redis_port == 6379:
        raise RuntimeError("shadow ports collided with production")
    before_names = set(docker_names())
    before_volumes = set(docker_volumes())
    before = production_snapshot(env)
    admin_password = secrets.token_urlsafe(24)
    authorizer_password = secrets.token_urlsafe(24)
    app_password = secrets.token_urlsafe(18)
    migrator_password = secrets.token_urlsafe(18)
    business_password = secrets.token_urlsafe(18)
    business_migrator_password = secrets.token_urlsafe(18)
    redis_password = secrets.token_urlsafe(24)
    internal_token = secrets.token_urlsafe(32)
    jwt_secret = secrets.token_urlsafe(48)
    hidden = [
        admin_password, authorizer_password, app_password, migrator_password,
        business_password, business_migrator_password, redis_password, internal_token, jwt_secret,
        env.get("POSTGRES_PASSWORD", ""), env.get("REDIS_PASSWORD", ""), PASSWORD,
    ]
    results: list[dict[str, object]] = []
    processes: list[subprocess.Popen[str]] = []
    bridge: Bridge | None = None
    admin: psycopg.Connection | None = None
    redis: ShadowRedis | None = None
    identity = None
    error = None

    def scrub(value: object) -> object:
        text = value if isinstance(value, str) else json.dumps(value, default=str)
        for secret in hidden:
            if secret:
                text = text.replace(secret, "***")
        return text

    def record(name: str, passed: bool, detail: object, transport: str, stores: str, processes_used: str, grant: object) -> None:
        results.append({
            "id": name, "passed": bool(passed), "transport": transport, "stores": stores,
            "processes": processes_used, "grant": grant, "detail": scrub(detail),
        })

    try:
        ensure_postgres(postgres_port, admin_password)
        ensure_redis(redis_port, redis_password)
        wait_postgres(postgres_port, admin_password)
        redis = ShadowRedis(redis_port, redis_password)
        wait_redis(redis)
        admin = connect(admin_password, ADMIN, postgres_port, autocommit=True)
        identity = admin.execute("SELECT system_identifier::text FROM pg_control_system()").fetchone()[0]
        if identity == before["system_identifier"] or admin.info.dbname != DB:
            raise RuntimeError("shadow identity is not independent")
        install_roles(admin, {
            "business_migrator": business_migrator_password,
            "business_app": business_password,
            "agent_migrator": migrator_password,
            "agent_app": app_password,
        })
        psql(
            postgres_port, admin_password,
            "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\n\\ir /draft/001_create_authorization_roles.sql\n",
            {"auth_authorizer_password": authorizer_password, "rotate_authorizer_password": "no"},
        )
        psql(
            postgres_port, admin_password,
            "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\n\\ir /draft/apply_phase1.sql\n",
        )
        phase_a = admin.execute("SELECT to_regprocedure('agent.memory_context_write_guard()')").fetchone()[0]
        if phase_a is not None:
            raise RuntimeError("memory phase A was applied; day83 refuses 006")
        java_env = os.environ.copy()
        java_env.update({
            "JAVA_HOME": JAVA_HOME,
            "Path": f"{JAVA_HOME}\\bin;{MAVEN};{java_env.get('Path', '')}",
            "POSTGRES_HOST": "127.0.0.1",
            "POSTGRES_PORT": str(postgres_port),
            "POSTGRES_DB": DB,
            "BUSINESS_APP_PASSWORD": business_password,
            "BUSINESS_MIGRATOR_PASSWORD": business_migrator_password,
            "REDIS_HOST": "127.0.0.1",
            "REDIS_PORT": str(redis_port),
            "REDIS_PASSWORD": redis_password,
            "JWT_SECRET": jwt_secret,
            "JWT_ISSUER": "enterprise-agent",
            "AGENT_INTERNAL_TOKEN": internal_token,
            "ENTERPRISE_AUTH_DB_URL": f"jdbc:postgresql://127.0.0.1:{postgres_port}/{DB}",
            "ENTERPRISE_AUTH_DB_USERNAME": "agent_authorizer",
            "ENTERPRISE_AUTH_DB_PASSWORD": authorizer_password,
            "ENTERPRISE_AUTH_DB_SCHEMA": "auth",
            "SERVER_PORT": str(java_port),
            "AGENT_SERVICE_BASE_URL": f"http://127.0.0.1:{bridge_port}",
            "AGENT_SERVICE_READ_TIMEOUT": "30s",
        })
        if ":5432/" in java_env["ENTERPRISE_AUTH_DB_URL"] or java_env["POSTGRES_DB"] == "enterprise":
            raise RuntimeError("java environment points at production")
        python_env = os.environ.copy()
        python_env.update({
            "APP_ENV": "dev",
            "POSTGRES_HOST": "127.0.0.1",
            "POSTGRES_PORT": str(postgres_port),
            "POSTGRES_DB": DB,
            "AGENT_APP_USER": "agent_app",
            "AGENT_APP_PASSWORD": app_password,
            "AGENT_MIGRATOR_USER": "agent_migrator",
            "AGENT_MIGRATOR_PASSWORD": migrator_password,
            "REDIS_HOST": "127.0.0.1",
            "REDIS_PORT": str(redis_port),
            "REDIS_PASSWORD": redis_password,
            "ENTERPRISE_INFRA_ENABLED": "true",
            "AGENT_INTERNAL_TOKEN": internal_token,
            "JAVA_BASE_URL": f"http://127.0.0.1:{java_port}",
            "PYTHONUNBUFFERED": "1",
        })
        if python_env["POSTGRES_PORT"] in {"5432", ""} or python_env["REDIS_PORT"] in {"6379", ""}:
            raise RuntimeError("python environment points at production")
        if authorizer_password in python_env.values():
            raise RuntimeError("authorizer password was placed in the python environment")
        bridge = Bridge(python_port, java_port, internal_token)
        bridge.serve(bridge_port)
        print(f"shadow postgres={postgres_port} redis={redis_port} identity={identity}", flush=True)
        java_log = open(HERE / "day83_java.log", "w", encoding="utf-8")
        python_log = open(HERE / "day83_python.log", "w", encoding="utf-8")
        java = subprocess.Popen(
            [
                str(Path(MAVEN) / "mvn.cmd"), "-q", "spring-boot:run",
                "-Dspring-boot.run.profiles=dev",
                f"-Dspring-boot.run.arguments=--server.port={java_port} --agent.service.base-url=http://127.0.0.1:{bridge_port} --agent.service.read-timeout=30s --agent.service.connect-timeout=3s",
            ],
            cwd=ROOT / "backend-java", env=java_env, stdout=java_log, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
        python = subprocess.Popen(
            [str(PYTHON), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(python_port)],
            cwd=ROOT / "agent-python", env=python_env, stdout=python_log, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
        processes.extend([java, python])
        java_up = wait_http(f"http://127.0.0.1:{java_port}/api/auth/login", 240)
        python_up = wait_http(f"http://127.0.0.1:{python_port}/api/v1/health", 180)
        print(f"processes java={java_up} python={python_up}", flush=True)
        if not java_up or not python_up:
            raise RuntimeError(f"processes not ready java={java_up} python={python_up}")
        seed_users(admin, bcrypt_hash())
        hidden.append(PASSWORD)

        def login(tenant: str, username: str) -> str:
            status, payload = http_json(
                "POST", f"http://127.0.0.1:{java_port}/api/auth/login",
                {"tenantCode": tenant, "username": username, "password": PASSWORD},
            )
            if status != 200 or not isinstance(payload, dict):
                raise RuntimeError(f"login failed status={status}")
            return str(payload["data"]["token"])

        def api(method: str, path: str, token: str, body: object | None = None, request_id: str | None = None) -> tuple[int, object]:
            headers = {"Authorization": f"Bearer {token}"}
            if request_id:
                headers["X-Request-ID"] = request_id
            return http_json(method, f"http://127.0.0.1:{java_port}{path}", body, headers)

        ada = login("day83a", "ada")
        bob = login("day83a", "bob")
        cara = login("day83a", "cara")
        dave = login("day83b", "dave")
        record("jwt-login", True, {"users": 4}, "real-http", "real-postgresql", "java-process", None)

        request_a = "day83-create-a"
        status, payload = api("POST", "/api/v1/agent/memories", ada, {
            "scope": "user", "memoryType": "preference", "content": "day83 user memory",
        }, request_a)
        memory_id = None
        version = None
        if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
            memory_id = payload["data"].get("id")
            version = payload["data"].get("version")
        record(
            "A-create",
            status == 200 and version == 1 and grant_status(admin, request_a) == "consumed" and memory_count(admin) == 1,
            {"http": status, "version": version},
            "real-http", "real-postgresql+real-redis", "java-and-python-processes",
            grant_status(admin, request_a),
        )
        status, payload = api("GET", f"/api/v1/agent/memories/{memory_id}", ada, request_id="day83-read-a")
        record(
            "B-read",
            status == 200 and isinstance(payload, dict) and payload.get("data", {}).get("content") == "day83 user memory",
            {"http": status},
            "real-http", "real-postgresql+real-redis", "java-and-python-processes",
            grant_status(admin, "day83-read-a"),
        )
        status, payload = api("PUT", f"/api/v1/agent/memories/{memory_id}", ada, {
            "expectedVersion": 1, "content": "day83 user memory updated",
        }, "day83-update-a")
        record(
            "C-update",
            status == 200 and isinstance(payload, dict) and payload.get("data", {}).get("version") == 2
            and memory_version(admin, str(memory_id)) == 2 and grant_status(admin, "day83-update-a") == "consumed",
            {"http": status, "version": None if not isinstance(payload, dict) else payload.get("data", {}).get("version")},
            "real-http", "real-postgresql+real-redis", "java-and-python-processes",
            grant_status(admin, "day83-update-a"),
        )
        status, _payload = api("GET", f"/api/v1/agent/memories/{memory_id}", bob, request_id="day83-cross-user")
        record(
            "D-cross-user",
            status == 404 and memory_version(admin, str(memory_id)) == 2,
            {"http": status},
            "real-http", "real-postgresql+real-redis", "java-and-python-processes",
            grant_status(admin, "day83-cross-user"),
        )
        status, shared = api("POST", "/api/v1/agent/memories", ada, {
            "scope": "tenant", "memoryType": "organization_practice", "content": "day83 shared",
        }, "day83-shared")
        shared_id = shared.get("data", {}).get("id") if isinstance(shared, dict) else None
        denied, _payload = api("GET", "/api/v1/agent/memories?scope=tenant", cara, request_id="day83-ordinary-list")
        foreign, _payload = api("GET", f"/api/v1/agent/memories/{shared_id}", dave, request_id="day83-cross-tenant")
        record(
            "E-cross-tenant",
            status == 200 and denied == 403 and foreign == 404 and grant_status(admin, "day83-ordinary-list") is None,
            {"create": status, "ordinary": denied, "other_tenant": foreign},
            "real-http", "real-postgresql+real-redis", "java-and-python-processes",
            {"shared": grant_status(admin, "day83-shared"), "foreign_get": grant_status(admin, "day83-cross-tenant")},
        )
        status, payload = api("POST", "/api/v1/agent/memories", cara, {
            "scope": "tenant", "memoryType": "organization_practice", "content": "should fail",
        }, "day83-no-permission")
        record(
            "F-no-permission",
            status == 403 and grant_status(admin, "day83-no-permission") is None,
            {"http": status, "message": None if not isinstance(payload, dict) else payload.get("message")},
            "real-http", "real-postgresql", "java-process",
            grant_status(admin, "day83-no-permission"),
        )
        before_count = memory_count(admin)
        status, payload = api("POST", "/api/v1/agent/memories", ada, {
            "scope": "user", "memoryType": "preference", "content": "forged",
            "tenantId": TB, "actorId": UD,
        }, "day83-forged-body")
        record(
            "G-body-identity-ignored",
            status == 400 and memory_count(admin) == before_count and grant_status(admin, "day83-forged-body") is None,
            {"http": status},
            "real-http", "real-postgresql", "java-process",
            grant_status(admin, "day83-forged-body"),
        )
        forged, _payload = http_json(
            "POST", f"http://127.0.0.1:{python_port}/internal/v1/memories",
            {"scope": "user", "memory_type": "preference", "content": "forged", "tenant_id": TB, "actor_id": UD},
            {"X-Agent-Token": internal_token},
        )
        missing, _payload = http_json(
            "POST", f"http://127.0.0.1:{python_port}/internal/v1/memories",
            {"scope": "user", "memory_type": "preference", "content": "forged"},
            {"X-Agent-Token": "not-the-token"},
        )
        record(
            "H-python-forged-identity",
            forged in {401, 422} and missing == 401 and memory_count(admin) == before_count,
            {"forged_body": forged, "wrong_token": missing},
            "real-http", "real-postgresql", "python-process",
            None,
        )
        replay, _payload = http_json(
            "POST", f"http://127.0.0.1:{python_port}/internal/v1/memories",
            {"scope": "user", "memory_type": "preference", "content": "replay"},
            {"X-Agent-Token": internal_token, "X-Memory-Ticket": bridge.last_ticket or ""},
        )
        record(
            "I-ticket-replay",
            bool(bridge.last_ticket) and replay == 401 and grant_status(admin, request_a) == "consumed",
            {"http": replay, "ticket_captured": bool(bridge.last_ticket)},
            "real-http", "real-redis", "java-and-python-processes",
            grant_status(admin, request_a),
        )
        issued = issuer(redis, request_a)
        if issued:
            hidden.append(issued[1])
        second = None
        if issued:
            app = connect(app_password, "agent_app", postgres_port, autocommit=True)
            try:
                app.execute("SELECT auth.consume_grant(%s, %s)", (issued[0], issued[1]))
                second = "consumed-again"
            except psycopg.Error as exc:
                second = exc.sqlstate
            finally:
                app.close()
        record(
            "J-grant-replay",
            second == "28000" and grant_status(admin, request_a) == "consumed",
            {"sqlstate": second},
            "direct-function", "real-postgresql", "none",
            grant_status(admin, request_a),
        )

        bridge.mode = "reject"
        status, _payload = api("POST", "/api/v1/agent/memories", ada, {
            "scope": "user", "memoryType": "preference", "content": "leave issued",
        }, "day83-issued")
        bridge.mode = "forward"
        issued_row = issuer(redis, "day83-issued")
        if issued_row:
            hidden.append(issued_row[1])
        wrong = None
        if issued_row:
            app = connect(app_password, "agent_app", postgres_port, autocommit=False)
            try:
                app.execute("SELECT auth.consume_grant(%s, %s)", (issued_row[0], "b" * 43))
                app.commit()
                wrong = "committed"
            except psycopg.Error as exc:
                app.rollback()
                wrong = exc.sqlstate
            finally:
                app.close()
        record(
            "K-wrong-proof",
            status >= 500 and wrong == "28000" and grant_status(admin, "day83-issued") == "issued",
            {"http": status, "sqlstate": wrong},
            "real-http-issue-then-direct-consume", "real-postgresql+real-redis", "java-process",
            grant_status(admin, "day83-issued"),
        )
        expired_http = None
        if issued_row:
            raw_ticket = secrets.token_urlsafe(32)
            hidden.append(raw_ticket)
            body = (
                f"v2|{TA}|{UA}|memory_create_user|user|false|false|-|0|1|"
                f"day83-issued|{issued_row[0]}|{issued_row[2]}"
            )
            redis.call("SET", "memory-ticket:v2:" + sha256(raw_ticket), body, "EX", "180")
            expired_http, _payload = http_json(
                "GET", f"http://127.0.0.1:{java_port}/internal/v1/memory/tickets/redeem",
                headers={"X-Agent-Token": internal_token, "X-Memory-Ticket": raw_ticket},
            )
        record(
            "L-expired-ticket",
            expired_http == 401 and grant_status(admin, "day83-issued") == "issued",
            {"http": expired_http},
            "real-http", "real-redis+real-postgresql", "java-process",
            grant_status(admin, "day83-issued"),
        )
        before_rows = memory_count(admin)
        status, payload = api("PUT", f"/api/v1/agent/memories/{memory_id}", ada, {
            "expectedVersion": 99, "content": "should roll back",
        }, "day83-rollback")
        record(
            "O-business-rollback",
            status == 409 and memory_version(admin, str(memory_id)) == 2 and grant_status(admin, "day83-rollback") == "issued",
            {"http": status, "message": None if not isinstance(payload, dict) else payload.get("message")},
            "real-http", "real-postgresql+real-redis", "java-and-python-processes",
            grant_status(admin, "day83-rollback"),
        )
        before_rows = memory_count(admin)
        status, payload = api("POST", "/api/v1/agent/memories", ada, {
            "scope": "user", "memoryType": "preference", "content": "day83 user memory",
        }, request_a)
        record(
            "P-reissue-consumed",
            status == 409 and memory_count(admin) == before_rows and grant_status(admin, request_a) == "consumed",
            {"http": status, "message": None if not isinstance(payload, dict) else payload.get("message")},
            "real-http", "real-postgresql+real-redis", "java-process",
            grant_status(admin, request_a),
        )

        bridge.mode = "hold"
        bridge.held.clear()
        bridge.release.clear()
        holder: dict[str, object] = {}

        def held_create() -> None:
            holder["result"] = api("POST", "/api/v1/agent/memories", ada, {
                "scope": "user", "memoryType": "preference", "content": "concurrent ticket",
            }, "day83-concurrent-ticket")

        thread = threading.Thread(target=held_create)
        thread.start()
        bridge.held.wait(20)
        winners = []

        def redeem_once() -> None:
            code, _payload = http_json(
                "GET", f"http://127.0.0.1:{java_port}/internal/v1/memory/tickets/redeem",
                headers={"X-Agent-Token": internal_token, "X-Memory-Ticket": bridge.last_ticket or ""},
            )
            winners.append(code)

        pair = [threading.Thread(target=redeem_once) for _ in range(2)]
        for item in pair:
            item.start()
        for item in pair:
            item.join()
        bridge.release.set()
        thread.join()
        bridge.mode = "forward"
        record(
            "Q-concurrent-redeem",
            sorted(winners) == [200, 401] and grant_status(admin, "day83-concurrent-ticket") == "issued",
            {"redeem": sorted(winners), "create": holder.get("result", (None, None))[0]},
            "real-http", "real-redis+real-postgresql", "java-process",
            grant_status(admin, "day83-concurrent-ticket"),
        )

        bridge.mode = "reject"
        status, _payload = api("POST", "/api/v1/agent/memories", ada, {
            "scope": "user", "memoryType": "preference", "content": "concurrent grant",
        }, "day83-concurrent-grant")
        bridge.mode = "forward"
        concurrent = issuer(redis, "day83-concurrent-grant")
        if concurrent:
            hidden.append(concurrent[1])
        outcomes: list[str] = []

        def consume_once() -> None:
            if concurrent is None:
                outcomes.append("missing")
                return
            connection = connect(app_password, "agent_app", postgres_port, autocommit=False)
            try:
                connection.execute("SELECT auth.consume_grant(%s, %s)", (concurrent[0], concurrent[1]))
                connection.commit()
                outcomes.append("ok")
            except psycopg.Error as exc:
                connection.rollback()
                outcomes.append(exc.sqlstate or "error")
            finally:
                connection.close()

        workers = [threading.Thread(target=consume_once) for _ in range(2)]
        for item in workers:
            item.start()
        for item in workers:
            item.join()
        record(
            "R-concurrent-consume",
            status >= 500 and outcomes.count("ok") == 1 and grant_status(admin, "day83-concurrent-grant") == "consumed",
            {"http": status, "outcomes": outcomes},
            "real-http-issue-then-direct-consume", "real-postgresql+real-redis", "java-process",
            grant_status(admin, "day83-concurrent-grant"),
        )

        bridge.mode = "redeem-and-drop"
        status, _payload = api("POST", "/api/v1/agent/memories", ada, {
            "scope": "user", "memoryType": "preference", "content": "recover me",
        }, "day83-recover")
        left = grant_status(admin, "day83-recover")
        bridge.mode = "forward"
        status, payload = api("POST", "/api/v1/agent/memories", ada, {
            "scope": "user", "memoryType": "preference", "content": "recovered",
        }, "day83-recover")
        record(
            "S-redeem-then-exit-recovers",
            left == "issued" and status == 200 and grant_status(admin, "day83-recover") == "consumed",
            {"after_exit": left, "retry": status},
            "real-http", "real-postgresql+real-redis", "java-and-python-processes",
            grant_status(admin, "day83-recover"),
        )

        proof_row = issuer(redis, "day83-issued")
        followed = None
        sqlstate = None
        fresh_ok = False
        if proof_row:
            connection = FailClosedConnection.connect(
                host="127.0.0.1", port=postgres_port, dbname=DB, user="agent_app", password=app_password,
                autocommit=False, row_factory=tuple_row,
            )
            try:
                connection.execute("SELECT set_config('app.tenant_id', %s, true)", (TA,))
                try:
                    with connection.transaction():
                        connection.execute("SELECT auth.consume_grant(%s, %s)", (proof_row[0], "c" * 43))
                except psycopg.Error as exc:
                    sqlstate = exc.sqlstate
                try:
                    connection.execute("SELECT current_setting('app.tenant_id', true)")
                    followed = "continued"
                except AuthorizationTransactionFailed:
                    followed = "AuthorizationTransactionFailed"
            finally:
                connection.close()
            fresh = connect(app_password, "agent_app", postgres_port, autocommit=True)
            try:
                fresh_ok = fresh.execute("SELECT 1").fetchone()[0] == 1
            finally:
                fresh.close()
        record(
            "T-savepoint-fail-closed",
            sqlstate == "28000" and followed == "AuthorizationTransactionFailed" and fresh_ok
            and grant_status(admin, "day83-issued") == "issued",
            {"sqlstate": sqlstate, "follow": followed, "fresh_connection": fresh_ok},
            "direct-function", "real-postgresql", "none",
            grant_status(admin, "day83-issued"),
        )

        docker("stop", REDIS_CONTAINER)
        status, _payload = api("POST", "/api/v1/agent/memories", ada, {
            "scope": "user", "memoryType": "preference", "content": "redis down",
        }, "day83-redis-down")
        redis_down_count = memory_count(admin)
        docker("start", REDIS_CONTAINER)
        wait_redis(redis)
        record(
            "M-redis-down",
            status >= 500 and redis.call("PING") == "PONG",
            {"http": status, "rows": redis_down_count},
            "real-http", "real-redis-stopped", "java-and-python-processes",
            grant_status(admin, "day83-redis-down"),
        )
        docker("stop", CONTAINER)
        status, _payload = api("POST", "/api/v1/agent/memories", ada, {
            "scope": "user", "memoryType": "preference", "content": "postgres down",
        }, "day83-pg-down")
        docker("start", CONTAINER)
        wait_postgres(postgres_port, admin_password)
        admin.close()
        admin = connect(admin_password, ADMIN, postgres_port, autocommit=True)
        record(
            "N-postgres-down",
            status >= 500 and admin.execute("SELECT current_database()").fetchone()[0] == DB,
            {"http": status},
            "real-http", "real-postgresql-stopped", "java-and-python-processes",
            "unknown-until-restart",
        )
    except Exception as exc:
        error = scrub(str(exc))
        record("setup-or-run", False, {"error": error}, "n/a", "n/a", "n/a", None)
    finally:
        if bridge is not None:
            bridge.release.set()
            bridge.close()
        for process in processes:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True)
        if admin is not None and not admin.closed:
            admin.close()
        after = None
        try:
            after = production_snapshot(env)
        except Exception as exc:
            after = {"error": scrub(str(exc))}
        after_names = set(docker_names())
        after_volumes = set(docker_volumes())
        report = {
            "postgres": {"container": CONTAINER, "volume": VOLUME, "database": DB, "port": postgres_port, "system_identifier": identity},
            "redis": {"container": REDIS_CONTAINER, "port": redis_port},
            "java_port": java_port, "python_port": python_port, "bridge_port": bridge_port,
            "phase_a_applied": False, "migrations_006_007_009": "not-executed",
            "production_before": before, "production_after": after,
            "production_unchanged": before == after,
            "protected_containers_kept": sorted(name for name in before_names if name.startswith("enterprise-agent-day") and name in after_names),
            "protected_volumes_kept": sorted(name for name in PROTECTED_VOLUMES if name in before_volumes and name in after_volumes),
            "results": results,
            "error": error,
        }
        (HERE / "day83_results.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        print(json.dumps({
            "passed": sum(1 for item in results if item["passed"]),
            "failed": sum(1 for item in results if not item["passed"]),
            "production_unchanged": report["production_unchanged"],
            "error": error,
            "postgres_port": postgres_port,
            "redis_port": redis_port,
            "identity": identity,
        }, default=str))
    return 0 if error is None and all(item["passed"] for item in results) else 1


if __name__ == "__main__":
    sys.exit(main())
