"""Day80 shadow check for caller-proof binding.

Does not connect to Redis or production. Does not apply phase B or 009.
"""

from __future__ import annotations

import json
import secrets
import socket
import subprocess
import sys
import threading
import time
import uuid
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
CONTAINER = "enterprise-agent-day80-auth-shadow"
VOLUME = "day80_auth_shadow_data"
DB = "day80_auth_shadow"
ADMIN = "day80_admin"
IMAGE = "pgvector/pgvector:0.8.7-pg16"
TA = "11111111-1111-4111-8111-111111111111"
TB = "22222222-2222-4222-8222-222222222222"
UA1 = "33333333-3333-4333-8333-333333333331"
UA2 = "33333333-3333-4333-8333-333333333332"
UB1 = "44444444-4444-4444-8444-444444444441"
TADM = "33333333-3333-4333-8333-333333333333"
SYSTEM = "ffffffff-ffff-4fff-8fff-ffffffffff01"
A1 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"
A3 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa3"
B1 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1"
DUE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11"
FUTURE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa14"
SEED_SHA = "ab" * 32
FORMAL = (
    "agent_auth_owner", "agent_auth_grant_owner", "agent_auth_context_owner",
    "agent_auth_run_owner", "agent_authorizer",
)
PROTECTED = (
    "enterprise-agent_postgres-data", "day72_auth_shadow_data", "day73_auth_migration_data",
    "day74_auth_shadow_data", "day75_auth_shadow_data", "day76_auth_shadow_data",
    "day77_auth_shadow_data", "day78_auth_shadow_data", "day79_auth_shadow_data",
)
PROOF_A = secrets.token_urlsafe(32)
PROOF_B = secrets.token_urlsafe(32)
PROOF_EXPIRE = secrets.token_urlsafe(32)


def choose_port() -> int:
    for port in (55507, 55508, 55509):
        probe = socket.socket()
        probe.settimeout(0.5)
        busy = probe.connect_ex(("127.0.0.1", port)) == 0
        probe.close()
        if not busy:
            return port
    raise RuntimeError("ports 55507-55509 are all in use")


def connect(password: str, user: str, port: int, autocommit: bool = False) -> psycopg.Connection:
    if port == 5432:
        raise RuntimeError("refusing production port")
    return psycopg.connect(host="127.0.0.1", port=port, dbname=DB, user=user, password=password, connect_timeout=5, autocommit=autocommit)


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
            counts[table] = None if present is None or present[0] is None else connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        policies = connection.execute(
            """
            SELECT count(*) FROM pg_policy AS policy
            JOIN pg_class AS relation ON relation.oid = policy.polrelid
            JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
            WHERE namespace.nspname IN ('agent', 'business')
            """
        ).fetchone()[0]
        roles = [row[0] for row in connection.execute("SELECT rolname FROM pg_roles WHERE rolname = ANY(%s) ORDER BY 1", (list(FORMAL),)).fetchall()]
        auth = connection.execute("SELECT to_regnamespace('auth')").fetchone()[0]
        identity = connection.execute("SELECT system_identifier::text FROM pg_control_system()").fetchone()[0]
        return {"system_identifier": identity, "database": "enterprise", "port": 5432, "counts": counts, "policy_count": policies, "formal_roles": roles, "auth": auth}
    finally:
        connection.close()


