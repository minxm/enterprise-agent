"""Day76 shadow checks for consume failure, savepoints, and legal writes.

Does not write to production, does not apply phase B, and does not apply 009.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import socket
import subprocess
import time
import uuid
from pathlib import Path

import psycopg

from run_day74 import PRODUCTION_TABLES, load_env, split_sql

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
MIGRATIONS = ROOT / "agent-python" / "migrations"
CONTAINER = "enterprise-agent-day76-auth-shadow"
VOLUME = "day76_auth_shadow_data"
DB = "day76_auth_shadow"
ADMIN = "day76_admin"
IMAGE = "pgvector/pgvector:0.8.7-pg16"
PRODUCTION_PORT = 5432
PRODUCTION_VOLUME = "enterprise-agent_postgres-data"
PRODUCTION_CONTAINER = "enterprise-agent-postgres-1"
TA = "11111111-1111-4111-8111-111111111111"
TB = "22222222-2222-4222-8222-222222222222"
UA1 = "33333333-3333-4333-8333-333333333331"
UA2 = "33333333-3333-4333-8333-333333333332"
UB1 = "44444444-4444-4444-8444-444444444441"
TADM = "33333333-3333-4333-8333-333333333333"
A1 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"
A2 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2"
A3 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa3"
A4 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa4"
A5 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa5"
B1 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1"
B2 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2"
SYSTEM = "ffffffff-ffff-4fff-8fff-ffffffffff01"
SEED_SHA = "ab" * 32
UPDATED = "synthetic-updated-a1"
UPDATED_SHA = hashlib.sha256(UPDATED.encode("utf-8")).hexdigest()
FORMAL = (
    "agent_auth_owner", "agent_auth_grant_owner", "agent_auth_context_owner",
    "agent_auth_run_owner", "agent_authorizer",
)
NOT_EXECUTED = [
    "expire-content-audit-batch",
    "version-mismatch",
    "guc-does-not-expand",
    "multiprocess-cross-tenant",
    "pool-does-not-inherit",
    "memory-rls-dual-then-restrictive",
    "acl-live-connections",
]


def choose_port() -> int:
    for port in (55496, 55497, 55498):
        probe = socket.socket()
        probe.settimeout(0.5)
        busy = probe.connect_ex(("127.0.0.1", port)) == 0
        probe.close()
        if not busy:
            return port
    raise RuntimeError("ports 55496-55498 are all in use")


def connect(password: str, user: str = ADMIN, autocommit: bool = False, port: int = 0) -> psycopg.Connection:
    if port == PRODUCTION_PORT:
        raise RuntimeError("refusing production port")
    return psycopg.connect(host="127.0.0.1", port=port, dbname=DB, user=user, password=password, connect_timeout=5, autocommit=autocommit)


def production_snapshot(env: dict[str, str]) -> dict[str, object]:
    connection = psycopg.connect(
        host=env.get("POSTGRES_HOST", "127.0.0.1"), port=int(env.get("POSTGRES_PORT", "5432")),
        dbname=env["POSTGRES_DB"], user=env["POSTGRES_USER"], password=env["POSTGRES_PASSWORD"],
        connect_timeout=5, autocommit=True,
    )
    if int(connection.info.port) != PRODUCTION_PORT or connection.info.dbname != "enterprise":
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
    if port == PRODUCTION_PORT or DB in {"enterprise", "day71_auth_shadow", "day72_auth_shadow", "day73_auth_migration", "day74_auth_shadow", "day75_auth_shadow"}:
        raise RuntimeError("refusing a protected database name")
    existing = subprocess.run(["docker", "ps", "-a", "--filter", f"name=^{CONTAINER}$", "--format", "{{.Names}}"], capture_output=True, text=True, check=True)
    if CONTAINER in existing.stdout.split():
        inspect = subprocess.run(["docker", "inspect", CONTAINER], capture_output=True, text=True, check=True)
        if PRODUCTION_VOLUME in inspect.stdout or PRODUCTION_CONTAINER in inspect.stdout:
            raise RuntimeError("day76 container inspect mentions production")
        subprocess.run(["docker", "rm", "-f", CONTAINER], check=True, capture_output=True)
    volumes = subprocess.run(["docker", "volume", "ls", "--format", "{{.Name}}"], capture_output=True, text=True, check=True).stdout.split()
    for required in (PRODUCTION_VOLUME, "day71_auth_shadow_data", "day72_auth_shadow_data", "day73_auth_migration_data", "day74_auth_shadow_data", "day75_auth_shadow_data"):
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
            connection = connect(password, autocommit=True, port=port)
            connection.execute("SELECT 1")
            connection.close()
            return
        except psycopg.Error:
            time.sleep(1)
    raise RuntimeError("day76 shadow did not become ready")


def psql(port: int, admin_password: str, script: str, variables: dict[str, str] | None = None) -> None:
    local = HERE / "_day76_driver.sql"
    local.write_text(script, encoding="utf-8")
    try:
        subprocess.run(["docker", "exec", CONTAINER, "mkdir", "-p", "/draft"], check=True, capture_output=True)
        subprocess.run(["docker", "cp", str(HERE) + "/.", f"{CONTAINER}:/draft"], check=True, capture_output=True)
        arguments = ["docker", "exec", "-e", f"PGPASSWORD={admin_password}", CONTAINER, "psql", "-U", ADMIN, "-d", DB, "-v", "ON_ERROR_STOP=1"]
        for key, value in (variables or {}).items():
            arguments.extend(["-v", f"{key}={value}"])
        arguments.extend(["-f", "/draft/_day76_driver.sql"])
        completed = subprocess.run(arguments, capture_output=True, text=True)
        message = (completed.stderr or completed.stdout).replace(admin_password, "***")
        if completed.returncode != 0:
            raise RuntimeError(message[-1500:])
    finally:
        local.unlink(missing_ok=True)


def apply_file(connection: psycopg.Connection, path: Path) -> None:
    for number, statement in enumerate(split_sql(path.read_text(encoding="utf-8")), start=1):
        try:
            connection.execute(statement)
        except psycopg.Error as exc:
            raise RuntimeError(f"{path.name} statement {number} failed: {exc.sqlstate}") from exc


def install_structure(admin: psycopg.Connection, passwords: dict[str, str]) -> None:
    admin.execute("CREATE SCHEMA agent")
    admin.execute("CREATE SCHEMA business")
    admin.execute("CREATE TABLE business.contract (id integer PRIMARY KEY)")
    admin.execute("INSERT INTO business.contract VALUES (1)")
    admin.execute("CREATE SCHEMA auth_proto")
    admin.execute("CREATE TABLE auth_proto.marker (id integer PRIMARY KEY)")
    admin.execute("INSERT INTO auth_proto.marker VALUES (1)")
    admin.execute("CREATE ROLE agent_auth_proto_keep NOLOGIN")
    for role, password in passwords.items():
        admin.execute(psycopg.sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS").format(psycopg.sql.Identifier(role), psycopg.sql.Literal(password)))
        admin.execute(psycopg.sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(psycopg.sql.Identifier(DB), psycopg.sql.Identifier(role)))
    for name in ("004_langgraph_checkpoint.sql", "005_memory.sql", "006_thread_run.sql", "001_knowledge.sql", "007_checkpoint_rls.sql"):
        apply_file(admin, MIGRATIONS / name)
    admin.execute("GRANT USAGE ON SCHEMA agent TO agent_app, agent_migrator")
    admin.execute("GRANT USAGE ON SCHEMA business TO business_app")
    admin.execute("GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA agent TO agent_migrator")
    admin.execute("ALTER SCHEMA agent OWNER TO agent_migrator")


def seed_memory(admin: psycopg.Connection) -> None:
    rows = [
        (A1, TA, UA1, "user", "synthetic-personal-a1"),
        (A2, TA, UA1, "user", "synthetic-personal-a2"),
        (A3, TA, UA2, "user", "synthetic-personal-a3"),
        (A4, TA, None, "tenant", "synthetic-shared-a4"),
        (A5, TA, UA1, "user", "synthetic-personal-a5"),
        (B1, TB, UB1, "user", "synthetic-personal-b1"),
        (B2, TB, None, "tenant", "synthetic-shared-b2"),
    ]
    for memory_id, tenant, user, scope, content in rows:
        admin.execute(
            """
            INSERT INTO agent.memory_item (
                id, tenant_id, user_id, scope, memory_type, content, source, confidence,
                status, created_by, version, metadata, content_sha256
            ) VALUES (%s, %s, %s, %s, 'preference', %s, 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s)
            """,
            (memory_id, tenant, user, scope, content, user or TADM, SEED_SHA),
        )
    admin.execute(
        "INSERT INTO agent.memory_audit (memory_id, tenant_id, actor_id, action, request_id, content_sha256) VALUES (%s, %s, %s, 'create', 'synthetic-seed', %s)",
        (A1, TA, UA1, SEED_SHA),
    )


def issue_memory(connection: psycopg.Connection, request: str, tenant: str, actor: str, action: str, scope: str | None, read: bool, write: bool, memory: str | None = None, version: int | None = None) -> dict[str, object]:
    try:
        row = connection.execute(
            """
            SELECT grant_id::text, outcome FROM auth.issue_memory_grant(
                gen_random_uuid(), %s, %s, %s, %s, 'memory', NULL, %s, %s, %s, NULL, %s, %s,
                pg_catalog.clock_timestamp() + interval '2 minutes')
            """,
            (request, tenant, actor, action, scope, read, write, memory, version),
        ).fetchone()
        return {"ok": True, "grant_id": row[0], "outcome": row[1]}
    except psycopg.Error as exc:
        return {"ok": False, "sqlstate": exc.sqlstate}


def issue_run(connection: psycopg.Connection, request: str, tenant: str, actor: str, thread: str) -> dict[str, object]:
    row = connection.execute(
        """
        SELECT grant_id::text, outcome FROM auth.issue_run_grant(
            gen_random_uuid(), %s, %s, %s, 'knowledge_qa_stream', %s, true,
            pg_catalog.clock_timestamp() + interval '2 minutes')
        """,
        (request, tenant, actor, thread),
    ).fetchone()
    return {"grant_id": row[0], "outcome": row[1]}


def sqlstate(connection: psycopg.Connection, statement: str, params: tuple[object, ...] = ()) -> str | None:
    try:
        with connection.transaction():
            connection.execute(statement, params)
        return None
    except psycopg.Error as exc:
        return exc.sqlstate


def record(results: list[dict[str, object]], name: str, passed: bool, detail: object) -> None:
    results.append({"id": name, "passed": bool(passed), "detail": detail})


def bind_guc(connection: psycopg.Connection, tenant: str, actor: str, read: str, write: str, local: bool) -> None:
    connection.execute("SELECT set_config('app.tenant_id', %s, %s)", (tenant, local))
    connection.execute("SELECT set_config('app.actor_id', %s, %s)", (actor, local))
    connection.execute("SELECT set_config('app.tenant_memory_read', %s, %s)", (read, local))
    connection.execute("SELECT set_config('app.tenant_memory_write', %s, %s)", (write, local))


def visible(connection: psycopg.Connection) -> list[str]:
    rows = connection.execute("SELECT id::text FROM agent.memory_item ORDER BY 1").fetchall()
    names = {
        A1: "memory-A1", A2: "memory-A2", A3: "memory-A3", A4: "memory-A4",
        A5: "memory-A5", B1: "memory-B1", B2: "memory-B2",
    }
    return [names.get(str(row[0]), str(row[0])) for row in rows]


def memory_state(admin: psycopg.Connection, memory_id: str) -> dict[str, object]:
    row = admin.execute(
        "SELECT content, version, status, content_sha256 FROM agent.memory_item WHERE id = %s",
        (memory_id,),
    ).fetchone()
    audits = admin.execute(
        "SELECT action, actor_id::text, content_sha256 FROM agent.memory_audit WHERE memory_id = %s ORDER BY created_at, action",
        (memory_id,),
    ).fetchall()
    return {
        "content": row[0],
        "version": row[1],
        "status": row[2],
        "sha": row[3],
        "audit": [list(item) for item in audits],
    }


def main() -> int:
    port = choose_port()
    env = load_env(ROOT / ".env")
    before = production_snapshot(env)
    admin_password = secrets.token_urlsafe(24)
    authorizer_password = secrets.token_urlsafe(24)
    app_password = secrets.token_urlsafe(18)
    migrator_password = secrets.token_urlsafe(18)
    business_password = secrets.token_urlsafe(18)
    public_password = secrets.token_urlsafe(18)
    hidden = [admin_password, authorizer_password, app_password, migrator_password, business_password, public_password, env.get("POSTGRES_PASSWORD", "")]
    ensure_shadow(port, admin_password)
    wait_ready(port, admin_password)
    admin = connect(admin_password, autocommit=True, port=port)
    identity = admin.execute("SELECT system_identifier::text FROM pg_control_system()").fetchone()[0]
    if identity == before["system_identifier"] or int(admin.info.port) == PRODUCTION_PORT or admin.info.dbname != DB:
        raise RuntimeError("shadow identity matches production or the wrong database")
    report: dict[str, object] = {
        "port": port,
        "shadow": {"container": CONTAINER, "volume": VOLUME, "host_port": port, "database": DB, "system_identifier": identity, "dialed_port": int(admin.info.port)},
        "formal_functions": True,
        "phase_b": "not executed",
        "checkpoint_009": "not executed",
        "redis": "not connected",
        "spring_pool": "not executed",
        "python_pool": "not executed",
        "connection_reuse": "same PostgreSQL connection, not a framework pool",
        "day72_not_executed": NOT_EXECUTED,
        "security_blocker": None,
    }
    error = None
    try:
        install_structure(admin, {"agent_app": app_password, "agent_migrator": migrator_password, "business_app": business_password, "day76_public_probe": public_password})
        seed_memory(admin)
        psql(port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\n\\ir /draft/001_create_authorization_roles.sql\n", {"auth_authorizer_password": authorizer_password, "rotate_authorizer_password": "no"})
        psql(port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\n\\ir /draft/apply_phase1.sql\n")
        psql(port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\nSELECT pg_catalog.set_config('auth.memory_policy_basis', 'plan-2.3-dispatch', false);\n\\ir /draft/apply_memory_phase_a.sql\n")
        authorizer = connect(authorizer_password, user="agent_authorizer", autocommit=True, port=port)
        app = connect(app_password, user="agent_app", port=port)
        business = connect(business_password, user="business_app", port=port)
        public_probe = connect(public_password, user="day76_public_probe", port=port)
        migrator = connect(migrator_password, user="agent_migrator", port=port)
        results: list[dict[str, object]] = []

        get_a1 = issue_memory(authorizer, "day76-get", TA, UA1, "memory_get", None, False, False, A1)
        with app.transaction():
            bind_guc(app, TA, UA1, "off", "off", True)
            app.execute("SELECT auth.consume_grant(%s)", (get_a1["grant_id"],))
            normal_rows = visible(app)
            context_count = app.execute("SELECT count(*) FROM auth.current_context()").fetchone()[0]
        app.commit()
        after_commit_context = app.execute("SELECT count(*) FROM auth.current_context()").fetchone()[0]
        app.rollback()
        stored_context = admin.execute("SELECT count(*) FROM auth.transaction_context WHERE grant_id = %s", (get_a1["grant_id"],)).fetchone()[0]
        admin.execute("SET ROLE agent_auth_context_owner")
        removed = admin.execute("SELECT auth.cleanup_finished_contexts()").fetchone()[0]
        admin.execute("RESET ROLE")
        stored_after_cleanup = admin.execute("SELECT count(*) FROM auth.transaction_context WHERE grant_id = %s", (get_a1["grant_id"],)).fetchone()[0]
        record(results, "normal-consume-only-a1", normal_rows == ["memory-A1"] and context_count == 1 and after_commit_context == 0 and stored_after_cleanup == 0, {"rows": normal_rows, "during": context_count, "after_commit_visible": after_commit_context, "stored_before_cleanup": stored_context, "removed": removed, "stored_after_cleanup": stored_after_cleanup})

        missing = sqlstate(app, "SELECT auth.consume_grant(%s)", (str(uuid.uuid4()),))
        once = issue_memory(authorizer, "day76-once", TA, UA1, "memory_get", None, False, False, A1)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (once["grant_id"],))
        app.commit()
        consumed_again = sqlstate(app, "SELECT auth.consume_grant(%s)", (once["grant_id"],))
        revoked = issue_memory(authorizer, "day76-revoked", TA, UA1, "memory_get", None, False, False, A1)
        authorizer.execute("SELECT auth.revoke_unconsumed_grant(%s)", (revoked["grant_id"],))
        revoked_state = sqlstate(app, "SELECT auth.consume_grant(%s)", (revoked["grant_id"],))
        expired = issue_memory(authorizer, "day76-expired", TA, UA1, "memory_get", None, False, False, A1)
        admin.execute("UPDATE auth.authorization_grant SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE grant_id = %s", (expired["grant_id"],))
        expired_state = sqlstate(app, "SELECT auth.consume_grant(%s)", (expired["grant_id"],))
        run_grant = issue_run(authorizer, "day76-run", TA, UA1, "thread-day76")
        kind_mismatch = sqlstate(app, "SELECT auth.consume_grant(%s)", (run_grant["grant_id"],))
        other_user = issue_memory(authorizer, "day76-other-user", TA, UA2, "memory_get", None, False, False, A3)
        with app.transaction():
            bind_guc(app, TA, UA1, "off", "off", True)
            app.execute("SELECT auth.consume_grant(%s)", (other_user["grant_id"],))
            other_user_rows = visible(app)
            other_user_target = app.execute("SELECT count(*) FROM agent.memory_item WHERE id = %s", (A1,)).fetchone()[0]
            raise psycopg.Rollback()
        other_tenant = issue_memory(authorizer, "day76-other-tenant", TB, UB1, "memory_get", None, False, False, B1)
        with app.transaction():
            bind_guc(app, TA, UA1, "off", "off", True)
            app.execute("SELECT auth.consume_grant(%s)", (other_tenant["grant_id"],))
            other_tenant_rows = visible(app)
            other_tenant_target = app.execute("SELECT count(*) FROM agent.memory_item WHERE id = %s", (A1,)).fetchone()[0]
            raise psycopg.Rollback()
        list_grant = issue_memory(authorizer, "day76-list", TA, UA1, "memory_list_user", "user", False, False)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (list_grant["grant_id"],))
            action_rows = app.execute("UPDATE agent.memory_item SET content = 'nope', content_sha256 = %s, version = version + 1, updated_by = %s WHERE id = %s AND version = 1", (UPDATED_SHA, UA1, A1)).rowcount
            raise psycopg.Rollback()
        record(results, "missing-grant", missing == "28000", {"sqlstate": missing})
        record(results, "consumed-grant", consumed_again == "28000", {"sqlstate": consumed_again})
        record(results, "revoked-grant", revoked_state == "28000", {"sqlstate": revoked_state})
        record(results, "expired-grant", expired_state == "28000", {"sqlstate": expired_state})
        record(results, "run-grant-kind-mismatch", kind_mismatch == "28000", {"sqlstate": kind_mismatch})
        record(results, "other-user-grant-does-not-open-a1", other_user_rows == ["memory-A3"] and other_user_target == 0, {"rows": other_user_rows, "a1": other_user_target, "consume": "succeeded"})
        record(results, "other-tenant-grant-does-not-open-a1", other_tenant_rows == ["memory-B1"] and other_tenant_target == 0, {"rows": other_tenant_rows, "a1": other_tenant_target, "consume": "succeeded"})
        record(results, "list-grant-cannot-update", action_rows == 0, {"rowcount": action_rows})

        admin.execute("SET ROLE agent_auth_context_owner")
        admin.execute("SELECT auth.cleanup_finished_contexts()")
        admin.execute("RESET ROLE")
        contexts_after_failures = admin.execute("SELECT count(*) FROM auth.transaction_context").fetchone()[0]
        record(results, "failed-consumes-left-no-context", contexts_after_failures == 0, {"contexts": contexts_after_failures})

        def safe_get(grant_id: str) -> dict[str, object]:
            try:
                with app.transaction():
                    bind_guc(app, TA, UA1, "off", "off", True)
                    app.execute("SELECT auth.consume_grant(%s)", (grant_id,))
                    return {"completed": True, "rows": visible(app)}
            except psycopg.Error as exc:
                return {"completed": False, "sqlstate": exc.sqlstate, "rows": []}

        bad = str(uuid.uuid4())
        safe = safe_get(bad)
        with app.transaction():
            bind_guc(app, TA, UA1, "off", "off", True)
            try:
                with app.transaction():
                    app.execute("SELECT auth.consume_grant(%s)", (bad,))
            except psycopg.Error as exc:
                savepoint_error = exc.sqlstate
            context_after_savepoint = app.execute("SELECT count(*) FROM auth.current_context()").fetchone()[0]
            guc_after_savepoint = visible(app)
        record(results, "savepoint-error-and-no-context", savepoint_error == "28000" and context_after_savepoint == 0, {"sqlstate": savepoint_error, "context": context_after_savepoint})
        record(results, "savepoint-guc-compatibility-remains", guc_after_savepoint == ["memory-A1", "memory-A2", "memory-A5"], {"rows": guc_after_savepoint})
        record(results, "safe-caller-stops-business", safe["completed"] is False and safe["sqlstate"] == "28000" and safe["rows"] == [], safe)
        downgrade_blocked = not (guc_after_savepoint == ["memory-A1"])
        report["security_blocker"] = {
            "id": "savepoint-rollback-can-continue-with-guc",
            "database_prevents_it": False,
            "unsafe_rows_if_caller_continues": guc_after_savepoint,
            "required_contract": "consume failure must propagate and roll back the whole business transaction",
            "call_chain_passed": False,
            "downgrade_would_return_more_than_memory_get": downgrade_blocked,
        }
        record(results, "unsafe-caller-would-not-be-memory-get", guc_after_savepoint != ["memory-A1"], {"rows": guc_after_savepoint})

        reuse = connect(app_password, user="agent_app", port=port)
        reuse_grant = issue_memory(authorizer, "day76-reuse", TA, UA1, "memory_get", None, False, False, A1)
        with reuse.transaction():
            bind_guc(reuse, TA, UA1, "off", "off", True)
            reuse.execute("SELECT auth.consume_grant(%s)", (reuse_grant["grant_id"],))
            raise psycopg.Rollback()
        rolled_context = reuse.execute("SELECT count(*) FROM auth.current_context()").fetchone()[0]
        rolled_guc = reuse.execute("SELECT current_setting('app.tenant_id', true)").fetchone()[0]
        with reuse.transaction():
            bind_guc(reuse, TB, UB1, "off", "off", True)
            reused_rows = visible(reuse)
            reused_context = reuse.execute("SELECT count(*) FROM auth.current_context()").fetchone()[0]
            raise psycopg.Rollback()
        with reuse.transaction():
            bind_guc(reuse, TA, UA1, "off", "off", False)
        reuse.commit()
        leaked = visible(reuse)
        with reuse.transaction():
            bind_guc(reuse, "", "", "", "", False)
        reuse.commit()
        cleared = visible(reuse)
        reuse.close()
        record(results, "rollback-clears-context-and-local-guc", rolled_context == 0 and rolled_guc in (None, ""), {"context": rolled_context, "guc": rolled_guc})
        record(results, "reused-connection-other-tenant", reused_rows == ["memory-B1"] and reused_context == 0, {"rows": reused_rows, "context": reused_context})
        record(results, "session-guc-survives-commit", leaked == ["memory-A1", "memory-A2", "memory-A5"], {"rows": leaked})
        record(results, "clearing-session-guc-sees-nothing", cleared == [], {"rows": cleared})

        before_write = memory_state(admin, A1)
        before_a2 = memory_state(admin, A2)
        before_a5 = memory_state(admin, A5)
        audit_total_before = admin.execute("SELECT count(*) FROM agent.memory_audit").fetchone()[0]
        update_sql = """
            UPDATE agent.memory_item
            SET content = %s, content_sha256 = %s, expires_at = NULL, version = version + 1,
                updated_at = now(), updated_by = %s
            WHERE id = %s AND version = %s AND status IN ('active', 'archived')
        """
        legal_update = issue_memory(authorizer, "day76-update-ok", TA, UA1, "memory_update", None, False, True, A1, 1)
        try:
            with app.transaction():
                app.execute("SELECT auth.consume_grant(%s)", (legal_update["grant_id"],))
                app.execute(update_sql, (UPDATED, UPDATED_SHA, UA1, A1, 1))
                app.execute(
                    "INSERT INTO agent.memory_audit (memory_id, tenant_id, actor_id, action, request_id, content_sha256) VALUES (%s, %s, %s, 'update', 'day76-update-ok', %s)",
                    (A1, TA, UA1, UPDATED_SHA),
                )
            update_error = None
        except psycopg.Error as exc:
            update_error = exc.sqlstate
        update_state = memory_state(admin, A1)
        record(results, "legal-update", update_error is None and update_state["version"] == 2 and update_state["content"] == UPDATED, {"sqlstate": update_error, "state": update_state})
        record(results, "failed-update-keeps-row-and-audit", update_state == before_write and admin.execute("SELECT count(*) FROM agent.memory_audit").fetchone()[0] == audit_total_before, {"audit_count": audit_total_before})

        mismatch = issue_memory(authorizer, "day76-version-miss", TA, UA1, "memory_update", None, False, True, A1, 9)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (mismatch["grant_id"],))
            mismatch_rows = app.execute(
                "UPDATE agent.memory_item SET content = %s, content_sha256 = %s, version = version + 1, updated_by = %s WHERE id = %s AND version = 9 AND status IN ('active', 'archived')",
                (UPDATED, UPDATED_SHA, UA1, A1),
            ).rowcount
            raise psycopg.Rollback()
        record(results, "version-mismatch-zero-and-rollback", mismatch_rows == 0 and memory_state(admin, A1) == before_write, {"rowcount": mismatch_rows})

        absent = issue_memory(authorizer, "day76-missing-row", TA, UA1, "memory_update", None, False, True, str(uuid.uuid4()), 1)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (absent["grant_id"],))
            absent_rows = app.execute(
                "UPDATE agent.memory_item SET content = %s, content_sha256 = %s, version = version + 1, updated_by = %s WHERE id = %s AND version = 1",
                (UPDATED, UPDATED_SHA, UA1, str(uuid.uuid4())),
            ).rowcount
            raise psycopg.Rollback()
        record(results, "missing-resource-zero", absent_rows == 0, {"rowcount": absent_rows})

        bad_action = issue_memory(authorizer, "day76-bad-action", TA, UA1, "memory_get", None, False, False, A1)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (bad_action["grant_id"],))
            bad_action_rows = app.execute(
                "UPDATE agent.memory_item SET content = %s, content_sha256 = %s, version = version + 1, updated_by = %s WHERE id = %s AND version = 1",
                (UPDATED, UPDATED_SHA, UA1, A1),
            ).rowcount
            raise psycopg.Rollback()
        record(results, "get-action-cannot-update", bad_action_rows == 0 and memory_state(admin, A1) == before_write, {"rowcount": bad_action_rows})

        try:
            with app.transaction():
                grant = issue_memory(authorizer, "day76-bad-content", TA, UA1, "memory_update", None, False, True, A1, 1)
                app.execute("SELECT auth.consume_grant(%s)", (grant["grant_id"],))
                app.execute("UPDATE agent.memory_item SET content = '', content_sha256 = %s, version = version + 1, updated_by = %s WHERE id = %s AND version = 1", (UPDATED_SHA, UA1, A1))
            content_error = None
        except psycopg.Error as exc:
            content_error = exc.sqlstate
        record(results, "business-update-reaches-content-check", content_error == "23514" and memory_state(admin, A1) == before_write, {"sqlstate": content_error, "note": "42501 means the SELECT policy rejected the new version before the table check"})

        archive_grant = issue_memory(authorizer, "day76-archive", TA, UA1, "memory_archive", None, False, True, A2, 1)
        other_archive = None
        tenant_archive = None
        try:
            with app.transaction():
                app.execute("SELECT auth.consume_grant(%s)", (archive_grant["grant_id"],))
                other_archive = app.execute(
                    "UPDATE agent.memory_item SET status = 'archived', version = version + 1, updated_at = now(), updated_by = %s WHERE id = %s AND version = 1 AND status = 'active'",
                    (UA1, A3),
                ).rowcount
                tenant_archive = app.execute(
                    "UPDATE agent.memory_item SET status = 'archived', version = version + 1, updated_at = now(), updated_by = %s WHERE id = %s AND version = 1 AND status = 'active'",
                    (UA1, B1),
                ).rowcount
                app.execute(
                    "UPDATE agent.memory_item SET status = 'archived', version = version + 1, updated_at = now(), updated_by = %s WHERE id = %s AND version = 1 AND status = 'active'",
                    (UA1, A2),
                )
            archive_error = None
        except psycopg.Error as exc:
            archive_error = exc.sqlstate
        record(results, "legal-archive", archive_error is None and memory_state(admin, A2)["status"] == "archived", {"sqlstate": archive_error, "state": memory_state(admin, A2)})
        record(results, "archive-cannot-cross-user-or-tenant", other_archive == 0 and tenant_archive == 0 and memory_state(admin, A2) == before_a2 and memory_state(admin, A3)["status"] == "active" and memory_state(admin, B1)["status"] == "active", {"other": other_archive, "cross_tenant": tenant_archive})

        delete_grant = issue_memory(authorizer, "day76-delete", TA, UA1, "memory_delete", None, False, True, A5, 1)
        outside = None
        try:
            with app.transaction():
                app.execute("SELECT auth.consume_grant(%s)", (delete_grant["grant_id"],))
                outside = app.execute(
                    "UPDATE agent.memory_item SET status = 'deleted', deleted_at = now(), content = '', metadata = '{}'::jsonb, version = version + 1, updated_at = now(), updated_by = %s WHERE id = %s AND version = 1 AND status <> 'deleted'",
                    (UA1, B1),
                ).rowcount
                app.execute(
                    """
                    UPDATE agent.memory_item
                    SET status = 'deleted', deleted_at = now(), content = '', metadata = '{}'::jsonb,
                        version = version + 1, updated_at = now(), updated_by = %s
                    WHERE id = %s AND version = 1 AND status <> 'deleted'
                    """,
                    (UA1, A5),
                )
            delete_error = None
        except psycopg.Error as exc:
            delete_error = exc.sqlstate
        record(results, "legal-delete", delete_error is None and memory_state(admin, A5)["status"] == "deleted", {"sqlstate": delete_error, "state": memory_state(admin, A5)})
        record(results, "delete-cannot-cross-tenant", outside == 0 and memory_state(admin, A5) == before_a5 and memory_state(admin, B1)["status"] == "active", {"outside": outside})
        report["write_blocker"] = {
            "id": "select-policy-rejects-version-increment",
            "sqlstate": "42501",
            "cause": "PostgreSQL applies SELECT policies to the new UPDATE row. The write SELECT branch requires version = expected_version, while the post-image version is expected_version + 1.",
            "legal_update": update_error,
            "legal_archive": archive_error,
            "legal_delete": delete_error,
            "draft_changed": False,
        }
        report["day76_not_executed"] = [
            "reread-after-committed-update",
            "stale-version-after-successful-update",
            "repeat-archive-after-success",
            "reread-after-committed-delete",
            "committed-audit-for-legal-write",
        ]

        record(results, "app-cannot-issue", sqlstate(app, "SELECT auth.issue_memory_grant(gen_random_uuid(), 'app-issue', %s, %s, 'memory_get', 'memory', NULL, NULL, false, false, NULL, %s, NULL, pg_catalog.clock_timestamp() + interval '1 minute')", (TA, UA1, A1)) == "42501", {})
        record(results, "authorizer-cannot-consume", sqlstate(authorizer, "SELECT auth.consume_grant(%s)", (str(uuid.uuid4()),)) == "42501", {})
        record(results, "business-cannot-read-auth", sqlstate(business, "SELECT count(*) FROM auth.authorization_request") == "42501", {})
        record(results, "public-cannot-execute", sqlstate(public_probe, "SELECT auth.current_context()") == "42501", {})
        record(results, "app-cannot-update-audit", sqlstate(app, "UPDATE agent.memory_audit SET action = 'delete'") == "42501", {})
        record(results, "app-cannot-delete-audit", sqlstate(app, "DELETE FROM agent.memory_audit") == "42501", {})
        record(results, "migrator-can-maintain-audit", sqlstate(migrator, "UPDATE agent.memory_audit SET request_id = 'maintainer-touch' WHERE memory_id = %s", (A1,)) is None, {})
        migrator.execute("UPDATE agent.memory_audit SET request_id = 'synthetic-seed' WHERE memory_id = %s AND action = 'create'", (A1,))
        migrator.commit()
        owners = admin.execute("SELECT count(*) FROM pg_roles WHERE rolname = ANY(%s) AND NOT rolcanlogin AND NOT rolsuper AND NOT rolbypassrls AND NOT rolcreaterole", (list(FORMAL[:4]),)).fetchone()[0]
        definers = admin.execute("SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'auth' AND p.prosecdef AND p.proconfig::text LIKE '%search_path=pg_catalog%' AND has_function_privilege('public', p.oid, 'EXECUTE') = false").fetchone()[0]
        record(results, "owners-and-definer-search-path", owners == 4 and definers == 23, {"owners": owners, "definers_without_public": definers})
        report["results"] = results
        report["summary"] = {
            "executed": len(results),
            "passed": sum(1 for item in results if item["passed"]),
            "failed": sum(1 for item in results if not item["passed"]),
            "day72_not_executed": len(NOT_EXECUTED),
            "day76_not_executed": len(report["day76_not_executed"]),
        }
        authorizer.close()
        app.close()
        business.close()
        public_probe.close()
        migrator.close()
    except Exception as exc:
        error = " ".join(str(exc).split())
        for secret in hidden:
            error = error.replace(secret, "***")
        report["error"] = error[-2000:]
    finally:
        admin.close()
    after = production_snapshot(env)
    report["production_unchanged"] = before == after
    report["production"] = {key: before[key] for key in ("system_identifier", "database", "port", "policy_count", "formal_roles", "auth", "counts")}
    text = json.dumps(report, indent=2, default=str)
    for secret in hidden:
        text = text.replace(secret, "***")
    (HERE / "day76_results.json").write_text(text, encoding="utf-8")
    print(text)
    failed = report.get("summary", {}).get("failed", 1) if isinstance(report.get("summary"), dict) else 1
    return 0 if error is None and report["production_unchanged"] and failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
