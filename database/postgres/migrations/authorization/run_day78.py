"""Day78 shadow verification for memory_expire_due.

Runs the production UPDATE statement. Does not change Python or Java.
Does not write to production, does not apply phase B, and does not apply 009.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import socket
import subprocess
import threading
import time
import uuid
from pathlib import Path

import psycopg

from run_day74 import PRODUCTION_TABLES, load_env, split_sql

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
MIGRATIONS = ROOT / "agent-python" / "migrations"
CONTAINER = "enterprise-agent-day78-auth-shadow"
VOLUME = "day78_auth_shadow_data"
DB = "day78_auth_shadow"
ADMIN = "day78_admin"
IMAGE = "pgvector/pgvector:0.8.7-pg16"
PRODUCTION_PORT = 5432
PRODUCTION_VOLUME = "enterprise-agent_postgres-data"
TA = "11111111-1111-4111-8111-111111111111"
TB = "22222222-2222-4222-8222-222222222222"
UA1 = "33333333-3333-4333-8333-333333333331"
UA2 = "33333333-3333-4333-8333-333333333332"
UB1 = "44444444-4444-4444-8444-444444444441"
TADM = "33333333-3333-4333-8333-333333333333"
SYSTEM = "ffffffff-ffff-4fff-8fff-ffffffffff01"
A1 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"
A2 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2"
A3 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa3"
B1 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1"
DUE_USER = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11"
DUE_TENANT = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa12"
DUE_OTHER = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa13"
FUTURE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa14"
ARCHIVED = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa15"
DELETED = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa16"
DUE_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbb11"
DEL = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa17"
MISSING = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa99"
SEED_SHA = "ab" * 32
UPDATED = "synthetic-updated-a1"
UPDATED_SHA = hashlib.sha256(UPDATED.encode("utf-8")).hexdigest()
FORMAL = (
    "agent_auth_owner", "agent_auth_grant_owner", "agent_auth_context_owner",
    "agent_auth_run_owner", "agent_authorizer",
)
BEFORE = {
    "006_add_memory_context_policies.sql": "A868F45876F02C8516A7614ACAF595054D1E6B578E7507A1AD07724043F45188",
}
EXPIRE_SQL = """
update agent.memory_item
set status = 'expired',
    version = version + 1,
    updated_at = now(),
    updated_by = %s
where status = 'active'
  and expires_at is not null
  and expires_at <= now()
