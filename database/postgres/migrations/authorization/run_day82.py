"""Day82 shadow: ticket, grant, and failure timing on independent Redis and PostgreSQL.

The driver stands in for the Java issuer. It does not start the Spring or FastAPI
processes, does not connect to production Redis, and does not apply phase B or 009.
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
from pathlib import Path

import psycopg
from psycopg_pool import ConnectionPool

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
sys.path.insert(0, str(ROOT / "agent-python"))
sys.path.insert(0, str(HERE))

from app.persistence.authorization_transaction import (  # noqa: E402
    AuthorizationTransactionFailed,
    FailClosedConnection,
    release_authorization_failure,
)
from app.persistence.postgres import memory_transaction  # noqa: E402
from run_day74 import PRODUCTION_TABLES, load_env, split_sql  # noqa: E402

MIGRATIONS = ROOT / "agent-python" / "migrations"
CONTAINER = "enterprise-agent-day82-auth-shadow"
REDIS_CONTAINER = "enterprise-agent-day82-redis-shadow"
VOLUME = "day82_auth_shadow_data"
DB = "day82_auth_shadow"
ADMIN = "day82_admin"
IMAGE = "pgvector/pgvector:0.8.7-pg16"
REDIS_IMAGE = "redis:7.4.12-alpine"
TA = "11111111-1111-4111-8111-111111111111"
TB = "22222222-2222-4222-8222-222222222222"
UA1 = "33333333-3333-4333-8333-333333333331"
UB1 = "44444444-4444-4444-8444-444444444441"
A1 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"
A3 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa3"
B1 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1"
C1 = "cccccccc-cccc-4ccc-8ccc-ccccccccccc1"
SEED_SHA = "ab" * 32
UPDATED_SHA = "cd" * 32
FORMAL = (
    "agent_auth_owner", "agent_auth_grant_owner", "agent_auth_context_owner",
    "agent_auth_run_owner", "agent_authorizer",
)
PROTECTED_VOLUMES = (
    "enterprise-agent_postgres-data", "day72_auth_shadow_data", "day73_auth_migration_data",
    "day74_auth_shadow_data", "day75_auth_shadow_data", "day76_auth_shadow_data",
    "day77_auth_shadow_data", "day78_auth_shadow_data", "day79_auth_shadow_data",
    "day80_auth_shadow_data", "day81_auth_shadow_data",
)
PROTECTED_CONTAINERS = tuple(
    f"enterprise-agent-day{day}-auth-shadow" for day in range(72, 82)
) + ("enterprise-agent-day73-auth-migration",)
TICKET_PREFIX = "memory-ticket:v2:"
ISSUER_PREFIX = "memory-grant-secret:v1:"


class RedisError(RuntimeError):
    pass


class ShadowRedis:
    def __init__(self, port: int, password: str) -> None:
        if port == 6379:
            raise RuntimeError("refusing production redis port")
        self.port = port
        self.password = password

    def call(self, *args: str) -> object:
        if self.port == 6379:
            raise RuntimeError("refusing production redis port")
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


def choose_port(candidates: tuple[int, ...], refused: set[int]) -> int:
    for port in candidates:
        if port in refused:
            continue
        probe = socket.socket()
        probe.settimeout(0.3)
        busy = probe.connect_ex(("127.0.0.1", port)) == 0
        probe.close()
        if not busy:
            return port
    raise RuntimeError("no free shadow port")


def docker(*args: str) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(["docker", *args], capture_output=True, text=True)
    if completed.returncode != 0:
        message = (completed.stderr or completed.stdout or "docker failed")[-1500:]
        raise RuntimeError(message)
    return completed


def docker_names() -> list[str]:
    completed = docker("ps", "-a", "--format", "{{.Names}}")
    return [line for line in completed.stdout.split() if line]


def docker_volumes() -> list[str]:
    completed = docker("volume", "ls", "--format", "{{.Name}}")
    return completed.stdout.split()


def connect(password: str, user: str, port: int, autocommit: bool = False) -> psycopg.Connection:
    if port == 5432 or DB in {"enterprise", "day71_auth_shadow", "day72_auth_shadow"}:
        raise RuntimeError("refusing a protected database")
    connection = psycopg.connect(
        host="127.0.0.1", port=port, dbname=DB, user=user, password=password,
        connect_timeout=5, autocommit=autocommit,
    )
    if int(connection.info.port) == 5432 or connection.info.dbname != DB:
        connection.close()
        raise RuntimeError("shadow connection left the day82 database")
    return connection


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


def ensure_postgres(port: int, password: str) -> None:
    if port == 5432:
        raise RuntimeError("refusing production postgres port")
    names = docker_names()
    for protected in PROTECTED_CONTAINERS:
        if protected == CONTAINER:
            raise RuntimeError("day82 container name collides with a protected container")
    if CONTAINER in names:
        docker("rm", "-f", CONTAINER)
    volumes = docker_volumes()
    if VOLUME in volumes:
        docker("volume", "rm", VOLUME)
    docker(
        "run", "-d", "--name", CONTAINER, "-p", f"127.0.0.1:{port}:5432",
        "-e", f"POSTGRES_USER={ADMIN}", "-e", f"POSTGRES_PASSWORD={password}", "-e", f"POSTGRES_DB={DB}",
        "-v", f"{VOLUME}:/var/lib/postgresql/data", IMAGE,
    )


def ensure_redis(port: int, password: str, production_port: int) -> None:
    if port in {6379, production_port}:
        raise RuntimeError("refusing production redis port")
    if REDIS_CONTAINER in docker_names():
        docker("rm", "-f", REDIS_CONTAINER)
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
    raise RuntimeError("day82 postgres shadow did not become ready")


def wait_redis(client: ShadowRedis) -> None:
    for _ in range(40):
        try:
            if client.call("PING") == "PONG":
                return
        except (OSError, RedisError):
            time.sleep(0.5)
    raise RuntimeError("day82 redis shadow did not become ready")


def psql(port: int, admin_password: str, script: str, variables: dict[str, str] | None = None) -> None:
    local = HERE / "_day82_driver.sql"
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
        arguments.extend(["-f", "/draft/_day82_driver.sql"])
        completed = subprocess.run(arguments, capture_output=True, text=True)
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout)[-1500:]
            raise RuntimeError(message)
    finally:
        local.unlink(missing_ok=True)


def apply_file(connection: psycopg.Connection, path: Path) -> None:
    for number, statement in enumerate(split_sql(path.read_text(encoding="utf-8")), start=1):
        try:
            connection.execute(statement)
        except psycopg.Error as exc:
            raise RuntimeError(f"{path.name} statement {number} failed: {exc.sqlstate}") from exc


def install(admin: psycopg.Connection, passwords: dict[str, str]) -> None:
    admin.execute("CREATE SCHEMA agent")
    admin.execute("CREATE SCHEMA business")
    admin.execute("CREATE TABLE business.contract (id integer PRIMARY KEY)")
    admin.execute("INSERT INTO business.contract VALUES (1)")
    for role, password in passwords.items():
        admin.execute(psycopg.sql.SQL(
            "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS"
        ).format(psycopg.sql.Identifier(role), psycopg.sql.Literal(password)))
        admin.execute(psycopg.sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
            psycopg.sql.Identifier(DB), psycopg.sql.Identifier(role),
        ))
    for name in ("004_langgraph_checkpoint.sql", "005_memory.sql", "006_thread_run.sql", "001_knowledge.sql", "007_checkpoint_rls.sql"):
        apply_file(admin, MIGRATIONS / name)
    admin.execute("GRANT USAGE ON SCHEMA agent TO agent_app, agent_migrator")
    admin.execute("GRANT USAGE ON SCHEMA business TO business_app")
    admin.execute("GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA agent TO agent_migrator")
    admin.execute("ALTER SCHEMA agent OWNER TO agent_migrator")
    admin.execute(
        """
        INSERT INTO agent.memory_item (
            id, tenant_id, user_id, scope, memory_type, content, source, confidence,
            status, created_by, version, metadata, content_sha256, expires_at
        ) VALUES
        (%s, %s, %s, 'user', 'preference', 'synthetic-a1', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, NULL),
        (%s, %s, %s, 'user', 'preference', 'synthetic-a3', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, NULL),
        (%s, %s, %s, 'user', 'preference', 'synthetic-b1', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, NULL),
        (%s, %s, %s, 'user', 'preference', 'synthetic-c1', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, NULL)
        """,
        (A1, TA, UA1, UA1, SEED_SHA, A3, TA, UA1, UA1, SEED_SHA, B1, TB, UB1, UB1, SEED_SHA, C1, TA, UA1, UA1, SEED_SHA),
    )


def issue_memory(connection, request, tenant, actor, action, scope, read, write, proof, memory=None, version=None):
    try:
        row = connection.execute(
            """
            SELECT grant_id::text, outcome FROM auth.issue_memory_grant(
                gen_random_uuid(), %s, %s, %s, %s, 'memory', NULL, %s, %s, %s, NULL, %s, %s,
                pg_catalog.clock_timestamp() + interval '2 minutes', %s)
            """,
            (request, tenant, actor, action, scope, read, write, memory, version, proof),
        ).fetchone()
        return {"ok": True, "grant_id": row[0], "outcome": row[1]}
    except psycopg.Error as exc:
        return {"ok": False, "sqlstate": exc.sqlstate}


def status_of(admin, request: str) -> str | None:
    row = admin.execute(
        "SELECT status FROM auth.authorization_request WHERE request_id = %s", (request,)
    ).fetchone()
    return None if row is None else row[0]


def tenant_of(admin, request: str) -> str | None:
    row = admin.execute(
        "SELECT tenant_id::text FROM auth.authorization_request WHERE request_id = %s", (request,)
    ).fetchone()
    return None if row is None else row[0]


def capture(work) -> str:
    try:
        work()
        return "committed"
    except psycopg.Error as exc:
        return exc.sqlstate or "error"
    except AuthorizationTransactionFailed as exc:
        return "poison:" + (exc.sqlstate or "unknown")


def digest(*parts: object) -> str:
    raw = "|".join("" if part is None else str(part) for part in parts)
    return hashlib.sha256(raw.encode()).hexdigest()


def ticket_key(ticket: str) -> str:
    return TICKET_PREFIX + hashlib.sha256(ticket.encode()).hexdigest()


def issuer_key(request_id: str) -> str:
    return ISSUER_PREFIX + request_id


def encode_ticket(claim: dict[str, object], request_id: str, grant_id: str, expires_ms: int) -> str:
    scope = claim["scope"] if claim["scope"] is not None else "-"
    memory = claim["memory"] if claim["memory"] is not None else "-"
    version = "0" if claim["version"] is None else str(claim["version"])
    return "|".join([
        "v2", str(claim["tenant"]), str(claim["actor"]), str(claim["action"]), str(scope),
        str(claim["read"]).lower(), str(claim["write"]).lower(), str(memory), version,
        str(expires_ms), request_id, grant_id,
    ])


def parse_ticket(raw: object, now_ms: int) -> dict[str, object] | None:
    if not isinstance(raw, str):
        return None
    parts = raw.split("|")
    if len(parts) != 12 or parts[0] != "v2":
        return None
    try:
        expires_ms = int(parts[9])
    except ValueError:
        return None
    if now_ms >= expires_ms:
        return None
    return {
        "tenant": parts[1], "actor": parts[2], "action": parts[3],
        "scope": None if parts[4] == "-" else parts[4],
        "read": parts[5] == "true", "write": parts[6] == "true",
        "memory": None if parts[7] == "-" else parts[7],
        "version": None if parts[8] == "0" else int(parts[8]),
        "request_id": parts[10], "grant_id": parts[11],
    }


def publish(client: ShadowRedis, request_id: str, issued: dict[str, object], claim: dict[str, object], proof: str, expires_ms: int | None = None) -> str | None:
    if issued.get("outcome") not in {"issued", "reused"}:
        return None
    grant_id = str(issued["grant_id"])
    stamp = int(time.time() * 1000) + 180_000 if expires_ms is None else expires_ms
    body = encode_ticket(claim, request_id, grant_id, stamp)
    summary = digest(claim["tenant"], claim["actor"], claim["action"], claim["scope"], claim["memory"], claim["version"], grant_id)
    record = f"v1|{grant_id}|{proof}|{summary}"
    if client.call("SET", issuer_key(request_id), record, "EX", "900") != "OK":
        raise RedisError("issuer record was not written")
    ticket = secrets.token_urlsafe(32)
    created = client.call("SET", ticket_key(ticket), body, "EX", "180", "NX")
    if created != "OK":
        raise RedisError("ticket was not written")
    return ticket


def redeem(client: ShadowRedis, ticket: str) -> dict[str, object] | None:
    raw = client.call("GETDEL", ticket_key(ticket))
    parsed = parse_ticket(raw, int(time.time() * 1000))
    if parsed is None:
        return None
    record = client.call("GET", issuer_key(str(parsed["request_id"])))
    if not isinstance(record, str):
        return None
    pieces = record.split("|")
    if len(pieces) != 4 or pieces[0] != "v1" or pieces[1] != parsed["grant_id"]:
        return None
    expected = digest(parsed["tenant"], parsed["actor"], parsed["action"], parsed["scope"], parsed["memory"], parsed["version"], parsed["grant_id"])
    if pieces[3] != expected:
        return None
    parsed["proof"] = pieces[2]
    return parsed


def child_getdel() -> int:
    port = int(os.environ["DAY82_REDIS_PORT"])
    if port in {6379, int(os.environ.get("DAY82_PRODUCTION_REDIS_PORT", "6379"))}:
        return 3
    client = ShadowRedis(port, os.environ["DAY82_REDIS_PASSWORD"])
    deleted = client.call("GETDEL", os.environ["DAY82_REDIS_KEY"])
    print("deleted" if isinstance(deleted, str) else "absent")
    return 0 if isinstance(deleted, str) else 2


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--getdel":
        return child_getdel()
    env = load_env(ROOT / ".env")
    production_redis_port = int(env.get("REDIS_PORT", "6379"))
    refused_redis = {6379, production_redis_port}
    postgres_port = choose_port(tuple(range(55520, 55530)), {5432})
    redis_port = choose_port(tuple(range(56382, 56390)), refused_redis)
    before_names = docker_names()
    before_volumes = docker_volumes()
    before = production_snapshot(env)
    admin_password = secrets.token_urlsafe(24)
    authorizer_password = secrets.token_urlsafe(24)
    app_password = secrets.token_urlsafe(18)
    redis_password = secrets.token_urlsafe(24)
    proof = secrets.token_urlsafe(32)
    other_proof = secrets.token_urlsafe(32)
    wrong_proof = secrets.token_urlsafe(32)
    hidden = [
        admin_password, authorizer_password, app_password, redis_password, proof, other_proof, wrong_proof,
        env.get("POSTGRES_PASSWORD", ""), env.get("REDIS_PASSWORD", ""),
    ]
    results: list[dict[str, object]] = []
    error = None
    identity = None
    pool: ConnectionPool | None = None
    admin: psycopg.Connection | None = None

    def record(name: str, passed: bool, detail: object, kind: str, property_name: str) -> None:
        results.append({
            "id": name, "passed": bool(passed), "kind": kind,
            "property": property_name, "detail": detail,
        })

    try:
        ensure_postgres(postgres_port, admin_password)
        ensure_redis(redis_port, redis_password, production_redis_port)
        wait_postgres(postgres_port, admin_password)
        redis = ShadowRedis(redis_port, redis_password)
        wait_redis(redis)
        if redis.call("PING") != "PONG":
            raise RuntimeError("shadow redis ping failed")
        binding = docker("port", REDIS_CONTAINER, "6379").stdout.strip()
        if binding != f"127.0.0.1:{redis_port}":
            raise RuntimeError("shadow redis is not bound to the selected local port")
        admin = connect(admin_password, ADMIN, postgres_port, autocommit=True)
        identity = admin.execute("SELECT system_identifier::text FROM pg_control_system()").fetchone()[0]
        if identity == before["system_identifier"] or admin.info.dbname != DB:
            raise RuntimeError("shadow identity is not independent")
        install(admin, {
            "agent_app": app_password,
            "agent_migrator": secrets.token_urlsafe(18),
            "business_app": secrets.token_urlsafe(18),
        })
        psql(postgres_port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\n\\ir /draft/001_create_authorization_roles.sql\n", {"auth_authorizer_password": authorizer_password, "rotate_authorizer_password": "no"})
        psql(postgres_port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\n\\ir /draft/apply_phase1.sql\n")
        psql(postgres_port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\nSELECT pg_catalog.set_config('auth.memory_policy_basis', 'plan-2.3-dispatch', false);\n\\ir /draft/apply_memory_phase_a.sql\n")
        authorizer = connect(authorizer_password, "agent_authorizer", postgres_port, autocommit=True)
        pool = ConnectionPool(
            f"host=127.0.0.1 port={postgres_port} dbname={DB} user=agent_app password={app_password} connect_timeout=5",
            connection_class=FailClosedConnection, reset=release_authorization_failure,
            min_size=2, max_size=2, timeout=10, open=True,
        )
        claim_a = {"tenant": TA, "actor": UA1, "action": "memory_get", "scope": None, "read": False, "write": False, "memory": A1, "version": None}

        issued = issue_memory(authorizer, "day82-user-a", TA, UA1, "memory_get", None, False, False, proof, A1)
        ticket = publish(redis, "day82-user-a", issued, claim_a, proof)
        redeemed = None if ticket is None else redeem(redis, ticket)
        record(
            "trusted-claim-issued-for-user-a",
            issued.get("outcome") == "issued" and redeemed is not None and redeemed["tenant"] == TA and redeemed["actor"] == UA1 and redeemed["grant_id"] == issued["grant_id"] and status_of(admin, "day82-user-a") == "issued",
            {"outcome": issued.get("outcome"), "tenant": None if redeemed is None else redeemed["tenant"], "actor": None if redeemed is None else redeemed["actor"], "status": status_of(admin, "day82-user-a")},
            "redis-postgresql", "identity",
        )
        forged = issue_memory(authorizer, "day82-user-a", TB, UB1, "memory_get", None, False, False, proof, B1)
        record(
            "forged-tenant-same-request-rejected",
            forged.get("sqlstate") == "23505" and tenant_of(admin, "day82-user-a") == TA and status_of(admin, "day82-user-a") == "issued",
            {"sqlstate": forged.get("sqlstate"), "tenant": tenant_of(admin, "day82-user-a"), "status": status_of(admin, "day82-user-a")},
            "postgresql", "identity",
        )

        app = connect(app_password, "agent_app", postgres_port, autocommit=True)
        try:
            app.execute("SELECT auth.issue_memory_grant(gen_random_uuid(), 'day82-app-issue', %s, %s, 'memory_get', 'memory', NULL, NULL, false, false, NULL, %s, NULL, pg_catalog.clock_timestamp() + interval '1 minute', %s)", (TA, UA1, A1, proof))
            app_issue = "executed"
        except psycopg.Error as exc:
            app_issue = exc.sqlstate or "error"
        try:
            authorizer.execute("SELECT count(*) FROM agent.memory_item")
            authorizer_read = "executed"
        except psycopg.Error as exc:
            authorizer_read = exc.sqlstate or "error"
        app.close()
        record("agent-app-cannot-issue", app_issue == "42501" and status_of(admin, "day82-app-issue") is None, {"sqlstate": app_issue}, "postgresql", "role-isolation")
        record("authorizer-cannot-read-memory", authorizer_read == "42501", {"sqlstate": authorizer_read}, "postgresql", "role-isolation")

        stored = admin.execute("SELECT caller_proof_sha256 FROM auth.authorization_request WHERE request_id = 'day82-user-a'").fetchone()[0]
        record(
            "ledger-stores-proof-digest-only",
            isinstance(stored, str) and stored != proof and len(stored) == 64,
            {"length": None if stored is None else len(stored), "plaintext": stored == proof},
            "postgresql", "bearer",
        )

        first = redeem(redis, ticket) if ticket is not None else None
        record(
            "ticket-replay",
            ticket is not None and first is None and redis.call("GET", ticket_key(ticket)) is None and status_of(admin, "day82-user-a") == "issued",
            {"second_redeem": first is not None, "status": status_of(admin, "day82-user-a")},
            "redis", "ticket",
        )

        expired_issue = issue_memory(authorizer, "day82-expired", TA, UA1, "memory_get", None, False, False, proof, A1)
        expired_ticket = publish(redis, "day82-expired", expired_issue, claim_a, proof, expires_ms=int(time.time() * 1000) - 1000)
        expired_redeem = None if expired_ticket is None else redeem(redis, expired_ticket)
        record(
            "ticket-embedded-expiry-does-not-consume",
            expired_redeem is None and status_of(admin, "day82-expired") == "issued" and redis.call("GET", ticket_key(expired_ticket or "")) is None,
            {"redeemed": expired_redeem is not None, "status": status_of(admin, "day82-expired")},
            "redis-postgresql", "ticket",
        )
        ttl_issue = issue_memory(authorizer, "day82-ttl", TA, UA1, "memory_get", None, False, False, proof, A1)
        ttl_ticket = publish(redis, "day82-ttl", ttl_issue, claim_a, proof)
        if ttl_ticket is not None:
            redis.call("EXPIRE", ticket_key(ttl_ticket), "1")
            time.sleep(1.2)
        record(
            "ticket-redis-ttl-expiry-does-not-consume",
            ttl_ticket is not None and redis.call("GET", ticket_key(ttl_ticket)) is None and status_of(admin, "day82-ttl") == "issued",
            {"status": status_of(admin, "day82-ttl")},
            "redis-postgresql", "ticket",
        )

        race_issue = issue_memory(authorizer, "day82-race", TA, UA1, "memory_get", None, False, False, proof, A1)
        race_ticket = publish(redis, "day82-race", race_issue, claim_a, proof)
        race_box: list[bool] = []

        def race() -> None:
            race_box.append(redeem(redis, race_ticket or "") is not None)

        threads = [threading.Thread(target=race) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        record(
            "concurrent-ticket-redeem",
            race_ticket is not None and race_box.count(True) == 1 and race_box.count(False) == 1 and status_of(admin, "day82-race") == "issued",
            {"winners": race_box.count(True), "status": status_of(admin, "day82-race")},
            "redis-postgresql", "ticket",
        )

        limited = issue_memory(authorizer, "day82-limited", TA, UA1, "memory_get", None, False, False, proof, A1)
        visible: list[str] = []
        context = None
        updated = None
        with memory_transaction(pool, tenant_id=TB, actor_id=UB1, allow_tenant_read=True, allow_tenant_write=True) as connection:
            connection.execute("SELECT auth.consume_grant(%s, %s)", (limited["grant_id"], proof))
            context = connection.execute("SELECT tenant_id::text, actor_id::text, action, memory_id::text FROM auth.current_context()").fetchone()
            visible = [row[0] for row in connection.execute("SELECT id::text FROM agent.memory_item ORDER BY 1").fetchall()]
            updated = connection.execute(
                "UPDATE agent.memory_item SET content = 'hacked', content_sha256 = %s, version = version + 1 WHERE id = %s",
                (UPDATED_SHA, A1),
            ).rowcount
        content = admin.execute("SELECT content FROM agent.memory_item WHERE id = %s", (A1,)).fetchone()[0]
        record(
            "grant-operation-limited-to-claim",
            context == (TA, UA1, "memory_get", A1) and visible == [A1] and updated == 0 and content == "synthetic-a1",
            {"context": context, "rows": visible, "updated": updated, "content": content},
            "postgresql", "grant-scope",
        )
        record(
            "other-tenant-memory-not-visible",
            B1 not in visible and A3 not in visible,
            {"rows": visible},
            "postgresql", "identity",
        )

        wrong = issue_memory(authorizer, "day82-wrong", TA, UA1, "memory_get", None, False, False, proof, A1)
        wrong_state = capture(lambda: _consume(pool, wrong["grant_id"], wrong_proof, TB, UB1))
        wrong_status = status_of(admin, "day82-wrong")
        legal_state = capture(lambda: _consume(pool, wrong["grant_id"], proof, TB, UB1))
        replay_state = capture(lambda: _consume(pool, wrong["grant_id"], proof, TA, UA1))
        record(
            "wrong-proof-does-not-burn",
            wrong_state == "28000" and wrong_status == "issued",
            {"sqlstate": wrong_state, "status_after_wrong_proof": wrong_status},
            "postgresql", "bearer",
        )
        record(
            "grant-replay-after-consume",
            legal_state == "committed" and replay_state == "28000" and status_of(admin, "day82-wrong") == "consumed",
            {"consume": legal_state, "replay": replay_state, "status": status_of(admin, "day82-wrong")},
            "postgresql", "bearer",
        )

        stolen = issue_memory(authorizer, "day82-bearer", TA, UA1, "memory_get", None, False, False, other_proof, A1)
        attacker = connect(app_password, "agent_app", postgres_port)
        try:
            with attacker.transaction():
                attacker.execute("SELECT set_config('app.tenant_id', %s, true)", (TB,))
                attacker.execute("SELECT auth.consume_grant(%s, %s)", (stolen["grant_id"], other_proof))
                stolen_context = attacker.execute("SELECT tenant_id::text, action FROM auth.current_context()").fetchone()
            stolen_result = "committed"
        except psycopg.Error as exc:
            stolen_result = exc.sqlstate or "error"
            stolen_context = None
        attacker.close()
        record(
            "second-connection-bearer-residual",
            stolen_result == "committed" and stolen_context == (TA, "memory_get") and status_of(admin, "day82-bearer") == "consumed",
            {"result": stolen_result, "context": stolen_context, "verdict": "bearer accepted on the other connection"},
            "postgresql", "residual-risk",
        )

        absent_ticket = secrets.token_urlsafe(32)
        failed_issue = issue_memory(authorizer, "day82-bad-proof", TA, UA1, "memory_get", None, False, False, "short", A1)
        published = publish(redis, "day82-bad-proof", failed_issue, claim_a, "short")
        record(
            "issue-failure-writes-no-ticket",
            failed_issue.get("sqlstate") == "22023" and published is None and redis.call("GET", ticket_key(absent_ticket)) is None and status_of(admin, "day82-bad-proof") is None,
            {"sqlstate": failed_issue.get("sqlstate"), "ticket": published is not None},
            "redis-postgresql", "failure-order",
        )
        split = issue_memory(authorizer, "day82-split", TA, UA1, "memory_get", None, False, False, proof, A1)
        split_ticket = publish(redis, "day82-split", split, claim_a, proof)
        split_redeem = None if split_ticket is None else redeem(redis, split_ticket)
        split_conflict = issue_memory(authorizer, "day82-split", TB, UA1, "memory_get", None, False, False, proof, A1)
        record(
            "redis-getdel-does-not-mark-grant-consumed",
            split_redeem is not None and split_conflict.get("sqlstate") == "23505" and status_of(admin, "day82-split") == "issued",
            {"redeemed": split_redeem is not None, "follow_up": split_conflict.get("sqlstate"), "status": status_of(admin, "day82-split")},
            "redis-postgresql", "failure-order",
        )

        crash = issue_memory(authorizer, "day82-crash", TA, UA1, "memory_get", None, False, False, proof, A1)
        crash_ticket = publish(redis, "day82-crash", crash, claim_a, proof)
        child = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--getdel"],
            capture_output=True, text=True,
            env={
                **os.environ,
                "DAY82_REDIS_PORT": str(redis_port),
                "DAY82_REDIS_PASSWORD": redis_password,
                "DAY82_REDIS_KEY": ticket_key(crash_ticket or ""),
                "DAY82_PRODUCTION_REDIS_PORT": str(production_redis_port),
            },
        )
        status_after_exit = status_of(admin, "day82-crash")
        recovered = issue_memory(authorizer, "day82-crash", TA, UA1, "memory_get", None, False, False, proof, A1)
        recovery_ticket = publish(redis, "day82-crash", recovered, claim_a, proof)
        recovery = None if recovery_ticket is None else redeem(redis, recovery_ticket)
        if recovery is not None:
            capture(lambda: _consume(pool, recovery["grant_id"], str(recovery["proof"]), TB, UB1))
        record(
            "process-exit-after-getdel-keeps-issued",
            child.returncode == 0 and child.stdout.strip() == "deleted" and status_after_exit == "issued" and recovered.get("outcome") == "reused" and status_of(admin, "day82-crash") == "consumed",
            {"child": child.returncode, "child_result": child.stdout.strip(), "status_after_exit": status_after_exit, "retry": recovered.get("outcome"), "status": status_of(admin, "day82-crash")},
            "process-redis-postgresql", "recovery",
        )

        write = issue_memory(authorizer, "day82-http-lost", TA, UA1, "memory_update", None, False, False, proof, A3, 1)
        with memory_transaction(pool, tenant_id=TB, actor_id=UB1, allow_tenant_read=True, allow_tenant_write=True) as connection:
            connection.execute("SELECT auth.consume_grant(%s, %s)", (write["grant_id"], proof))
            connection.execute(
                "UPDATE agent.memory_item SET content = 'updated-once', content_sha256 = %s, version = version + 1, updated_by = %s WHERE id = %s",
                (UPDATED_SHA, UA1, A3),
            )
        again = issue_memory(authorizer, "day82-http-lost", TA, UA1, "memory_update", None, False, False, proof, A3, 1)
        version = admin.execute("SELECT version, content FROM agent.memory_item WHERE id = %s", (A3,)).fetchone()
        record(
            "committed-write-reconciles-as-consumed",
            again.get("outcome") == "consumed" and version == (2, "updated-once") and status_of(admin, "day82-http-lost") == "consumed",
            {"retry": again.get("outcome"), "version": None if version is None else version[0], "content": None if version is None else version[1]},
            "postgresql", "unknown-commit",
        )

        rolled = issue_memory(authorizer, "day82-retry", TA, UA1, "memory_update", None, False, False, proof, C1, 1)
        with pool.connection() as connection:
            connection.execute("SELECT set_config('app.tenant_id', %s, true)", (TB,))
            connection.execute("SELECT set_config('app.actor_id', %s, true)", (UB1,))
            connection.execute("SELECT set_config('app.tenant_memory_read', 'on', true)")
            connection.execute("SELECT set_config('app.tenant_memory_write', 'on', true)")
            connection.execute("SELECT auth.consume_grant(%s, %s)", (rolled["grant_id"], proof))
            connection.execute(
                "UPDATE agent.memory_item SET content = 'rolled-back', content_sha256 = %s, version = version + 1, updated_by = %s WHERE id = %s",
                (UPDATED_SHA, UA1, C1),
            )
            connection.rollback()
        reused = issue_memory(authorizer, "day82-retry", TA, UA1, "memory_update", None, False, False, proof, C1, 1)
        with memory_transaction(pool, tenant_id=TA, actor_id=UA1, allow_tenant_read=False, allow_tenant_write=False) as connection:
            connection.execute("SELECT auth.consume_grant(%s, %s)", (reused["grant_id"], proof))
            connection.execute(
                "UPDATE agent.memory_item SET content = 'retried', content_sha256 = %s, version = version + 1, updated_by = %s WHERE id = %s",
                (UPDATED_SHA, UA1, C1),
            )
        retried = admin.execute("SELECT version, content FROM agent.memory_item WHERE id = %s", (C1,)).fetchone()
        record(
            "same-request-retry-after-rollback",
            status_of(admin, "day82-retry") == "consumed" and reused.get("outcome") == "reused" and reused.get("grant_id") == rolled.get("grant_id") and retried == (2, "retried"),
            {"retry": reused.get("outcome"), "version": None if retried is None else retried[0], "content": None if retried is None else retried[1]},
            "postgresql", "recovery",
        )

        held = issue_memory(authorizer, "day82-held", TA, UA1, "memory_get", None, False, False, proof, A1)
        fail_closed = "open"
        try:
            with memory_transaction(pool, tenant_id=TA, actor_id=UA1, allow_tenant_read=False, allow_tenant_write=False) as connection:
                try:
                    with connection.transaction():
                        connection.execute("SELECT auth.consume_grant(%s, %s)", (held["grant_id"], wrong_proof))
                except psycopg.Error:
                    pass
                connection.execute("SELECT 1")
            fail_closed = "committed"
        except AuthorizationTransactionFailed:
            fail_closed = "blocked"
        with pool.connection() as connection:
            next_value = connection.execute("SELECT 1").fetchone()[0]
            next_tenant = connection.execute("SELECT current_setting('app.tenant_id', true)").fetchone()[0]
            next_context = connection.execute("SELECT count(*) FROM auth.current_context()").fetchone()[0]
        record(
            "savepoint-does-not-resume-transaction",
            fail_closed == "blocked" and status_of(admin, "day82-held") == "issued",
            {"exit": fail_closed, "status": status_of(admin, "day82-held")},
            "pool", "fail-closed",
        )
        record(
            "next-checkout-is-clean",
            next_value == 1 and next_tenant in (None, "") and next_context == 0,
            {"select": next_value, "tenant": next_tenant, "context": next_context},
            "pool", "fail-closed",
        )

        life = issue_memory(authorizer, "day82-life", TA, UA1, "memory_get", None, False, False, proof, A1)
        life_reused = issue_memory(authorizer, "day82-life", TA, UA1, "memory_get", None, False, False, proof, A1)
        life_changed = issue_memory(authorizer, "day82-life", TB, UA1, "memory_get", None, False, False, proof, A1)
        life_consume = capture(lambda: _consume(pool, life["grant_id"], proof, TA, UA1))
        life_again = issue_memory(authorizer, "day82-life", TA, UA1, "memory_get", None, False, False, proof, A1)
        revoked = issue_memory(authorizer, "day82-revoked", TA, UA1, "memory_get", None, False, False, proof, A1)
        authorizer.execute("SELECT auth.revoke_unconsumed_grant(%s)", (revoked["grant_id"],))
        revoked_consume = capture(lambda: _consume(pool, revoked["grant_id"], proof, TA, UA1))
        revoked_again = issue_memory(authorizer, "day82-revoked", TA, UA1, "memory_get", None, False, False, proof, A1)
        window = issue_memory(authorizer, "day82-window", TA, UA1, "memory_get", None, False, False, proof, A1)
        admin.execute("UPDATE auth.authorization_request SET created_at = pg_catalog.clock_timestamp() - interval '16 minutes' WHERE request_id = 'day82-window'")
        window_consume = capture(lambda: _consume(pool, window["grant_id"], proof, TA, UA1))
        admin.execute("SET ROLE agent_auth_grant_owner")
        removed = admin.execute("SELECT auth.cleanup_expired_grants()").fetchone()[0]
        admin.execute("RESET ROLE")
        window_again = issue_memory(authorizer, "day82-window", TA, UA1, "memory_get", None, False, False, proof, A1)
        record(
            "day72-lifecycle",
            life.get("outcome") == "issued" and life_reused.get("outcome") == "reused" and life_reused.get("grant_id") == life.get("grant_id")
            and life_changed.get("sqlstate") == "23505" and life_consume == "committed" and life_again.get("outcome") == "consumed"
            and revoked_consume == "28000" and status_of(admin, "day82-revoked") == "revoked" and revoked_again.get("outcome") == "revoked"
            and window_consume == "28000" and status_of(admin, "day82-window") == "terminated" and window_again.get("outcome") == "terminated" and removed >= 1,
            {
                "issued": life.get("outcome"), "reused": life_reused.get("outcome"), "changed": life_changed.get("sqlstate"),
                "consumed": life_again.get("outcome"), "revoked": revoked_again.get("outcome"),
                "terminated": window_again.get("outcome"), "cleanup": removed,
            },
            "postgresql", "lifecycle",
        )

        checkpoint_auth = admin.execute(
            """
            SELECT count(*) FROM pg_policy AS policy
            JOIN pg_class AS relation ON relation.oid = policy.polrelid
            JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
            WHERE namespace.nspname = 'agent'
              AND relation.relname IN ('checkpoints', 'checkpoint_blobs', 'checkpoint_writes', 'thread_run')
              AND (
                    COALESCE(pg_catalog.pg_get_expr(policy.polqual, policy.polrelid), '') LIKE '%auth.current_context%'
                    OR COALESCE(pg_catalog.pg_get_expr(policy.polwithcheck, policy.polrelid), '') LIKE '%auth.current_context%'
              )
            """
        ).fetchone()[0]
        record(
            "phase-b-and-checkpoint-009-absent",
            checkpoint_auth == 0,
            {"checkpoint_policies_using_auth": checkpoint_auth},
            "postgresql", "scope",
        )

        log_settings = admin.execute(
            "SELECT current_setting('log_min_error_statement'), current_setting('log_parameter_max_length'), current_setting('log_statement')"
        ).fetchone()
        capture(lambda: _consume(pool, held["grant_id"], wrong_proof, TB, UB1))
        time.sleep(0.4)
        postgres_logs = subprocess.run(["docker", "logs", "--tail", "300", CONTAINER], capture_output=True, text=True)
        redis_logs = subprocess.run(["docker", "logs", "--tail", "200", REDIS_CONTAINER], capture_output=True, text=True)
        leaked = any(secret and secret in (postgres_logs.stdout or "") + (postgres_logs.stderr or "") + (redis_logs.stdout or "") + (redis_logs.stderr or "") for secret in (proof, other_proof, wrong_proof, redis_password))
        record(
            "logs-omit-proof",
            not leaked and status_of(admin, "day82-held") == "issued",
            {
                "logged": leaked, "log_min_error_statement": log_settings[0],
                "log_parameter_max_length": log_settings[1], "log_statement": log_settings[2],
            },
            "database-log", "bearer",
        )
        authorizer.close()
    except Exception as exc:
        error = " ".join(str(exc).split())
        for secret in hidden:
            if secret:
                error = error.replace(secret, "***")
    finally:
        if pool is not None:
            pool.close()
        if admin is not None:
            admin.close()
    after = production_snapshot(env)
    after_names = docker_names()
    after_volumes = docker_volumes()
    missing_containers = sorted(name for name in PROTECTED_CONTAINERS if name in before_names and name not in after_names)
    missing_volumes = sorted(name for name in PROTECTED_VOLUMES if name in before_volumes and name not in after_volumes)
    record(
        "protected-shadows-remain",
        not missing_containers and not missing_volumes,
        {"missing_containers": missing_containers, "missing_volumes": missing_volumes},
        "host", "scope",
    )
    failed = [item["id"] for item in results if not item["passed"]]
    report = {
        "decision": "B",
        "decision_text": "Java issues the memory ticket and the PostgreSQL grant. Python consumes the grant in the business transaction.",
        "postgres": {
            "container": CONTAINER, "volume": VOLUME, "host_port": postgres_port,
            "database": DB, "system_identifier": identity,
        },
        "redis": {
            "container": REDIS_CONTAINER, "host_port": redis_port,
            "production_port_refused": production_redis_port, "flush": "not executed",
        },
        "phase_b": "not executed",
        "checkpoint_009": "not executed",
        "production_migration": "not executed",
        "not_executed": [
            "java-jwt-filter-and-memory-controller-http",
            "python-x-agent-token-redeem-http",
            "java-python-redis-postgres-process-e2e",
            "live-http-response-socket-drop",
            "production-phase-1",
            "phase-b",
            "checkpoint-009",
        ],
        "results": results,
        "error": error,
        "summary": {
            "executed": len(results),
            "passed": sum(bool(item["passed"]) for item in results),
            "failed": len(failed),
            "failed_ids": failed,
        },
        "production_unchanged": before == after,
        "production_before": before,
        "production_after": after,
        "missing_protected_containers": missing_containers,
        "missing_protected_volumes": missing_volumes,
    }
    text = json.dumps(report, indent=2, default=str)
    for secret in hidden:
        if secret:
            text = text.replace(secret, "***")
    (HERE / "day82_results.json").write_text(text + "\n", encoding="utf-8")
    print(json.dumps({
        "executed": report["summary"]["executed"],
        "passed": report["summary"]["passed"],
        "failed": report["summary"]["failed_ids"],
        "error": error,
        "production_unchanged": report["production_unchanged"],
        "postgres_port": postgres_port,
        "redis_port": redis_port,
    }, ensure_ascii=True))
    return 0 if error is None and report["production_unchanged"] and not failed and not missing_containers and not missing_volumes else 1


def _consume(pool: ConnectionPool, grant_id: str, proof_value: str, tenant: str, actor: str) -> None:
    with memory_transaction(pool, tenant_id=tenant, actor_id=actor, allow_tenant_read=True, allow_tenant_write=True) as connection:
        connection.execute("SELECT auth.consume_grant(%s, %s)", (grant_id, proof_value))


if __name__ == "__main__":
    raise SystemExit(main())
