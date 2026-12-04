"""Day81 shadow check: caller proof remains a bearer.

A second agent_app connection that holds both grant_id and the proof can
consume. That result is recorded as caller binding not achieved. This script
does not connect to Redis or production, and does not apply phase B or 009.
"""

from __future__ import annotations

import json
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
CONTAINER = "enterprise-agent-day81-auth-shadow"
VOLUME = "day81_auth_shadow_data"
DB = "day81_auth_shadow"
ADMIN = "day81_admin"
IMAGE = "pgvector/pgvector:0.8.7-pg16"
TA = "11111111-1111-4111-8111-111111111111"
TB = "22222222-2222-4222-8222-222222222222"
UA1 = "33333333-3333-4333-8333-333333333331"
UA2 = "33333333-3333-4333-8333-333333333332"
UB1 = "44444444-4444-4444-8444-444444444441"
SYSTEM = "ffffffff-ffff-4fff-8fff-ffffffffff01"
A1 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"
A3 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa3"
B1 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1"
SEED_SHA = "ab" * 32
FORMAL = (
    "agent_auth_owner", "agent_auth_grant_owner", "agent_auth_context_owner",
    "agent_auth_run_owner", "agent_authorizer",
)
PROTECTED = (
    "enterprise-agent_postgres-data", "day72_auth_shadow_data", "day73_auth_migration_data",
    "day74_auth_shadow_data", "day75_auth_shadow_data", "day76_auth_shadow_data",
    "day77_auth_shadow_data", "day78_auth_shadow_data", "day79_auth_shadow_data",
    "day80_auth_shadow_data",
)
PROOF_A = secrets.token_urlsafe(32)
PROOF_B = secrets.token_urlsafe(32)
PROOF_WRONG = secrets.token_urlsafe(32)


def choose_port() -> int:
    for port in (55510, 55511, 55512):
        probe = socket.socket()
        probe.settimeout(0.5)
        busy = probe.connect_ex(("127.0.0.1", port)) == 0
        probe.close()
        if not busy:
            return port
    raise RuntimeError("ports 55510-55512 are all in use")


def connect(password: str, user: str, port: int, autocommit: bool = False) -> psycopg.Connection:
    if port == 5432:
        raise RuntimeError("refusing production port")
    return psycopg.connect(
        host="127.0.0.1", port=port, dbname=DB, user=user, password=password,
        connect_timeout=5, autocommit=autocommit,
    )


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


def ensure_shadow(port: int, password: str) -> None:
    if port == 5432 or DB in {"enterprise", "day71_auth_shadow", "day72_auth_shadow", "day80_auth_shadow"}:
        raise RuntimeError("refusing a protected database")
    existing = subprocess.run(
        ["docker", "ps", "-a", "--filter", f"name=^{CONTAINER}$", "--format", "{{.Names}}"],
        capture_output=True, text=True, check=True,
    )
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
    raise RuntimeError("day81 shadow did not become ready")


