"""Day77 shadow verification for legal memory writes.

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
CONTAINER = "enterprise-agent-day77-auth-shadow"
VOLUME = "day77_auth_shadow_data"
DB = "day77_auth_shadow"
ADMIN = "day77_admin"
IMAGE = "pgvector/pgvector:0.8.7-pg16"
PRODUCTION_PORT = 5432
PRODUCTION_VOLUME = "enterprise-agent_postgres-data"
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
SEED_SHA = "ab" * 32
UPDATED = "synthetic-updated-a1"
UPDATED_SHA = hashlib.sha256(UPDATED.encode("utf-8")).hexdigest()
FORMAL = (
    "agent_auth_owner", "agent_auth_grant_owner", "agent_auth_context_owner",
    "agent_auth_run_owner", "agent_authorizer",
)
BEFORE = {
    "006_add_memory_context_policies.sql": "7E254E9A5FFDD6E910C625F78859F980DDC8C423CC24F07E8C6E8212EA83C8D9",
    "004_create_authorization_functions.sql": "1B7625C4039112C3C1A79D8CB7A669BFF4C5DF94467A2CB6E49C232D9618B97A",
    "apply_memory_phase_a.sql": "0CF3199CEB773B8D337B45C34CA1278C782337234770AD4BC2B68F2967A12E5B",
    "007_replace_memory_guc_policies.sql": "DCE2D1E51844DD752FEEBE672DCBC0D4F0EE3153C15B05AE51BD91297070511B",
}
NAMES = {
    A1: "memory-A1", A2: "memory-A2", A3: "memory-A3", A4: "memory-A4",
    A5: "memory-A5", B1: "memory-B1", B2: "memory-B2",
}


def file_sha(name: str) -> str:
    return hashlib.sha256((HERE / name).read_bytes()).hexdigest().upper()


def choose_port() -> int:
    for port in (55498, 55499, 55500):
        probe = socket.socket()
        probe.settimeout(0.5)
        busy = probe.connect_ex(("127.0.0.1", port)) == 0
        probe.close()
        if not busy:
            return port
    raise RuntimeError("ports 55498-55500 are all in use")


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
    if port == PRODUCTION_PORT or DB in {"enterprise", "day71_auth_shadow", "day72_auth_shadow", "day73_auth_migration", "day74_auth_shadow", "day75_auth_shadow", "day76_auth_shadow"}:
        raise RuntimeError("refusing a protected database name")
    existing = subprocess.run(["docker", "ps", "-a", "--filter", f"name=^{CONTAINER}$", "--format", "{{.Names}}"], capture_output=True, text=True, check=True)
    if CONTAINER in existing.stdout.split():
        subprocess.run(["docker", "rm", "-f", CONTAINER], check=True, capture_output=True)
    volumes = subprocess.run(["docker", "volume", "ls", "--format", "{{.Name}}"], capture_output=True, text=True, check=True).stdout.split()
    for required in (PRODUCTION_VOLUME, "day72_auth_shadow_data", "day73_auth_migration_data", "day74_auth_shadow_data", "day75_auth_shadow_data", "day76_auth_shadow_data"):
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
    raise RuntimeError("day77 shadow did not become ready")


def psql(port: int, admin_password: str, script: str, variables: dict[str, str] | None = None) -> None:
    local = HERE / "_day77_driver.sql"
    local.write_text(script, encoding="utf-8")
    try:
        subprocess.run(["docker", "exec", CONTAINER, "mkdir", "-p", "/draft"], check=True, capture_output=True)
        subprocess.run(["docker", "cp", str(HERE) + "/.", f"{CONTAINER}:/draft"], check=True, capture_output=True)
        arguments = ["docker", "exec", "-e", f"PGPASSWORD={admin_password}", CONTAINER, "psql", "-U", ADMIN, "-d", DB, "-v", "ON_ERROR_STOP=1"]
        for key, value in (variables or {}).items():
            arguments.extend(["-v", f"{key}={value}"])
        arguments.extend(["-f", "/draft/_day77_driver.sql"])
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
    row = connection.execute(
        """
        SELECT grant_id::text, outcome FROM auth.issue_memory_grant(
            gen_random_uuid(), %s, %s, %s, %s, 'memory', NULL, %s, %s, %s, NULL, %s, %s,
            pg_catalog.clock_timestamp() + interval '2 minutes')
        """,
        (request, tenant, actor, action, scope, read, write, memory, version),
    ).fetchone()
    return {"grant_id": row[0], "outcome": row[1]}


def bind_guc(connection: psycopg.Connection, tenant: str, actor: str, read: str, write: str) -> None:
    connection.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
    connection.execute("SELECT set_config('app.actor_id', %s, true)", (actor,))
    connection.execute("SELECT set_config('app.tenant_memory_read', %s, true)", (read,))
    connection.execute("SELECT set_config('app.tenant_memory_write', %s, true)", (write,))


def visible(connection: psycopg.Connection) -> list[str]:
    rows = connection.execute("SELECT id::text FROM agent.memory_item ORDER BY 1").fetchall()
    return [NAMES.get(str(row[0]), str(row[0])) for row in rows]


def state(admin: psycopg.Connection, memory_id: str) -> dict[str, object]:
    row = admin.execute("SELECT content, version, status, content_sha256, tenant_id::text FROM agent.memory_item WHERE id = %s", (memory_id,)).fetchone()
    audits = admin.execute("SELECT action, actor_id::text, content_sha256 FROM agent.memory_audit WHERE memory_id = %s ORDER BY created_at, action", (memory_id,)).fetchall()
    return {"content": row[0], "version": row[1], "status": row[2], "sha": row[3], "tenant_id": row[4], "audit": [list(item) for item in audits]}


def audit_insert(connection: psycopg.Connection, memory_id: str, tenant: str, actor: str, action: str, digest: str, request: str) -> None:
    connection.execute(
        "INSERT INTO agent.memory_audit (memory_id, tenant_id, actor_id, action, request_id, content_sha256) VALUES (%s, %s, %s, %s, %s, %s)",
        (memory_id, tenant, actor, action, request, digest),
    )


def main() -> int:
    port = choose_port()
    env = load_env(ROOT / ".env")
    before = production_snapshot(env)
    admin_password = secrets.token_urlsafe(24)
    authorizer_password = secrets.token_urlsafe(24)
    app_password = secrets.token_urlsafe(18)
    migrator_password = secrets.token_urlsafe(18)
    business_password = secrets.token_urlsafe(18)
    hidden = [admin_password, authorizer_password, app_password, migrator_password, business_password, env.get("POSTGRES_PASSWORD", "")]
    ensure_shadow(port, admin_password)
    wait_ready(port, admin_password)
    admin = connect(admin_password, autocommit=True, port=port)
    identity = admin.execute("SELECT system_identifier::text FROM pg_control_system()").fetchone()[0]
    if identity == before["system_identifier"] or int(admin.info.port) == PRODUCTION_PORT or admin.info.dbname != DB:
        raise RuntimeError("shadow identity matches production or the wrong database")
    containers = subprocess.run(["docker", "ps", "--format", "{{.Names}} {{.Ports}}"], capture_output=True, text=True, check=True).stdout
    report: dict[str, object] = {
        "port": port,
        "shadow": {"container": CONTAINER, "volume": VOLUME, "host_port": port, "database": DB, "system_identifier": identity, "dialed_port": int(admin.info.port)},
        "hashes_before": BEFORE,
        "hashes_after": {name: file_sha(name) for name in BEFORE},
        "phase_b": "not executed",
        "checkpoint_009": "not executed",
        "redis": "not connected",
        "containers": [line for line in containers.splitlines() if "postgres" in line or "auth" in line],
    }
    results: list[dict[str, object]] = []
    error = None

    def record(name: str, passed: bool, detail: object, fatal: bool = False) -> None:
        results.append({"id": name, "passed": bool(passed), "detail": detail})
        if fatal and not passed:
            raise RuntimeError(f"stopped after {name}")

    try:
        install_structure(admin, {"agent_app": app_password, "agent_migrator": migrator_password, "business_app": business_password})
        seed_memory(admin)
        psql(port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\n\\ir /draft/001_create_authorization_roles.sql\n", {"auth_authorizer_password": authorizer_password, "rotate_authorizer_password": "no"})
        psql(port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\n\\ir /draft/apply_phase1.sql\n")
        psql(port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\nSELECT pg_catalog.set_config('auth.memory_policy_basis', 'plan-2.3-dispatch', false);\n\\ir /draft/apply_memory_phase_a.sql\n")
        authorizer = connect(authorizer_password, user="agent_authorizer", autocommit=True, port=port)
        app = connect(app_password, user="agent_app", port=port)
        migrator = connect(migrator_password, user="agent_migrator", port=port)

        with app.transaction():
            bind_guc(app, TA, UA1, "off", "off")
            guc_rows = visible(app)
            raise psycopg.Rollback()
        record("no-context-guc-user-a1", guc_rows == ["memory-A1", "memory-A2", "memory-A5"], {"rows": guc_rows}, fatal=True)

        get_a1 = issue_memory(authorizer, "day77-get", TA, UA1, "memory_get", None, False, False, A1)
        with app.transaction():
            bind_guc(app, TB, UB1, "on", "on")
            app.execute("SELECT auth.consume_grant(%s)", (get_a1["grant_id"],))
            forged_rows = visible(app)
            forged_update = app.execute(
                "UPDATE agent.memory_item SET content = 'forged', content_sha256 = %s, version = version + 1, updated_by = %s WHERE id = %s AND version = 1",
                (UPDATED_SHA, UB1, B1),
            ).rowcount
            raise psycopg.Rollback()
        record("forged-guc-cannot-widen-get", forged_rows == ["memory-A1"] and forged_update == 0, {"rows": forged_rows, "b1_update": forged_update}, fatal=True)

        list_user = issue_memory(authorizer, "day77-list-user", TA, UA1, "memory_list_user", "user", False, False)
        with app.transaction():
            bind_guc(app, TB, UB1, "on", "on")
            app.execute("SELECT auth.consume_grant(%s)", (list_user["grant_id"],))
            list_rows = visible(app)
            raise psycopg.Rollback()
        record("list-user-stays-user-a1", list_rows == ["memory-A1", "memory-A2", "memory-A5"], {"rows": list_rows}, fatal=True)

        list_tenant = issue_memory(authorizer, "day77-list-tenant", TA, TADM, "memory_list_tenant", "tenant", True, False)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (list_tenant["grant_id"],))
            tenant_rows = visible(app)
            raise psycopg.Rollback()
        record("list-tenant-only-a4", tenant_rows == ["memory-A4"], {"rows": tenant_rows}, fatal=True)

        before_a2 = state(admin, A2)
        rollback_grant = issue_memory(authorizer, "day77-update-rollback", TA, UA1, "memory_update", None, False, True, A2, 1)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (rollback_grant["grant_id"],))
            app.execute(
                "UPDATE agent.memory_item SET content = 'rolled-back', content_sha256 = %s, version = version + 1, updated_at = now(), updated_by = %s WHERE id = %s AND version = 1 AND status = 'active'",
                (hashlib.sha256(b"rolled-back").hexdigest(), UA1, A2),
            )
            audit_insert(app, A2, TA, UA1, "update", hashlib.sha256(b"rolled-back").hexdigest(), "day77-update-rollback")
            raise psycopg.Rollback()
        record("update-rollback-restores-row-and-audit", state(admin, A2) == before_a2, {"after": state(admin, A2)}, fatal=True)

        update_grant = issue_memory(authorizer, "day77-update", TA, UA1, "memory_update", None, False, True, A1, 1)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (update_grant["grant_id"],))
            updated = app.execute(
                """
                UPDATE agent.memory_item
                SET content = %s, content_sha256 = %s, expires_at = NULL, version = version + 1, updated_at = now(), updated_by = %s
                WHERE id = %s AND version = 1 AND status IN ('active', 'archived')
                """,
                (UPDATED, UPDATED_SHA, UA1, A1),
            ).rowcount
            audit_insert(app, A1, TA, UA1, "update", UPDATED_SHA, "day77-update")
        record("legal-update", updated == 1 and state(admin, A1)["version"] == 2 and state(admin, A1)["content"] == UPDATED and state(admin, A1)["sha"] == UPDATED_SHA and state(admin, A1)["audit"][-1] == ["update", UA1, UPDATED_SHA], {"rowcount": updated, "state": state(admin, A1)}, fatal=True)

        reread = issue_memory(authorizer, "day77-reread", TA, UA1, "memory_get", None, False, False, A1)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (reread["grant_id"],))
            reread_row = app.execute("SELECT content, version, status FROM agent.memory_item WHERE id = %s", (A1,)).fetchone()
            reread_all = visible(app)
        record("reread-updated-a1", list(reread_row) == [UPDATED, 2, "active"] and reread_all == ["memory-A1"], {"row": list(reread_row), "rows": reread_all}, fatal=True)

        stale = issue_memory(authorizer, "day77-stale", TA, UA1, "memory_update", None, False, True, A1, 1)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (stale["grant_id"],))
            stale_rows = app.execute(
                "UPDATE agent.memory_item SET content = 'stale', content_sha256 = %s, version = version + 1, updated_by = %s WHERE id = %s AND version = 2 AND status = 'active'",
                (hashlib.sha256(b"stale").hexdigest(), UA1, A1),
            ).rowcount
            raise psycopg.Rollback()
        record("old-version-updates-zero-rows", stale_rows == 0 and state(admin, A1)["version"] == 2 and state(admin, A1)["content"] == UPDATED, {"rowcount": stale_rows}, fatal=True)

        jump = issue_memory(authorizer, "day77-jump", TA, UA1, "memory_update", None, False, True, A1, 2)
        try:
            with app.transaction():
                app.execute("SELECT auth.consume_grant(%s)", (jump["grant_id"],))
                app.execute("UPDATE agent.memory_item SET version = version + 2, updated_by = %s WHERE id = %s AND version = 2", (UA1, A1))
            jump_error = None
        except psycopg.Error as exc:
            jump_error = exc.sqlstate
        record("version-jump-rejected", jump_error == "42501" and state(admin, A1)["version"] == 2, {"sqlstate": jump_error}, fatal=True)

        move = issue_memory(authorizer, "day77-move", TA, UA1, "memory_update", None, False, True, A1, 2)
        try:
            with app.transaction():
                app.execute("SELECT auth.consume_grant(%s)", (move["grant_id"],))
                app.execute("UPDATE agent.memory_item SET tenant_id = %s, version = version + 1, updated_by = %s WHERE id = %s AND version = 2", (TB, UA1, A1))
            move_error = None
        except psycopg.Error as exc:
            move_error = exc.sqlstate
        record("cannot-change-tenant-or-memory", move_error == "42501" and state(admin, A1)["tenant_id"] == TA and state(admin, A1)["version"] == 2, {"sqlstate": move_error}, fatal=True)

        archive_grant = issue_memory(authorizer, "day77-archive", TA, UA1, "memory_archive", None, False, True, A1, 2)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (archive_grant["grant_id"],))
            archived = app.execute(
                "UPDATE agent.memory_item SET status = 'archived', version = version + 1, updated_at = now(), updated_by = %s WHERE id = %s AND version = 2 AND status = 'active'",
                (UA1, A1),
            ).rowcount
            audit_insert(app, A1, TA, UA1, "archive", UPDATED_SHA, "day77-archive")
        archived_state = state(admin, A1)
        record("legal-archive", archived == 1 and archived_state["status"] == "archived" and archived_state["version"] == 3 and archived_state["content"] == UPDATED and archived_state["audit"][-1] == ["archive", UA1, UPDATED_SHA], {"rowcount": archived, "state": archived_state}, fatal=True)

        hijack = issue_memory(authorizer, "day77-archive-hijack", TA, UA1, "memory_archive", None, False, True, A2, 1)
        try:
            with app.transaction():
                app.execute("SELECT auth.consume_grant(%s)", (hijack["grant_id"],))
                app.execute(
                    "UPDATE agent.memory_item SET status = 'archived', content = 'hijacked', content_sha256 = %s, version = version + 1, updated_by = %s WHERE id = %s AND version = 1 AND status = 'active'",
                    (hashlib.sha256(b"hijacked").hexdigest(), UA1, A2),
                )
            hijack_error = None
        except psycopg.Error as exc:
            hijack_error = exc.sqlstate
        record("archive-cannot-rewrite-content", hijack_error == "42501" and state(admin, A2) == before_a2, {"sqlstate": hijack_error}, fatal=True)

        repeat = issue_memory(authorizer, "day77-archive-repeat", TA, UA1, "memory_archive", None, False, True, A1, 3)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (repeat["grant_id"],))
            repeat_rows = app.execute(
                "UPDATE agent.memory_item SET status = 'archived', version = version + 1, updated_at = now(), updated_by = %s WHERE id = %s AND version = 3 AND status = 'active'",
                (UA1, A1),
            ).rowcount
            raise psycopg.Rollback()
        record("repeat-archive-zero-rows", repeat_rows == 0 and state(admin, A1)["version"] == 3 and state(admin, A1)["status"] == "archived", {"rowcount": repeat_rows})

        archived_get = issue_memory(authorizer, "day77-archived-get", TA, UA1, "memory_get", None, False, False, A1)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (archived_get["grant_id"],))
            archived_visible = app.execute("SELECT status, version, content FROM agent.memory_item WHERE id = %s", (A1,)).fetchone()
        record("archived-get-sees-same-resource", list(archived_visible) == ["archived", 3, UPDATED], {"row": list(archived_visible)})

        before_a5 = state(admin, A5)
        delete_rollback = issue_memory(authorizer, "day77-delete-rollback", TA, UA1, "memory_delete", None, False, True, A5, 1)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (delete_rollback["grant_id"],))
            app.execute(
                "UPDATE agent.memory_item SET status = 'deleted', deleted_at = now(), content = '', metadata = '{}'::jsonb, version = version + 1, updated_at = now(), updated_by = %s WHERE id = %s AND version = 1 AND status <> 'deleted'",
                (UA1, A5),
            )
            audit_insert(app, A5, TA, UA1, "delete", SEED_SHA, "day77-delete-rollback")
            raise psycopg.Rollback()
        record("delete-rollback-restores-row-and-audit", state(admin, A5) == before_a5, {"after": state(admin, A5)}, fatal=True)

        delete_grant = issue_memory(authorizer, "day77-delete", TA, UA1, "memory_delete", None, False, True, A5, 1)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (delete_grant["grant_id"],))
            deleted = app.execute(
                "UPDATE agent.memory_item SET status = 'deleted', deleted_at = now(), content = '', metadata = '{}'::jsonb, version = version + 1, updated_at = now(), updated_by = %s WHERE id = %s AND version = 1 AND status <> 'deleted'",
                (UA1, A5),
            ).rowcount
            outside = app.execute(
                "UPDATE agent.memory_item SET status = 'deleted', deleted_at = now(), content = '', metadata = '{}'::jsonb, version = version + 1, updated_by = %s WHERE id = %s AND version = 1 AND status <> 'deleted'",
                (UA1, B1),
            ).rowcount
            audit_insert(app, A5, TA, UA1, "delete", SEED_SHA, "day77-delete")
        deleted_state = state(admin, A5)
        record("legal-delete", deleted == 1 and outside == 0 and deleted_state["status"] == "deleted" and deleted_state["content"] == "" and deleted_state["version"] == 2 and deleted_state["audit"] == [["delete", UA1, SEED_SHA]] and state(admin, B1)["status"] == "active", {"rowcount": deleted, "outside": outside, "state": deleted_state}, fatal=True)

        deleted_get = issue_memory(authorizer, "day77-deleted-get", TA, UA1, "memory_get", None, False, False, A5)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (deleted_get["grant_id"],))
            deleted_visible = app.execute("SELECT status, content, version FROM agent.memory_item WHERE id = %s", (A5,)).fetchone()
            active_list = app.execute("SELECT count(*) FROM agent.memory_item WHERE id = %s AND status <> 'deleted'", (A5,)).fetchone()[0]
        record("deleted-get-keeps-tombstone", list(deleted_visible) == ["deleted", "", 2] and active_list == 0, {"row": list(deleted_visible), "active_list": active_list})

        def zero_update(name: str, request: str, tenant: str, actor: str, action: str, memory: str, grant_version: int, target: str, target_version: int, write: bool = True, scope: str | None = None, read: bool = False) -> None:
            grant = issue_memory(authorizer, request, tenant, actor, action, scope, read, write, memory, grant_version)
            with app.transaction():
                app.execute("SELECT auth.consume_grant(%s)", (grant["grant_id"],))
                count = app.execute(
                    "UPDATE agent.memory_item SET content = 'denied', content_sha256 = %s, version = version + 1, updated_by = %s WHERE id = %s AND version = %s AND status = 'active'",
                    (UPDATED_SHA, actor, target, target_version),
                ).rowcount
                raise psycopg.Rollback()
            unchanged = state(admin, target)["content"] != "denied"
            record(name, count == 0 and unchanged, {"rowcount": count})

        zero_update("grant-a1-cannot-update-a2", "day77-a1-a2", TA, UA1, "memory_update", A1, 3, A2, 1)
        zero_update("grant-a2-cannot-update-a3", "day77-a2-a3", TA, UA1, "memory_update", A2, 1, A3, 1)
        zero_update("grant-a2-cannot-update-b1", "day77-a2-b1", TA, UA1, "memory_update", A2, 1, B1, 1)
        zero_update("archive-a2-cannot-update-a3", "day77-arch-a3", TA, UA1, "memory_archive", A2, 1, A3, 1)
        zero_update("delete-a5-cannot-update-b1", "day77-del-b1", TA, UA1, "memory_delete", A5, 2, B1, 1)
        zero_update("wrong-version-zero", "day77-wrong-version", TA, UA1, "memory_update", A2, 9, A2, 1)
        zero_update("wrong-actor-zero", "day77-wrong-actor", TA, UA2, "memory_update", A2, 1, A2, 1)
        zero_update("wrong-tenant-zero", "day77-wrong-tenant", TB, UB1, "memory_update", A2, 1, A2, 1)
        zero_update("tenant-scope-without-write-zero", "day77-scope", TA, UA1, "memory_update", A4, 1, A4, 1, write=False)
        missing = issue_memory(authorizer, "day77-missing", TA, UA1, "memory_update", None, False, True, str(uuid.uuid4()), 1)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (missing["grant_id"],))
            missing_rows = app.execute(
                "UPDATE agent.memory_item SET content = 'missing', content_sha256 = %s, version = version + 1, updated_by = %s WHERE id = %s AND version = 1",
                (UPDATED_SHA, UA1, str(uuid.uuid4())),
            ).rowcount
            raise psycopg.Rollback()
        record("missing-resource-zero", missing_rows == 0, {"rowcount": missing_rows})

        get_then_update = issue_memory(authorizer, "day77-get-update", TA, UA1, "memory_get", None, False, False, A2)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (get_then_update["grant_id"],))
            action_rows = app.execute(
                "UPDATE agent.memory_item SET content = 'nope', content_sha256 = %s, version = version + 1, updated_by = %s WHERE id = %s AND version = 1",
                (UPDATED_SHA, UA1, A2),
            ).rowcount
            raise psycopg.Rollback()
        record("get-action-cannot-update", action_rows == 0 and state(admin, A2) == before_a2, {"rowcount": action_rows})

        expired = issue_memory(authorizer, "day77-expired", TA, UA1, "memory_update", None, False, True, A2, 1)
        admin.execute("UPDATE auth.authorization_grant SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE grant_id = %s", (expired["grant_id"],))
        try:
            with app.transaction():
                app.execute("SELECT auth.consume_grant(%s)", (expired["grant_id"],))
            expired_error = None
        except psycopg.Error as exc:
            expired_error = exc.sqlstate
        record("expired-grant-rejected", expired_error == "28000" and state(admin, A2) == before_a2, {"sqlstate": expired_error})

        revoked = issue_memory(authorizer, "day77-revoked", TA, UA1, "memory_update", None, False, True, A2, 1)
        authorizer.execute("SELECT auth.revoke_unconsumed_grant(%s)", (revoked["grant_id"],))
        try:
            with app.transaction():
                app.execute("SELECT auth.consume_grant(%s)", (revoked["grant_id"],))
            revoked_error = None
        except psycopg.Error as exc:
            revoked_error = exc.sqlstate
        record("revoked-grant-rejected", revoked_error == "28000", {"sqlstate": revoked_error})

        try:
            with migrator.transaction():
                migrator.execute("UPDATE agent.memory_item SET metadata = metadata WHERE id = %s", (A2,))
                raise psycopg.Rollback()
            migrator_item = True
            migrator_error = None
        except psycopg.Error as exc:
            migrator_item = False
            migrator_error = exc.sqlstate
        record("migrator-can-maintain-memory", migrator_item and state(admin, A2) == before_a2, {"sqlstate": migrator_error})
        try:
            with app.transaction():
                app.execute("UPDATE agent.memory_audit SET action = 'delete'")
            audit_error = None
        except psycopg.Error as exc:
            audit_error = exc.sqlstate
        record("app-cannot-update-audit", audit_error == "42501", {"sqlstate": audit_error})
        final_a2 = state(admin, A2)
        final_b1 = state(admin, B1)
        record("unauthorized-targets-unchanged", final_a2 == before_a2 and final_b1["status"] == "active" and final_b1["version"] == 1, {"a2": final_a2, "b1": final_b1}, fatal=True)
        authorizer.close()
        app.close()
        migrator.close()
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
        "not_executed": "remaining Day77 checks after the first fatal failure" if error else [],
    }
    report["production_unchanged"] = before == after
    report["production"] = {key: before[key] for key in ("system_identifier", "database", "port", "policy_count", "formal_roles", "auth", "counts")}
    text = json.dumps(report, indent=2, default=str)
    for secret in hidden:
        text = text.replace(secret, "***")
    (HERE / "day77_results.json").write_text(text, encoding="utf-8")
    print(text)
    failed = report["summary"]["failed"] if isinstance(report["summary"], dict) else 1
    return 0 if error is None and report["production_unchanged"] and failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