returning id::text, content_sha256
"""
NAMES = {
    A1: "memory-A1", A2: "memory-A2", A3: "memory-A3", B1: "memory-B1",
    DUE_USER: "due-user", DUE_TENANT: "due-tenant", DUE_OTHER: "due-other",
    FUTURE: "future", ARCHIVED: "archived", DELETED: "deleted",     DUE_B: "due-b", DEL: "delete-target",
}


def file_sha(name: str) -> str:
    return hashlib.sha256((HERE / name).read_bytes()).hexdigest().upper()


def choose_port() -> int:
    for port in (55501, 55502, 55503):
        probe = socket.socket()
        probe.settimeout(0.5)
        busy = probe.connect_ex(("127.0.0.1", port)) == 0
        probe.close()
        if not busy:
            return port
    raise RuntimeError("ports 55501-55503 are all in use")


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
    protected = {"enterprise", "day71_auth_shadow", "day72_auth_shadow", "day73_auth_migration", "day74_auth_shadow", "day75_auth_shadow", "day76_auth_shadow", "day77_auth_shadow"}
    if port == PRODUCTION_PORT or DB in protected:
        raise RuntimeError("refusing a protected database name")
    existing = subprocess.run(["docker", "ps", "-a", "--filter", f"name=^{CONTAINER}$", "--format", "{{.Names}}"], capture_output=True, text=True, check=True)
    if CONTAINER in existing.stdout.split():
        subprocess.run(["docker", "rm", "-f", CONTAINER], check=True, capture_output=True)
    volumes = subprocess.run(["docker", "volume", "ls", "--format", "{{.Name}}"], capture_output=True, text=True, check=True).stdout.split()
    for required in (PRODUCTION_VOLUME, "day72_auth_shadow_data", "day73_auth_migration_data", "day74_auth_shadow_data", "day75_auth_shadow_data", "day76_auth_shadow_data", "day77_auth_shadow_data"):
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
    raise RuntimeError("day78 shadow did not become ready")


def psql(port: int, admin_password: str, script: str, variables: dict[str, str] | None = None) -> None:
    local = HERE / "_day78_driver.sql"
    local.write_text(script, encoding="utf-8")
    try:
        subprocess.run(["docker", "exec", CONTAINER, "mkdir", "-p", "/draft"], check=True, capture_output=True)
        subprocess.run(["docker", "cp", str(HERE) + "/.", f"{CONTAINER}:/draft"], check=True, capture_output=True)
        arguments = ["docker", "exec", "-e", f"PGPASSWORD={admin_password}", CONTAINER, "psql", "-U", ADMIN, "-d", DB, "-v", "ON_ERROR_STOP=1"]
        for key, value in (variables or {}).items():
            arguments.extend(["-v", f"{key}={value}"])
        arguments.extend(["-f", "/draft/_day78_driver.sql"])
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
    admin.execute(
        """
        INSERT INTO agent.memory_item (
            id, tenant_id, user_id, scope, memory_type, content, source, confidence,
            status, created_by, version, metadata, content_sha256, expires_at, deleted_at
        ) VALUES
        (%s, %s, %s, 'user', 'preference', 'synthetic-due-user', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, now() - interval '1 hour', NULL),
        (%s, %s, NULL, 'tenant', 'preference', 'synthetic-due-tenant', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, now() - interval '1 hour', NULL),
        (%s, %s, %s, 'user', 'preference', 'synthetic-due-other', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, now() - interval '1 hour', NULL),
        (%s, %s, %s, 'user', 'preference', 'synthetic-future', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, now() + interval '2 days', NULL),
        (%s, %s, %s, 'user', 'preference', 'synthetic-archived', 'user_explicit', 1.00, 'archived', %s, 1, '{}'::jsonb, %s, now() - interval '1 hour', NULL),
        (%s, %s, %s, 'user', 'preference', '', 'user_explicit', 1.00, 'deleted', %s, 1, '{}'::jsonb, %s, now() - interval '1 hour', now()),
        (%s, %s, %s, 'user', 'preference', 'synthetic-due-b', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, now() - interval '1 hour', NULL),
        (%s, %s, %s, 'user', 'preference', 'synthetic-personal-a1', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, NULL, NULL),
        (%s, %s, %s, 'user', 'preference', 'synthetic-personal-a2', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, NULL, NULL),
        (%s, %s, %s, 'user', 'preference', 'synthetic-personal-a3', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, NULL, NULL),
        (%s, %s, %s, 'user', 'preference', 'synthetic-personal-b1', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, NULL, NULL),
        (%s, %s, %s, 'user', 'preference', 'synthetic-delete-target', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, NULL, NULL)
        """,
        (
            DUE_USER, TA, UA1, UA1, SEED_SHA,
            DUE_TENANT, TA, TADM, SEED_SHA,
            DUE_OTHER, TA, UA2, UA2, SEED_SHA,
            FUTURE, TA, UA1, UA1, SEED_SHA,
            ARCHIVED, TA, UA1, UA1, SEED_SHA,
            DELETED, TA, UA1, UA1, SEED_SHA,
            DUE_B, TB, UB1, UB1, SEED_SHA,
            A1, TA, UA1, UA1, SEED_SHA,
            A2, TA, UA1, UA1, SEED_SHA,
            A3, TA, UA2, UA2, SEED_SHA,
            B1, TB, UB1, UB1, SEED_SHA,
            DEL, TA, UA1, UA1, SEED_SHA,
        ),
    )


def issue_expire(connection: psycopg.Connection, request: str, tenant: str, batch: int, actor: str = SYSTEM) -> dict[str, object]:
    try:
        row = connection.execute(
            """
            SELECT grant_id::text, outcome FROM auth.issue_expire_grant(
                gen_random_uuid(), %s, %s, %s, %s, pg_catalog.clock_timestamp() + interval '2 minutes')
            """,
            (request, tenant, actor, batch),
        ).fetchone()
        return {"ok": True, "grant_id": row[0], "outcome": row[1]}
    except psycopg.Error as exc:
        return {"ok": False, "sqlstate": exc.sqlstate}


def issue_memory(connection: psycopg.Connection, request: str, tenant: str, actor: str, action: str, scope: str | None, read: bool, write: bool, memory: str | None = None, version: int | None = None) -> str:
    row = connection.execute(
        """
        SELECT grant_id::text FROM auth.issue_memory_grant(
            gen_random_uuid(), %s, %s, %s, %s, 'memory', NULL, %s, %s, %s, NULL, %s, %s,
            pg_catalog.clock_timestamp() + interval '2 minutes')
        """,
        (request, tenant, actor, action, scope, read, write, memory, version),
    ).fetchone()
    return row[0]


def bind_guc(connection: psycopg.Connection, tenant: str, actor: str, read: str, write: str) -> None:
    connection.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
    connection.execute("SELECT set_config('app.actor_id', %s, true)", (actor,))
    connection.execute("SELECT set_config('app.tenant_memory_read', %s, true)", (read,))
    connection.execute("SELECT set_config('app.tenant_memory_write', %s, true)", (write,))


def visible(connection: psycopg.Connection) -> list[str]:
    rows = connection.execute("SELECT id::text FROM agent.memory_item ORDER BY 1").fetchall()
    return [NAMES.get(str(row[0]), str(row[0])) for row in rows]


def memory_row(admin: psycopg.Connection, memory_id: str) -> dict[str, object]:
    row = admin.execute(
        "SELECT content, version, status, content_sha256, tenant_id::text, expires_at IS NOT NULL FROM agent.memory_item WHERE id = %s",
        (memory_id,),
    ).fetchone()
    return {"content": row[0], "version": row[1], "status": row[2], "sha": row[3], "tenant_id": row[4], "has_expiry": row[5]}


def main() -> int:
    port = choose_port()
    env = load_env(ROOT / ".env")
    before = production_snapshot(env)
    admin_password = secrets.token_urlsafe(24)
    authorizer_password = secrets.token_urlsafe(24)
    app_password = secrets.token_urlsafe(18)
    business_password = secrets.token_urlsafe(18)
    hidden = [admin_password, authorizer_password, app_password, business_password, env.get("POSTGRES_PASSWORD", "")]
    ensure_shadow(port, admin_password)
    wait_ready(port, admin_password)
    admin = connect(admin_password, autocommit=True, port=port)
    identity = admin.execute("SELECT system_identifier::text FROM pg_control_system()").fetchone()[0]
    if identity == before["system_identifier"] or int(admin.info.port) == PRODUCTION_PORT or admin.info.dbname != DB:
        raise RuntimeError("shadow identity matches production or the wrong database")
    report: dict[str, object] = {
        "port": port,
        "shadow": {"container": CONTAINER, "volume": VOLUME, "host_port": port, "database": DB, "system_identifier": identity, "dialed_port": int(admin.info.port)},
        "call_chain": {
            "production_python": "MemoryService.expire_due sets transaction-local GUC and runs one UPDATE. It does not consume an expire grant and does not call claim_expire_slot. No HTTP route calls it.",
            "formal_grant": "agent_authorizer issues expire grant for maintenance_actor and one tenant. agent_app consumes it with consume_expire_grant. The same UPDATE then runs.",
            "role": "agent_app",
        },
        "hashes_before": BEFORE,
        "hashes_after": {"006_add_memory_context_policies.sql": file_sha("006_add_memory_context_policies.sql")},
        "phase_b": "not executed",
        "checkpoint_009": "not executed",
        "redis": "not connected",
        "python_service_not_modified": True,
    }
    results: list[dict[str, object]] = []
    error = None

    def record(name: str, passed: bool, detail: object, fatal: bool = False) -> None:
        results.append({"id": name, "passed": bool(passed), "detail": detail})
        if fatal and not passed:
            raise RuntimeError(f"stopped after {name}")

    try:
        install_structure(admin, {"agent_app": app_password, "agent_migrator": secrets.token_urlsafe(18), "business_app": business_password})
        seed_memory(admin)
        psql(port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\n\\ir /draft/001_create_authorization_roles.sql\n", {"auth_authorizer_password": authorizer_password, "rotate_authorizer_password": "no"})
        psql(port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\n\\ir /draft/apply_phase1.sql\n")
        psql(port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\nSELECT pg_catalog.set_config('auth.memory_policy_basis', 'plan-2.3-dispatch', false);\n\\ir /draft/apply_memory_phase_a.sql\n")
        authorizer = connect(authorizer_password, user="agent_authorizer", autocommit=True, port=port)
        app = connect(app_password, user="agent_app", port=port)
        kept = {name: memory_row(admin, memory_id) for name, memory_id in {
            "future": FUTURE, "archived": ARCHIVED, "deleted": DELETED, "due_b": DUE_B, "due_other": DUE_OTHER,
        }.items()}

        with app.transaction():
            bind_guc(app, TA, UA1, "off", "off")
            guc_ids = [row[0] for row in app.execute(EXPIRE_SQL, (UA1,)).fetchall()]
            raise psycopg.Rollback()
        record("guc-path-expires-only-own-user-rows", guc_ids == [DUE_USER] and memory_row(admin, DUE_USER)["status"] == "active" and memory_row(admin, DUE_OTHER)["status"] == "active" and memory_row(admin, DUE_TENANT)["status"] == "active", {"ids": guc_ids}, fatal=True)

        get_grant = issue_memory(authorizer, "day78-get", TA, UA1, "memory_get", None, False, False, DUE_USER)
        with app.transaction():
            bind_guc(app, TB, UB1, "on", "on")
            app.execute("SELECT auth.consume_grant(%s)", (get_grant,))
            forged = visible(app)
            get_expire = app.execute(EXPIRE_SQL, (UA1,)).fetchall()
            raise psycopg.Rollback()
        record("get-and-forged-guc-cannot-expire", forged == ["due-user"] and get_expire == [] and memory_row(admin, DUE_USER)["status"] == "active", {"rows": forged, "expired": len(get_expire)}, fatal=True)

        list_user = issue_memory(authorizer, "day78-list-user", TA, UA1, "memory_list_user", "user", False, False)
        with app.transaction():
            bind_guc(app, TB, UB1, "on", "on")
            app.execute("SELECT auth.consume_grant(%s)", (list_user,))
            list_rows = visible(app)
            raise psycopg.Rollback()
        record("list-user-no-tenant-b", "due-b" not in list_rows and "memory-B1" not in list_rows and "memory-A3" not in list_rows and "due-user" in list_rows, {"rows": list_rows}, fatal=True)

        list_tenant = issue_memory(authorizer, "day78-list-tenant", TA, TADM, "memory_list_tenant", "tenant", True, False)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (list_tenant,))
            tenant_rows = visible(app)
            raise psycopg.Rollback()
        record("list-tenant-only-shared", tenant_rows == ["due-tenant"], {"rows": tenant_rows}, fatal=True)

        list_visible = issue_memory(authorizer, "day78-list-visible", TA, UA1, "memory_list_visible", None, True, False)
        with app.transaction():
            bind_guc(app, TB, UB1, "on", "on")
            app.execute("SELECT auth.consume_grant(%s)", (list_visible,))
            visible_rows = visible(app)
            raise psycopg.Rollback()
        record("list-visible-no-tenant-b", "due-b" not in visible_rows and "memory-B1" not in visible_rows and "due-tenant" in visible_rows and "due-user" in visible_rows, {"rows": visible_rows}, fatal=True)

        update_grant = issue_memory(authorizer, "day78-update-cannot-expire", TA, UA1, "memory_update", None, False, True, DUE_USER, 1)
        try:
            with app.transaction():
                app.execute("SELECT auth.consume_grant(%s)", (update_grant,))
                app.execute(EXPIRE_SQL, (UA1,))
            update_error = None
        except psycopg.Error as exc:
            update_error = exc.sqlstate
        record("update-grant-cannot-expire", update_error == "42501" and memory_row(admin, DUE_USER)["status"] == "active", {"sqlstate": update_error}, fatal=True)

        forged_issue = issue_expire(authorizer, "day78-forged-actor", TA, 1, UA1)
        record("ordinary-actor-cannot-issue-expire", forged_issue["ok"] is False and forged_issue["sqlstate"] == "22023", forged_issue, fatal=True)

        expired = issue_expire(authorizer, "day78-expired-grant", TA, 10)
        admin.execute("UPDATE auth.expire_grant SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE grant_id = %s", (expired["grant_id"],))
        try:
            with app.transaction():
                app.execute("SELECT auth.consume_expire_grant(%s)", (expired["grant_id"],))
            expired_error = None
        except psycopg.Error as exc:
            expired_error = exc.sqlstate
        record("expired-expire-grant", expired_error == "28000", {"sqlstate": expired_error})

        revoked = issue_expire(authorizer, "day78-revoked-grant", TA, 10)
        authorizer.execute("SELECT auth.revoke_unconsumed_grant(%s)", (revoked["grant_id"],))
        try:
            with app.transaction():
                app.execute("SELECT auth.consume_expire_grant(%s)", (revoked["grant_id"],))
            revoked_error = None
        except psycopg.Error as exc:
            revoked_error = exc.sqlstate
        record("revoked-expire-grant", revoked_error == "28000", {"sqlstate": revoked_error})

        wrong_kind = issue_expire(authorizer, "day78-wrong-kind", TA, 10)
        try:
            with app.transaction():
                app.execute("SELECT auth.consume_grant(%s)", (wrong_kind["grant_id"],))
            kind_error = None
        except psycopg.Error as exc:
            kind_error = exc.sqlstate
        record("memory-consume-rejects-expire-grant", kind_error == "28000", {"sqlstate": kind_error})

        preview = issue_expire(authorizer, "day78-preview", TA, 10)
        with app.transaction():
            app.execute("SELECT auth.consume_expire_grant(%s)", (preview["grant_id"],))
            forced = app.execute(
                "UPDATE agent.memory_item SET status = 'expired', version = version + 1, updated_at = now(), updated_by = %s WHERE id = %s",
                (SYSTEM, FUTURE),
            ).rowcount
            raise psycopg.Rollback()
        record("cannot-force-future-row", forced == 0 and memory_row(admin, FUTURE) == kept["future"], {"rowcount": forced}, fatal=True)

        hijack = issue_expire(authorizer, "day78-hijack", TA, 10)
        try:
            with app.transaction():
                app.execute("SELECT auth.consume_expire_grant(%s)", (hijack["grant_id"],))
                app.execute(
                    "UPDATE agent.memory_item SET status = 'expired', content = 'hijack', content_sha256 = %s, version = version + 1, updated_at = now(), updated_by = %s WHERE id = %s AND status = 'active'",
                    (hashlib.sha256(b"hijack").hexdigest(), SYSTEM, DUE_USER),
                )
            hijack_error = None
        except psycopg.Error as exc:
            hijack_error = exc.sqlstate
        record("expire-cannot-rewrite-content", hijack_error == "42501" and memory_row(admin, DUE_USER)["content"] == "synthetic-due-user" and memory_row(admin, DUE_USER)["status"] == "active", {"sqlstate": hijack_error}, fatal=True)

        forged_actor = issue_expire(authorizer, "day78-forged-updated-by", TA, 10)
        try:
            with app.transaction():
                app.execute("SELECT auth.consume_expire_grant(%s)", (forged_actor["grant_id"],))
                app.execute(
                    "UPDATE agent.memory_item SET status = 'expired', version = version + 1, updated_at = now(), updated_by = %s WHERE id = %s AND status = 'active'",
                    (UA1, DUE_USER),
                )
            forged_actor_error = None
        except psycopg.Error as exc:
            forged_actor_error = exc.sqlstate
        record("expire-cannot-forge-updated-by", forged_actor_error == "42501" and memory_row(admin, DUE_USER)["status"] == "active", {"sqlstate": forged_actor_error}, fatal=True)

        absent = issue_expire(authorizer, "day78-missing", TA, 10)
        with app.transaction():
            app.execute("SELECT auth.consume_expire_grant(%s)", (absent["grant_id"],))
            missing_rows = app.execute(
                "UPDATE agent.memory_item SET status = 'expired', version = version + 1, updated_at = now(), updated_by = %s WHERE id = %s",
                (SYSTEM, MISSING),
            ).rowcount
            raise psycopg.Rollback()
        record("missing-resource-changes-nothing", missing_rows == 0 and memory_row(admin, DUE_USER)["status"] == "active" and memory_row(admin, DUE_B)["status"] == "active", {"rowcount": missing_rows}, fatal=True)

        rejected_batch = issue_expire(authorizer, "day78-batch-0", TA, 0)
        record("batch-zero-rejected", rejected_batch["ok"] is False and rejected_batch["sqlstate"] == "22023", rejected_batch)

        limited = issue_expire(authorizer, "day78-batch-1", TA, 1)
        try:
            with app.transaction():
                app.execute("SELECT auth.consume_expire_grant(%s)", (limited["grant_id"],))
                app.execute(EXPIRE_SQL, (SYSTEM,))
            batch_error = None
        except psycopg.Error as exc:
            batch_error = exc.sqlstate
        still_active = all(memory_row(admin, memory_id)["status"] == "active" and memory_row(admin, memory_id)["version"] == 1 for memory_id in (DUE_USER, DUE_TENANT, DUE_OTHER, DUE_B))
        record("batch-limit-rolls-back-whole-statement", batch_error == "42501" and still_active, {"sqlstate": batch_error}, fatal=True)

        before_formal = {memory_id: memory_row(admin, memory_id) for memory_id in (DUE_USER, DUE_TENANT, DUE_OTHER, FUTURE, ARCHIVED, DELETED, DUE_B)}
        rolled = issue_expire(authorizer, "day78-expire-rollback", TA, 10)
        with app.transaction():
            app.execute("SELECT auth.consume_expire_grant(%s)", (rolled["grant_id"],))
            rolled_ids = [row[0] for row in app.execute(EXPIRE_SQL, (SYSTEM,)).fetchall()]
            for memory_id, digest in ((row, SEED_SHA) for row in rolled_ids):
                app.execute(
                    "INSERT INTO agent.memory_audit (memory_id, tenant_id, actor_id, action, request_id, content_sha256) VALUES (%s, %s, %s, 'expire', 'day78-expire-rollback', %s)",
                    (memory_id, TA if memory_id != DUE_B else TB, SYSTEM, digest),
                )
            raise psycopg.Rollback()
        record("expire-rollback-restores-rows-and-audit", [memory_row(admin, memory_id) for memory_id in before_formal] == list(before_formal.values()) and admin.execute("SELECT count(*) FROM agent.memory_audit").fetchone()[0] == 0, {"ids": rolled_ids}, fatal=True)

        first = connect(app_password, user="agent_app", port=port)
        second = connect(app_password, user="agent_app", port=port)
        first_grant = issue_expire(authorizer, "day78-legal", TA, 10)
        second_grant = issue_expire(authorizer, "day78-second", TA, 10)
        first.execute("SELECT auth.consume_expire_grant(%s)", (first_grant["grant_id"],))
        second.execute("SELECT auth.consume_expire_grant(%s)", (second_grant["grant_id"],))
        legal_rows = first.execute(EXPIRE_SQL, (SYSTEM,)).fetchall()
        legal_ids = sorted(row[0] for row in legal_rows)
        box: dict[str, object] = {}

        def second_expire() -> None:
            try:
                second.execute("SET lock_timeout = '3s'")
                rows = second.execute(EXPIRE_SQL, (SYSTEM,)).fetchall()
                box["ids"] = [row[0] for row in rows]
                box["error"] = None
            except psycopg.Error as exc:
                box["error"] = exc.sqlstate

        worker = threading.Thread(target=second_expire)
        worker.start()
        time.sleep(0.4)
        for memory_id, digest in legal_rows:
            first.execute(
                "INSERT INTO agent.memory_audit (memory_id, tenant_id, actor_id, action, request_id, content_sha256) VALUES (%s, %s, %s, 'expire', 'day78-legal', %s)",
                (memory_id, TA, SYSTEM, digest),
            )
        first.commit()
        worker.join(timeout=8)
        second.rollback()
        expected_ids = sorted([DUE_USER, DUE_TENANT, DUE_OTHER])
        legal_ok = legal_ids == expected_ids
        for memory_id in expected_ids:
            row = memory_row(admin, memory_id)
            legal_ok = legal_ok and row["status"] == "expired" and row["version"] == 2 and row["content"].startswith("synthetic-due") and row["sha"] == SEED_SHA
        unchanged = memory_row(admin, FUTURE) == kept["future"] and memory_row(admin, ARCHIVED)["status"] == "archived" and memory_row(admin, DELETED)["status"] == "deleted" and memory_row(admin, DUE_B)["status"] == "active"
        record("legal-expire", legal_ok and unchanged and box.get("ids") == [], {"ids": legal_ids, "second": box, "unchanged": unchanged}, fatal=True)
        audits = admin.execute("SELECT memory_id::text, actor_id::text, action, content_sha256 FROM agent.memory_audit ORDER BY memory_id::text").fetchall()
        record("expire-audit", sorted(tuple(row) for row in audits) == sorted((memory_id, SYSTEM, "expire", SEED_SHA) for memory_id in expected_ids), {"audits": [list(row) for row in audits]}, fatal=True)
        applied = admin.execute("SELECT applied FROM auth.transaction_context WHERE grant_id = %s", (first_grant["grant_id"],)).fetchone()[0]
        record("batch-counter-matches-rows", applied == 3, {"applied": applied})

        stale_update = issue_memory(authorizer, "day78-stale-update", TA, SYSTEM, "memory_update", None, False, True, DUE_USER, 1)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (stale_update,))
            stale_rows = app.execute(
                "UPDATE agent.memory_item SET content = 'stale', content_sha256 = %s, version = version + 1, updated_by = %s WHERE id = %s AND version = 2",
                (UPDATED_SHA, SYSTEM, DUE_USER),
            ).rowcount
            raise psycopg.Rollback()
        record("expired-row-update-affects-zero", stale_rows == 0 and memory_row(admin, DUE_USER)["content"] == "synthetic-due-user", {"rowcount": stale_rows})

        archive_expired = issue_memory(authorizer, "day78-archive-expired", TA, UA1, "memory_archive", None, False, True, DUE_USER, 2)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (archive_expired,))
            archive_rows = app.execute(
                "UPDATE agent.memory_item SET status = 'archived', version = version + 1, updated_by = %s WHERE id = %s AND version = 2",
                (UA1, DUE_USER),
            ).rowcount
            raise psycopg.Rollback()
        record("expired-row-archive-affects-zero", archive_rows == 0 and memory_row(admin, DUE_USER)["status"] == "expired", {"rowcount": archive_rows})

        update_a1 = issue_memory(authorizer, "day78-update-a1", TA, UA1, "memory_update", None, False, True, A1, 1)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (update_a1,))
            updated = app.execute(
                "UPDATE agent.memory_item SET content = %s, content_sha256 = %s, version = version + 1, updated_at = now(), updated_by = %s WHERE id = %s AND version = 1 AND status = 'active'",
                (UPDATED, UPDATED_SHA, UA1, A1),
            ).rowcount
            app.execute(
                "INSERT INTO agent.memory_audit (memory_id, tenant_id, actor_id, action, request_id, content_sha256) VALUES (%s, %s, %s, 'update', 'day78-update', %s)",
                (A1, TA, UA1, UPDATED_SHA),
            )
        record("regression-update", updated == 1 and memory_row(admin, A1)["version"] == 2 and memory_row(admin, A1)["content"] == UPDATED, {"rowcount": updated}, fatal=True)

        stale = issue_memory(authorizer, "day78-stale-a1", TA, UA1, "memory_update", None, False, True, A1, 1)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (stale,))
            stale_a1 = app.execute(
                "UPDATE agent.memory_item SET content = 'nope', content_sha256 = %s, version = version + 1, updated_by = %s WHERE id = %s AND version = 2 AND status = 'active'",
                (UPDATED_SHA, UA1, A1),
            ).rowcount
            raise psycopg.Rollback()
        record("regression-old-version-zero", stale_a1 == 0 and memory_row(admin, A1)["version"] == 2, {"rowcount": stale_a1}, fatal=True)

        archive_a2 = issue_memory(authorizer, "day78-archive-a2", TA, UA1, "memory_archive", None, False, True, A2, 1)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (archive_a2,))
            archived = app.execute(
                "UPDATE agent.memory_item SET status = 'archived', version = version + 1, updated_at = now(), updated_by = %s WHERE id = %s AND version = 1 AND status = 'active'",
                (UA1, A2),
            ).rowcount
        record("regression-archive", archived == 1 and memory_row(admin, A2)["status"] == "archived" and memory_row(admin, A2)["version"] == 2, {"rowcount": archived}, fatal=True)

        delete_target = issue_memory(authorizer, "day78-delete-target", TA, UA1, "memory_delete", None, False, True, DEL, 1)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (delete_target,))
            deleted = app.execute(
                """
                UPDATE agent.memory_item
                SET status = 'deleted', deleted_at = now(), content = '', metadata = '{}'::jsonb,
                    version = version + 1, updated_at = now(), updated_by = %s
                WHERE id = %s AND version = 1 AND status <> 'deleted'
                """,
                (UA1, DEL),
            ).rowcount
            app.execute(
                "INSERT INTO agent.memory_audit (memory_id, tenant_id, actor_id, action, request_id, content_sha256) VALUES (%s, %s, %s, 'delete', 'day78-delete', %s)",
                (DEL, TA, UA1, SEED_SHA),
            )
        record("regression-delete", deleted == 1 and memory_row(admin, DEL)["status"] == "deleted" and memory_row(admin, DEL)["content"] == "", {"rowcount": deleted}, fatal=True)

        delete_a3_cross = issue_memory(authorizer, "day78-cross-a3", TA, UA1, "memory_update", None, False, True, A1, 2)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (delete_a3_cross,))
            cross_rows = app.execute(
                "UPDATE agent.memory_item SET content = 'cross', content_sha256 = %s, version = version + 1, updated_by = %s WHERE id = %s AND version = 1",
                (UPDATED_SHA, UA1, A3),
            ).rowcount
            tenant_rows = app.execute(
                "UPDATE agent.memory_item SET content = 'cross', content_sha256 = %s, version = version + 1, updated_by = %s WHERE id = %s AND version = 1",
                (UPDATED_SHA, UA1, B1),
            ).rowcount
            raise psycopg.Rollback()
        record("regression-cross-user-and-tenant-zero", cross_rows == 0 and tenant_rows == 0 and memory_row(admin, A3)["content"] == "synthetic-personal-a3" and memory_row(admin, B1)["status"] == "active", {"cross": cross_rows, "tenant": tenant_rows}, fatal=True)

        try:
            with app.transaction():
                app.execute("UPDATE agent.memory_audit SET action = 'delete'")
            audit_error = None
        except psycopg.Error as exc:
            audit_error = exc.sqlstate
        record("app-cannot-update-audit", audit_error == "42501", {"sqlstate": audit_error}, fatal=True)
        try:
            with app.transaction():
                app.execute("DELETE FROM agent.memory_audit")
            audit_delete_error = None
        except psycopg.Error as exc:
            audit_delete_error = exc.sqlstate
        record("app-cannot-delete-audit", audit_delete_error == "42501", {"sqlstate": audit_delete_error})

        delete_expired = issue_memory(authorizer, "day78-delete-expired", TA, UA2, "memory_delete", None, False, True, DUE_OTHER, 2)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (delete_expired,))
            expired_deleted = app.execute(
                """
                UPDATE agent.memory_item
                SET status = 'deleted', deleted_at = now(), content = '', metadata = '{}'::jsonb,
                    version = version + 1, updated_at = now(), updated_by = %s
                WHERE id = %s AND version = 2 AND status <> 'deleted'
                """,
                (UA2, DUE_OTHER),
            ).rowcount
        record(
            "expired-row-delete-follows-existing-contract",
            expired_deleted == 1 and memory_row(admin, DUE_OTHER)["status"] == "deleted" and memory_row(admin, DUE_OTHER)["content"] == "",
            {"rowcount": expired_deleted, "note": "existing delete contract allows any non-deleted row; this is not a new freeze"},
        )
        authorizer.close()
        app.close()
        first.close()
        second.close()
    except Exception as exc:
        error = " ".join(str(exc).split())
        for secret in hidden:
            error = error.replace(secret, "***")
        report["error"] = error[-2000:]
    finally:
        admin.close()
    after = production_snapshot(env)
    report["results"] = results
    report["summary"] = {
        "executed": len(results),
        "passed": sum(1 for item in results if item["passed"]),
        "failed": sum(1 for item in results if not item["passed"]),
    }
    report["production_unchanged"] = before == after
    report["production"] = {key: before[key] for key in ("system_identifier", "database", "port", "policy_count", "formal_roles", "auth", "counts")}
    text = json.dumps(report, indent=2, default=str)
    for secret in hidden:
        text = text.replace(secret, "***")
    (HERE / "day78_results.json").write_text(text, encoding="utf-8")
    print(text)
    failed = report["summary"]["failed"] if isinstance(report["summary"], dict) else 1
    return 0 if error is None and report["production_unchanged"] and failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