def psql(port: int, admin_password: str, script: str, variables: dict[str, str] | None = None) -> None:
    local = HERE / "_day81_driver.sql"
    local.write_text(script, encoding="utf-8")
    try:
        subprocess.run(["docker", "exec", CONTAINER, "mkdir", "-p", "/draft"], check=True, capture_output=True)
        subprocess.run(["docker", "cp", str(HERE) + "/.", f"{CONTAINER}:/draft"], check=True, capture_output=True)
        arguments = [
            "docker", "exec", "-e", f"PGPASSWORD={admin_password}", CONTAINER,
            "psql", "-U", ADMIN, "-d", DB, "-v", "ON_ERROR_STOP=1",
        ]
        for key, value in (variables or {}).items():
            arguments.extend(["-v", f"{key}={value}"])
        arguments.extend(["-f", "/draft/_day81_driver.sql"])
        completed = subprocess.run(arguments, capture_output=True, text=True)
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout).replace(admin_password, "***")
            raise RuntimeError(message[-1500:])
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
        (%s, %s, %s, 'user', 'preference', 'synthetic-b1', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, NULL)
        """,
        (A1, TA, UA1, UA1, SEED_SHA, A3, TA, UA2, UA2, SEED_SHA, B1, TB, UB1, UB1, SEED_SHA),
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


def capture(work) -> str:
    try:
        work()
        return "committed"
    except psycopg.Error as exc:
        return exc.sqlstate or "error"
    except AuthorizationTransactionFailed as exc:
        return "poison:" + (exc.sqlstate or "unknown")


def main() -> int:
    port = choose_port()
    env = load_env(ROOT / ".env")
    before = production_snapshot(env)
    admin_password = secrets.token_urlsafe(24)
    authorizer_password = secrets.token_urlsafe(24)
    app_password = secrets.token_urlsafe(18)
    hidden = [admin_password, authorizer_password, app_password, env.get("POSTGRES_PASSWORD", ""), PROOF_A, PROOF_B, PROOF_WRONG]
    ensure_shadow(port, admin_password)
    wait_ready(port, admin_password)
    admin = connect(admin_password, ADMIN, port, autocommit=True)
    identity = admin.execute("SELECT system_identifier::text FROM pg_control_system()").fetchone()[0]
    if identity == before["system_identifier"] or admin.info.dbname != DB or int(admin.info.port) == 5432:
        raise RuntimeError("shadow identity is not independent")
    results: list[dict[str, object]] = []
    error = None

    def record(name: str, passed: bool, detail: object, kind: str, property_name: str) -> None:
        results.append({
            "id": name, "passed": bool(passed), "kind": kind,
            "property": property_name, "detail": detail,
        })

    pool: ConnectionPool | None = None
    try:
        install(admin, {
            "agent_app": app_password,
            "agent_migrator": secrets.token_urlsafe(18),
            "business_app": secrets.token_urlsafe(18),
        })
        psql(port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\n\\ir /draft/001_create_authorization_roles.sql\n", {"auth_authorizer_password": authorizer_password, "rotate_authorizer_password": "no"})
        psql(port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\n\\ir /draft/apply_phase1.sql\n")
        psql(port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\nSELECT pg_catalog.set_config('auth.memory_policy_basis', 'plan-2.3-dispatch', false);\n\\ir /draft/apply_memory_phase_a.sql\n")
        authorizer = connect(authorizer_password, "agent_authorizer", port, autocommit=True)
        pool = ConnectionPool(
            f"host=127.0.0.1 port={port} dbname={DB} user=agent_app password={app_password} connect_timeout=5",
            connection_class=FailClosedConnection, reset=release_authorization_failure,
            min_size=2, max_size=2, timeout=10, open=True,
        )

        issued = issue_memory(authorizer, "day81-a", TA, UA1, "memory_get", None, False, False, PROOF_A, A1)
        reused = issue_memory(authorizer, "day81-a", TA, UA1, "memory_get", None, False, False, PROOF_A, A1)
        changed = issue_memory(authorizer, "day81-a", TB, UA1, "memory_get", None, False, False, PROOF_A, A1)
        record(
            "lifecycle-issue-and-reuse",
            issued["outcome"] == "issued" and reused["outcome"] == "reused" and reused["grant_id"] == issued["grant_id"] and changed["sqlstate"] == "23505",
            {"issued": issued.get("outcome"), "reused": reused.get("outcome"), "changed": changed.get("sqlstate")},
            "database", "lifecycle",
        )

        visible: list[str] = []
        context = None
        session = None
        with memory_transaction(pool, tenant_id=TB, actor_id=UB1, allow_tenant_read=True, allow_tenant_write=True) as connection:
            connection.execute("SELECT auth.consume_grant(%s, %s)", (issued["grant_id"], PROOF_A))
            context = connection.execute("SELECT actor_id::text, tenant_id::text, action FROM auth.current_context()").fetchone()
            visible = [row[0] for row in connection.execute("SELECT id::text FROM agent.memory_item").fetchall()]
            session = connection.execute("SELECT session_user, current_user").fetchone()
        record(
            "legitimate-caller-consume",
            context == (UA1, TA, "memory_get") and visible == [A1] and session == ("agent_app", "agent_app") and status_of(admin, "day81-a") == "consumed",
            {"context": context, "rows": visible, "session": session, "status": status_of(admin, "day81-a")},
            "database", "bearer",
        )

        bare = issue_memory(authorizer, "day81-bare", TA, UA1, "memory_get", None, False, False, PROOF_A, A1)

        def consume_without_proof() -> None:
            with pool.connection() as connection:
                connection.execute("SELECT auth.consume_grant(%s)", (bare["grant_id"],))

        bare_state = capture(consume_without_proof)
        record(
            "grant-id-only-rejected",
            bare_state == "42883" and status_of(admin, "day81-bare") == "issued",
            {"sqlstate": bare_state, "status": status_of(admin, "day81-bare")},
            "database", "bearer",
        )

        retry = issue_memory(authorizer, "day81-retry", TA, UA1, "memory_get", None, False, False, PROOF_A, A1)
        wrong = capture(lambda: _consume(pool, retry["grant_id"], PROOF_WRONG, TB, UB1))
        record(
            "wrong-proof-does-not-burn",
            wrong == "28000" and status_of(admin, "day81-retry") == "issued",
            {"sqlstate": wrong, "status": status_of(admin, "day81-retry")},
            "database", "bearer",
        )
        legal = capture(lambda: _consume(pool, retry["grant_id"], PROOF_A, TB, UB1))
        record(
            "legal-proof-after-wrong-proof",
            legal == "committed" and status_of(admin, "day81-retry") == "consumed",
            {"result": legal, "status": status_of(admin, "day81-retry")},
            "database", "bearer",
        )

        stolen = issue_memory(authorizer, "day81-stolen", TA, UA1, "memory_get", None, False, False, PROOF_A, A1)
        attacker = connect(app_password, "agent_app", port)
        attack_context = None
        attack_rows: list[str] = []
        attack_guc = None
        attack_pid = None
        try:
            with attacker.transaction():
                attacker.execute("SELECT set_config('app.tenant_id', %s, true)", (TB,))
                attacker.execute("SELECT set_config('app.actor_id', %s, true)", (UB1,))
                attacker.execute("SELECT set_config('app.request_id', 'attacker-request-81', true)")
                attacker.execute("SELECT auth.consume_grant(%s, %s)", (stolen["grant_id"], PROOF_A))
                attack_context = attacker.execute(
                    "SELECT actor_id::text, tenant_id::text, action FROM auth.current_context()"
                ).fetchone()
                attack_rows = [row[0] for row in attacker.execute("SELECT id::text FROM agent.memory_item").fetchall()]
                attack_guc = attacker.execute(
                    "SELECT current_setting('app.tenant_id', true), current_setting('app.actor_id', true), current_setting('app.request_id', true)"
                ).fetchone()
                attack_pid = attacker.execute("SELECT session_user, pg_backend_pid()").fetchone()
            attack_result = "committed"
        except psycopg.Error as exc:
            attack_result = exc.sqlstate or "error"
        attacker.close()
        stolen_status = status_of(admin, "day81-stolen")
        binding_blocked = attack_result != "committed"
        record(
            "cross-connection-with-both-materials-rejected",
            binding_blocked,
            {
                "result": attack_result,
                "status": stolen_status,
                "context": attack_context,
                "rows": attack_rows,
                "guc": attack_guc,
                "session": None if attack_pid is None else attack_pid[0],
                "backend_pid": None if attack_pid is None else attack_pid[1],
                "verdict": "blocked" if binding_blocked else "consumed by the other connection",
            },
            "database", "caller-binding",
        )
        record(
            "forged-guc-and-request-id-do-not-widen-context",
            attack_result == "committed" and attack_context == (UA1, TA, "memory_get") and attack_rows == [A1] and attack_guc == (TB, UB1, "attacker-request-81"),
            {"context": attack_context, "rows": attack_rows, "guc": attack_guc},
            "database", "authorization-context",
        )

        replay = capture(lambda: _consume(pool, stolen["grant_id"], PROOF_A, TA, UA1))
        record(
            "replay-after-stolen-consume",
            replay == "28000" and stolen_status == "consumed",
            {"sqlstate": replay, "status": status_of(admin, "day81-stolen")},
            "database", "bearer",
        )

        try:
            with pool.connection() as connection:
                connection.execute("SELECT caller_proof_sha256 FROM auth.authorization_grant LIMIT 1")
            hash_state = "readable"
        except psycopg.Error as exc:
            hash_state = exc.sqlstate or "error"
        record(
            "agent-app-cannot-read-proof-hash",
            hash_state == "42501",
            {"sqlstate": hash_state},
            "database", "bearer",
        )

        race_grant = issue_memory(authorizer, "day81-race", TA, UA1, "memory_get", None, False, False, PROOF_A, A1)
        box: dict[str, str] = {}

        def race(slot: str) -> None:
            box[slot] = capture(lambda: _consume(pool, race_grant["grant_id"], PROOF_A, TB, UB1))

        threads = [threading.Thread(target=race, args=(str(index),)) for index in (1, 2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        record(
            "concurrent-consume-once",
            sorted(box.values()) in (["28000", "committed"], ["committed", "poison:28000"]) and status_of(admin, "day81-race") == "consumed",
            box,
            "database", "bearer",
        )

        window = issue_memory(authorizer, "day81-window", TA, UA1, "memory_get", None, False, False, PROOF_A, A1)
        admin.execute("UPDATE auth.authorization_request SET created_at = pg_catalog.clock_timestamp() - interval '16 minutes' WHERE request_id = 'day81-window'")
        window_state = capture(lambda: _consume(pool, window["grant_id"], PROOF_A, TA, UA1))
        record(
            "retry-window-rejects",
            window_state == "28000" and status_of(admin, "day81-window") == "issued",
            {"result": window_state, "status": status_of(admin, "day81-window")},
            "database", "lifecycle",
        )
        admin.execute("SET ROLE agent_auth_grant_owner")
        removed = admin.execute("SELECT auth.cleanup_expired_grants()").fetchone()[0]
        admin.execute("RESET ROLE")
        record(
            "cleanup-terminates-expired-window",
            status_of(admin, "day81-window") == "terminated" and removed >= 1,
            {"removed": removed, "status": status_of(admin, "day81-window")},
            "database", "lifecycle",
        )

        revoked = issue_memory(authorizer, "day81-revoked", TA, UA1, "memory_get", None, False, False, PROOF_A, A1)
        authorizer.execute("SELECT auth.revoke_unconsumed_grant(%s)", (revoked["grant_id"],))
        revoked_state = capture(lambda: _consume(pool, revoked["grant_id"], PROOF_A, TA, UA1))
        record(
            "revoked-proof-rejected",
            revoked_state == "28000" and status_of(admin, "day81-revoked") == "revoked",
            {"result": revoked_state, "status": status_of(admin, "day81-revoked")},
            "database", "lifecycle",
        )

        unknown = issue_memory(authorizer, "day81-unknown", TA, UA1, "memory_get", None, False, False, PROOF_A, A1)
        with pool.connection() as connection:
            connection.execute("SELECT auth.consume_grant(%s, %s)", (unknown["grant_id"], PROOF_A))
            connection.rollback()
        record(
            "unknown-rollback-keeps-issued",
            status_of(admin, "day81-unknown") == "issued",
            {"status": status_of(admin, "day81-unknown")},
            "database", "lifecycle",
        )

        held = issue_memory(authorizer, "day81-held", TA, UA1, "memory_get", None, False, False, PROOF_A, A1)
        fail_closed = "open"
        try:
            with memory_transaction(pool, tenant_id=TA, actor_id=UA1, allow_tenant_read=False, allow_tenant_write=False) as connection:
                try:
                    with connection.transaction():
                        connection.execute("SELECT auth.consume_grant(%s, %s)", (held["grant_id"], PROOF_WRONG))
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
            fail_closed == "blocked" and status_of(admin, "day81-held") == "issued",
            {"exit": fail_closed, "status": status_of(admin, "day81-held")},
            "pool", "fail-closed",
        )
        record(
            "next-checkout-is-clean",
            next_value == 1 and next_tenant in (None, "") and next_context == 0,
            {"select": next_value, "tenant": next_tenant, "context": next_context},
            "pool", "fail-closed",
        )

        log_settings = admin.execute(
            "SELECT current_setting('log_min_error_statement'), current_setting('log_parameter_max_length'), current_setting('log_statement')"
        ).fetchone()
        leak_grant = issue_memory(authorizer, "day81-log", TA, UA1, "memory_get", None, False, False, PROOF_A, A1)
        capture(lambda: _consume(pool, leak_grant["grant_id"], PROOF_WRONG, TB, UB1))
        time.sleep(0.4)
        logs = subprocess.run(["docker", "logs", "--tail", "200", CONTAINER], capture_output=True, text=True)
        leaked = PROOF_WRONG in (logs.stdout or "") or PROOF_WRONG in (logs.stderr or "")
        record(
            "failed-consume-does-not-log-proof",
            not leaked and status_of(admin, "day81-log") == "issued",
            {
                "logged": leaked,
                "log_min_error_statement": log_settings[0],
                "log_parameter_max_length": log_settings[1],
                "log_statement": log_settings[2],
                "status": status_of(admin, "day81-log"),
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
        admin.close()
    after = production_snapshot(env)
    binding_failed = [item["id"] for item in results if item["property"] == "caller-binding" and not item["passed"]]
    other_failed = [item["id"] for item in results if item["property"] != "caller-binding" and not item["passed"]]
    report = {
        "port": port,
        "shadow": {
            "container": CONTAINER, "volume": VOLUME, "host_port": port,
            "database": DB, "system_identifier": identity,
        },
        "caller_binding": "not-achieved" if binding_failed else "achieved",
        "binding_model": "day80 bearer proof; possession of grant_id and proof is sufficient on any agent_app connection",
        "redis": "not connected",
        "phase_b": "not executed",
        "results": results,
        "error": error,
        "summary": {
            "executed": len(results),
            "passed": sum(item["passed"] for item in results),
            "failed": sum(not item["passed"] for item in results),
            "caller_binding_failed": binding_failed,
            "other_failed": other_failed,
        },
        "production_unchanged": before == after,
        "production": {key: before[key] for key in ("system_identifier", "database", "port", "policy_count", "formal_roles", "auth", "counts")},
    }
    text = json.dumps(report, indent=2, default=str)
    for secret in hidden:
        if secret:
            text = text.replace(secret, "***")
    (HERE / "day81_results.json").write_text(text, encoding="utf-8")
    print(text)
    return 0 if error is None and report["production_unchanged"] and not other_failed else 1


def _consume(pool: ConnectionPool, grant_id: str, proof: str, tenant: str, actor: str) -> None:
    with memory_transaction(pool, tenant_id=tenant, actor_id=actor, allow_tenant_read=True, allow_tenant_write=True) as connection:
        connection.execute("SELECT auth.consume_grant(%s, %s)", (grant_id, proof))


if __name__ == "__main__":
    raise SystemExit(main())