def ensure_shadow(port: int, password: str) -> None:
    if port == 5432 or DB in {"enterprise", "day71_auth_shadow", "day72_auth_shadow", "day78_auth_shadow", "day79_auth_shadow"}:
        raise RuntimeError("refusing a protected database")
    existing = subprocess.run(["docker", "ps", "-a", "--filter", f"name=^{CONTAINER}$", "--format", "{{.Names}}"], capture_output=True, text=True, check=True)
    if CONTAINER in existing.stdout.split():
        subprocess.run(["docker", "rm", "-f", CONTAINER], check=True, capture_output=True)
    volumes = subprocess.run(["docker", "volume", "ls", "--format", "{{.Name}}"], capture_output=True, text=True, check=True).stdout.split()
    for required in PROTECTED:
        if required not in volumes:
            raise RuntimeError(f"required volume {required} is missing")
    if VOLUME in volumes:
        subprocess.run(["docker", "volume", "rm", VOLUME], check=True, capture_output=True)
    subprocess.run([
        "docker", "run", "-d", "--name", CONTAINER, "-p", f"127.0.0.1:{port}:5432",
        "-e", f"POSTGRES_USER={ADMIN}", "-e", f"POSTGRES_PASSWORD={password}", "-e", f"POSTGRES_DB={DB}",
        "-v", f"{VOLUME}:/var/lib/postgresql/data", IMAGE,
    ], check=True, capture_output=True)


def wait_ready(port: int, password: str) -> None:
    for _ in range(40):
        try:
            connection = connect(password, ADMIN, port, autocommit=True)
            connection.execute("SELECT 1")
            connection.close()
            return
        except psycopg.Error:
            time.sleep(1)
    raise RuntimeError("day80 shadow did not become ready")


def psql(port: int, admin_password: str, script: str, variables: dict[str, str] | None = None) -> None:
    local = HERE / "_day80_driver.sql"
    local.write_text(script, encoding="utf-8")
    try:
        subprocess.run(["docker", "exec", CONTAINER, "mkdir", "-p", "/draft"], check=True, capture_output=True)
        subprocess.run(["docker", "cp", str(HERE) + "/.", f"{CONTAINER}:/draft"], check=True, capture_output=True)
        arguments = ["docker", "exec", "-e", f"PGPASSWORD={admin_password}", CONTAINER, "psql", "-U", ADMIN, "-d", DB, "-v", "ON_ERROR_STOP=1"]
        for key, value in (variables or {}).items():
            arguments.extend(["-v", f"{key}={value}"])
        arguments.extend(["-f", "/draft/_day80_driver.sql"])
        completed = subprocess.run(arguments, capture_output=True, text=True)
        if completed.returncode != 0:
            raise RuntimeError((completed.stderr or completed.stdout).replace(admin_password, "***")[-1500:])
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
        admin.execute(psycopg.sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS").format(psycopg.sql.Identifier(role), psycopg.sql.Literal(password)))
        admin.execute(psycopg.sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(psycopg.sql.Identifier(DB), psycopg.sql.Identifier(role)))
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
        (%s, %s, %s, 'user', 'preference', 'synthetic-due', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, now() - interval '1 hour'),
        (%s, %s, %s, 'user', 'preference', 'synthetic-future', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, now() + interval '2 days')
        """,
        (
            A1, TA, UA1, UA1, SEED_SHA, A3, TA, UA2, UA2, SEED_SHA, B1, TB, UB1, UB1, SEED_SHA,
            DUE, TA, UA1, UA1, SEED_SHA, FUTURE, TA, UA1, UA1, SEED_SHA,
        ),
    )


def issue_memory(connection, request, tenant, actor, action, scope, read, write, proof, memory=None, version=None, expires="pg_catalog.clock_timestamp() + interval '2 minutes'"):
    try:
        row = connection.execute(
            f"""
            SELECT grant_id::text, outcome FROM auth.issue_memory_grant(
                gen_random_uuid(), %s, %s, %s, %s, 'memory', NULL, %s, %s, %s, NULL, %s, %s, {expires}, %s)
            """,
            (request, tenant, actor, action, scope, read, write, memory, version, proof),
        ).fetchone()
        return {"ok": True, "grant_id": row[0], "outcome": row[1]}
    except psycopg.Error as exc:
        return {"ok": False, "sqlstate": exc.sqlstate}


def status_of(admin, request: str) -> str | None:
    row = admin.execute("SELECT status FROM auth.authorization_request WHERE request_id = %s", (request,)).fetchone()
    return None if row is None else row[0]


def context_count(admin) -> int:
    return admin.execute("SELECT count(*) FROM auth.transaction_context").fetchone()[0]


def main() -> int:
    port = choose_port()
    env = load_env(ROOT / ".env")
    before = production_snapshot(env)
    admin_password = secrets.token_urlsafe(24)
    authorizer_password = secrets.token_urlsafe(24)
    app_password = secrets.token_urlsafe(18)
    hidden = [admin_password, authorizer_password, app_password, env.get("POSTGRES_PASSWORD", ""), PROOF_A, PROOF_B, PROOF_EXPIRE]
    ensure_shadow(port, admin_password)
    wait_ready(port, admin_password)
    admin = connect(admin_password, ADMIN, port, autocommit=True)
    identity = admin.execute("SELECT system_identifier::text FROM pg_control_system()").fetchone()[0]
    if identity == before["system_identifier"] or admin.info.dbname != DB:
        raise RuntimeError("shadow identity is not independent")
    results: list[dict[str, object]] = []
    error = None

    def record(name: str, passed: bool, detail: object, kind: str) -> None:
        results.append({"id": name, "passed": bool(passed), "kind": kind, "detail": detail})

    pool: ConnectionPool | None = None
    try:
        install(admin, {"agent_app": app_password, "agent_migrator": secrets.token_urlsafe(18), "business_app": secrets.token_urlsafe(18)})
        psql(port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\n\\ir /draft/001_create_authorization_roles.sql\n", {"auth_authorizer_password": authorizer_password, "rotate_authorizer_password": "no"})
        psql(port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\n\\ir /draft/apply_phase1.sql\n")
        psql(port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\nSELECT pg_catalog.set_config('auth.memory_policy_basis', 'plan-2.3-dispatch', false);\n\\ir /draft/apply_memory_phase_a.sql\n")
        authorizer = connect(authorizer_password, "agent_authorizer", port, autocommit=True)
        pool = ConnectionPool(
            f"host=127.0.0.1 port={port} dbname={DB} user=agent_app password={app_password} connect_timeout=5",
            connection_class=FailClosedConnection, reset=release_authorization_failure,
            min_size=2, max_size=2, timeout=10, open=True,
        )
        issued = issue_memory(authorizer, "day80-a", TA, UA1, "memory_get", None, False, False, PROOF_A, A1)
        other = issue_memory(authorizer, "day80-b", TA, UA2, "memory_get", None, False, False, PROOF_B, A3)
        reused = issue_memory(authorizer, "day80-a", TA, UA1, "memory_get", None, False, False, PROOF_A, A1)
        changed = issue_memory(authorizer, "day80-a", TB, UA1, "memory_get", None, False, False, PROOF_A, A1)
        short_proof = issue_memory(authorizer, "day80-short", TA, UA1, "memory_get", None, False, False, "too-short", A1)
        too_far = issue_memory(authorizer, "day80-far", TA, UA1, "memory_get", None, False, False, PROOF_A, A1, expires="pg_catalog.clock_timestamp() + interval '4 minutes'")
        record("caller-a-issued", issued["ok"] and issued["outcome"] == "issued", issued, "database")
        record("caller-b-issued", other["ok"] and other["outcome"] == "issued", other, "database")
        record("same-request-same-proof-reused", reused["ok"] and reused["outcome"] == "reused" and reused["grant_id"] == issued["grant_id"], reused, "database")
        record("changed-tenant-rejected", changed["ok"] is False and changed["sqlstate"] == "23505" and status_of(admin, "day80-a") == "issued", changed, "database")
        record("short-proof-rejected", short_proof["sqlstate"] == "22023", short_proof, "database")
        record("expiry-over-three-minutes-rejected", too_far["sqlstate"] == "22023", too_far, "database")
        anchor = issue_memory(authorizer, "day80-fields", TA, UA1, "memory_get", None, False, False, PROOF_A, A1)
        field_cases = {
            "tenant": issue_memory(authorizer, "day80-fields", TB, UA1, "memory_get", None, False, False, PROOF_A, A1),
            "actor": issue_memory(authorizer, "day80-fields", TA, UA2, "memory_get", None, False, False, PROOF_A, A1),
            "action": issue_memory(authorizer, "day80-fields", TA, UA1, "memory_list_user", "user", False, False, PROOF_A),
            "resource_id": issue_memory(authorizer, "day80-fields", TA, UA1, "memory_get", None, False, False, PROOF_A, A3),
            "scope": issue_memory(authorizer, "day80-fields", TA, UA1, "memory_get", "user", False, False, PROOF_A, A1),
            "allow_tenant_read": issue_memory(authorizer, "day80-fields", TA, UA1, "memory_get", None, True, False, PROOF_A, A1),
        }
        write_anchor = issue_memory(authorizer, "day80-write-fields", TA, UA1, "memory_update", None, False, False, PROOF_A, A1, 1)
        field_cases["expected_version"] = issue_memory(
            authorizer, "day80-write-fields", TA, UA1, "memory_update", None, False, False, PROOF_A, A1, 2
        )
        field_cases["allow_tenant_write"] = issue_memory(
            authorizer, "day80-write-fields", TA, UA1, "memory_update", None, False, True, PROOF_A, A1, 1
        )
        try:
            authorizer.execute(
                """
                SELECT grant_id::text, outcome FROM auth.issue_memory_grant(
                    gen_random_uuid(), 'day80-fields', %s, %s, 'memory_get', 'document', NULL,
                    NULL, false, false, NULL, %s, NULL,
                    pg_catalog.clock_timestamp() + interval '2 minutes', %s)
                """,
                (TA, UA1, A1, PROOF_A),
            )
            field_cases["resource_type"] = {"ok": True}
        except psycopg.Error as exc:
            field_cases["resource_type"] = {"ok": False, "sqlstate": exc.sqlstate}
        expected_states = {
            "tenant": "23505",
            "actor": "23505",
            "action": "23505",
            "resource_id": "23505",
            "scope": "22023",
            "expected_version": "23505",
            "allow_tenant_read": "23505",
            "allow_tenant_write": "23505",
            "resource_type": "22023",
        }
        record(
            "claim-field-mismatch-keeps-original",
            anchor["outcome"] == "issued"
            and write_anchor["outcome"] == "issued"
            and all(field_cases[name].get("sqlstate") == state for name, state in expected_states.items())
            and status_of(admin, "day80-fields") == "issued"
            and status_of(admin, "day80-write-fields") == "issued",
            {name: item.get("sqlstate") for name, item in field_cases.items()},
            "database",
        )
        stale_proof = issue_memory(authorizer, "day80-stale-expiry", TA, UA1, "memory_get", None, False, False, PROOF_A, A1)
        admin.execute("UPDATE auth.authorization_grant SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE grant_id = %s", (stale_proof["grant_id"],))
        try:
            with pool.connection() as connection:
                connection.execute("SELECT auth.consume_grant(%s, %s)", (stale_proof["grant_id"], PROOF_A))
            stale_expiry = "committed"
        except psycopg.Error as exc:
            stale_expiry = exc.sqlstate
        record("expired-proof-does-not-consume", stale_expiry == "28000" and status_of(admin, "day80-stale-expiry") == "issued", {"result": stale_expiry}, "database")

        with memory_transaction(pool, tenant_id=TB, actor_id=UB1, allow_tenant_read=True, allow_tenant_write=True) as connection:
            connection.execute("SELECT auth.consume_grant(%s, %s)", (issued["grant_id"], PROOF_A))
            ctx = connection.execute("SELECT actor_id::text, tenant_id::text, action FROM auth.current_context()").fetchone()
            visible = [row[0] for row in connection.execute("SELECT id::text FROM agent.memory_item ORDER BY 1").fetchall()]
        record("caller-a-context-ignores-forged-guc", ctx == (UA1, TA, "memory_get") and visible == [A1], {"context": ctx, "rows": visible}, "database")
        record("consumed-status", status_of(admin, "day80-a") == "consumed", {"status": status_of(admin, "day80-a")}, "database")

        with memory_transaction(pool, tenant_id=TA, actor_id=UA1, allow_tenant_read=False, allow_tenant_write=False) as connection:
            connection.execute("SELECT auth.consume_grant(%s, %s)", (other["grant_id"], PROOF_B))
            ctx_b = connection.execute("SELECT actor_id::text, memory_id::text FROM auth.current_context()").fetchone()
            visible_b = [row[0] for row in connection.execute("SELECT id::text FROM agent.memory_item").fetchall()]
        record("caller-b-own-context", ctx_b == (UA2, A3) and visible_b == [A3], {"context": ctx_b, "rows": visible_b}, "database")

        stolen = issue_memory(authorizer, "day80-stolen", TA, UA1, "memory_get", None, False, False, PROOF_A, A1)
        before_contexts = context_count(admin)
        attacks = {}
        for name, proof in (
            ("missing-argument", None),
            ("copied-grant-wrong-proof", PROOF_B),
            ("forged-actor-string", UA2),
            ("null-proof", None),
        ):
            try:
                with memory_transaction(pool, tenant_id=TB, actor_id=UB1, allow_tenant_read=True, allow_tenant_write=True) as connection:
                    if name == "missing-argument":
                        connection.execute("SELECT auth.consume_grant(%s)", (stolen["grant_id"],))
                    else:
                        connection.execute("SELECT auth.consume_grant(%s, %s)", (stolen["grant_id"], proof))
                attacks[name] = "committed"
            except psycopg.Error as exc:
                attacks[name] = exc.sqlstate
            except AuthorizationTransactionFailed as exc:
                attacks[name] = "poison:" + exc.sqlstate
        record(
            "other-caller-cannot-consume",
            attacks["missing-argument"] == "42883"
            and attacks["copied-grant-wrong-proof"] == "28000"
            and attacks["forged-actor-string"] == "28000"
            and attacks["null-proof"] == "28000"
            and status_of(admin, "day80-stolen") == "issued"
            and context_count(admin) == before_contexts,
            attacks,
            "database",
        )

        second = connect(app_password, "agent_app", port)
        try:
            with second.transaction():
                second.execute("SELECT set_config('app.tenant_id', %s, true)", (TB,))
                second.execute("SELECT auth.consume_grant(%s, %s)", (stolen["grant_id"], PROOF_B))
            other_connection = "committed"
        except psycopg.Error as exc:
            other_connection = exc.sqlstate
        second.rollback()
        second.close()
        record("other-connection-wrong-proof", other_connection == "28000" and status_of(admin, "day80-stolen") == "issued", {"sqlstate": other_connection}, "database")

        replay = {"ok": False}
        try:
            with memory_transaction(pool, tenant_id=TA, actor_id=UA1, allow_tenant_read=False, allow_tenant_write=False) as connection:
                connection.execute("SELECT auth.consume_grant(%s, %s)", (issued["grant_id"], PROOF_A))
            replay = {"ok": True}
        except psycopg.Error as exc:
            replay = {"sqlstate": exc.sqlstate}
        except AuthorizationTransactionFailed as exc:
            replay = {"sqlstate": "poison:" + exc.sqlstate}
        record("replay-after-commit", replay.get("sqlstate") == "28000", replay, "database")

        race_grant = issue_memory(authorizer, "day80-race", TA, UA1, "memory_get", None, False, False, PROOF_A, A1)
        box: dict[str, str] = {}

        def race(slot: str) -> None:
            try:
                with pool.connection() as connection:
                    connection.execute("SELECT auth.consume_grant(%s, %s)", (race_grant["grant_id"], PROOF_A))
                box[slot] = "ok"
            except psycopg.Error as exc:
                box[slot] = exc.sqlstate or "error"
            except AuthorizationTransactionFailed as exc:
                box[slot] = "poison:" + exc.sqlstate

        threads = [threading.Thread(target=race, args=(str(index),)) for index in (1, 2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        record(
            "concurrent-same-proof-once",
            sorted(box.values()) in (["28000", "ok"], ["ok", "poison:28000"]) and status_of(admin, "day80-race") == "consumed",
            box,
            "database",
        )

        window = issue_memory(authorizer, "day80-window", TA, UA1, "memory_get", None, False, False, PROOF_A, A1)
        admin.execute("UPDATE auth.authorization_request SET created_at = pg_catalog.clock_timestamp() - interval '16 minutes' WHERE request_id = 'day80-window'")
        try:
            with pool.connection() as connection:
                connection.execute("SELECT auth.consume_grant(%s, %s)", (window["grant_id"], PROOF_A))
            window_state = "committed"
        except psycopg.Error as exc:
            window_state = exc.sqlstate
        except AuthorizationTransactionFailed as exc:
            window_state = "poison:" + exc.sqlstate
        record("retry-window-still-rejects", window_state == "28000" and status_of(admin, "day80-window") == "issued", {"result": window_state}, "database")

        admin.execute("SET ROLE agent_auth_grant_owner")
        removed = admin.execute("SELECT auth.cleanup_expired_grants()").fetchone()[0]
        admin.execute("RESET ROLE")
        record("cleanup-terminates-only-expired-window", status_of(admin, "day80-window") == "terminated" and status_of(admin, "day80-stolen") == "issued" and removed >= 1, {"removed": removed, "stolen": status_of(admin, "day80-stolen")}, "database")

        revoked = issue_memory(authorizer, "day80-revoked", TA, UA1, "memory_get", None, False, False, PROOF_A, A1)
        authorizer.execute("SELECT auth.revoke_unconsumed_grant(%s)", (revoked["grant_id"],))
        try:
            with pool.connection() as connection:
                connection.execute("SELECT auth.consume_grant(%s, %s)", (revoked["grant_id"], PROOF_A))
            revoked_state = "committed"
        except psycopg.Error as exc:
            revoked_state = exc.sqlstate
        except AuthorizationTransactionFailed as exc:
            revoked_state = "poison:" + exc.sqlstate
        record("revoked-proof-rejected", revoked_state == "28000" and status_of(admin, "day80-revoked") == "revoked", {"result": revoked_state}, "database")

        unknown = issue_memory(authorizer, "day80-unknown", TA, UA1, "memory_get", None, False, False, PROOF_A, A1)
        with pool.connection() as connection:
            connection.execute("SELECT auth.consume_grant(%s, %s)", (unknown["grant_id"], PROOF_A))
            connection.rollback()
        record("unknown-rollback-keeps-grant", status_of(admin, "day80-unknown") == "issued", {"status": status_of(admin, "day80-unknown")}, "database")

        try:
            with memory_transaction(pool, tenant_id=TA, actor_id=UA1, allow_tenant_read=False, allow_tenant_write=False) as connection:
                try:
                    with connection.transaction():
                        connection.execute("SELECT auth.consume_grant(%s, %s)", (stolen["grant_id"], PROOF_B))
                except psycopg.Error:
                    pass
                connection.execute("SELECT 1")
            fail_closed = "committed"
        except AuthorizationTransactionFailed:
            fail_closed = "blocked"
        with pool.connection() as connection:
            next_ok = connection.execute("SELECT 1").fetchone()[0]
            settings = connection.execute("SELECT current_setting('app.tenant_id', true)").fetchone()[0]
        record("fail-closed-after-bad-proof", fail_closed == "blocked" and next_ok == 1 and settings in (None, "") and status_of(admin, "day80-stolen") == "issued", {"exit": fail_closed, "next": next_ok}, "pool")

        fresh = issue_memory(authorizer, "day80-update", TA, UA1, "memory_update", None, False, True, PROOF_A, A1, 1)
        with memory_transaction(pool, tenant_id=TB, actor_id=UB1, allow_tenant_read=True, allow_tenant_write=True) as connection:
            connection.execute("SELECT auth.consume_grant(%s, %s)", (fresh["grant_id"], PROOF_A))
            updated = connection.execute(
                "UPDATE agent.memory_item SET content = 'synthetic-updated', content_sha256 = %s, version = version + 1, updated_by = %s WHERE id = %s AND version = 1 AND status = 'active'",
                ("ab" * 32, UA1, A1),
            ).rowcount
        version = admin.execute("SELECT version FROM agent.memory_item WHERE id = %s", (A1,)).fetchone()[0]
        record("regression-update-with-proof", updated == 1 and version == 2, {"rowcount": updated, "version": version}, "database")

        expire = authorizer.execute(
            """
            SELECT grant_id::text FROM auth.issue_expire_grant(
                gen_random_uuid(), 'day80-expire', %s, %s, 10,
                pg_catalog.clock_timestamp() + interval '2 minutes', %s)
            """,
            (TA, SYSTEM, PROOF_EXPIRE),
        ).fetchone()[0]
        try:
            with pool.connection() as connection:
                connection.execute("SELECT auth.consume_expire_grant(%s, %s)", (expire, PROOF_A))
            bad_expire = "committed"
        except psycopg.Error as exc:
            bad_expire = exc.sqlstate
        except AuthorizationTransactionFailed as exc:
            bad_expire = "poison:" + exc.sqlstate
        with memory_transaction(pool, tenant_id=TA, actor_id=SYSTEM, allow_tenant_read=False, allow_tenant_write=False) as connection:
            connection.execute("SELECT auth.consume_expire_grant(%s, %s)", (expire, PROOF_EXPIRE))
            expired_ids = [row[0] for row in connection.execute(
                """
                UPDATE agent.memory_item SET status = 'expired', version = version + 1, updated_at = now(), updated_by = %s
                WHERE status = 'active' AND expires_at IS NOT NULL AND expires_at <= now()
                RETURNING id::text
                """,
                (SYSTEM,),
            ).fetchall()]
        future = admin.execute("SELECT status FROM agent.memory_item WHERE id = %s", (FUTURE,)).fetchone()[0]
        due = admin.execute("SELECT status FROM agent.memory_item WHERE id = %s", (DUE,)).fetchone()[0]
        record("regression-expire-requires-its-proof", bad_expire == "28000" and expired_ids == [DUE] and due == "expired" and future == "active", {"bad": bad_expire, "ids": expired_ids}, "database")
        authorizer.close()
    except Exception as exc:
        error = " ".join(str(exc).split())
        for secret in hidden:
            if secret:
                error = error.replace(secret, "***")
    finally:
        if pool is not None:
            pool.close()
        admin.close()
    after = production_snapshot(env)
    report = {
        "port": port,
        "shadow": {"container": CONTAINER, "volume": VOLUME, "host_port": port, "database": DB, "system_identifier": identity},
        "binding": "issuer-generated caller proof, stored as sha256; grant_id alone is not sufficient",
        "redis": "not connected",
        "phase_b": "not executed",
        "results": results,
        "error": error,
        "summary": {"executed": len(results), "passed": sum(item["passed"] for item in results), "failed": sum(not item["passed"] for item in results)},
        "production_unchanged": before == after,
        "production": {key: before[key] for key in ("system_identifier", "database", "port", "policy_count", "formal_roles", "auth", "counts")},
    }
    text = json.dumps(report, indent=2, default=str)
    for secret in hidden:
        if secret:
            text = text.replace(secret, "***")
    (HERE / "day80_results.json").write_text(text, encoding="utf-8")
    print(text)
    failed = report["summary"]["failed"]
    return 0 if error is None and report["production_unchanged"] and failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
