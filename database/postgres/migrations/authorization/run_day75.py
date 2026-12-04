"""Day75 shadow drill for single-mode Memory RLS. Does not write to production."""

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

from run_day74 import PRODUCTION_TABLES, ProbeRollback, load_env, split_sql

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
MIGRATIONS = ROOT / "agent-python" / "migrations"
sys.path.insert(0, str(ROOT / "database" / "postgres" / "prototypes" / "day72_grant_lifecycle"))

CONTAINER = "enterprise-agent-day75-auth-shadow"
VOLUME = "day75_auth_shadow_data"
DB = "day75_auth_shadow"
ADMIN = "day75_admin"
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
B1 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1"
B2 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2"
SYSTEM = "ffffffff-ffff-4fff-8fff-ffffffffff01"
SHA = "ab" * 32
LABEL = {A1: "memory-A1", A2: "memory-A2", A3: "memory-A3", A4: "memory-A4", B1: "memory-B1", B2: "memory-B2"}
FORMAL = (
    "agent_auth_owner", "agent_auth_grant_owner", "agent_auth_context_owner",
    "agent_auth_run_owner", "agent_authorizer",
)
NOT_EXECUTED = [
    {"id": "expire-content-audit-batch", "reason": "Day72 asserts shadow_agent content strings and a 42501 content trigger that is not in the formal draft"},
    {"id": "version-mismatch", "reason": "Day72 expects SQLSTATE 42501 from the shadow policy; formal plan 2.3 returns zero rows, covered by the Day75 row test"},
    {"id": "guc-does-not-expand", "reason": "Day72 expected a tenant-wide shadow SELECT. Formal list_user is user-scoped; the Day75 attack tests replace this case"},
    {"id": "multiprocess-cross-tenant", "reason": "Day72 expected shadow row names from the broad shadow SELECT. Not re-labeled as a pass"},
    {"id": "pool-does-not-inherit", "reason": "Day72 uses psycopg_pool against shadow_agent rows. Connection-pool inheritance was not rerun"},
    {"id": "memory-rls-dual-then-restrictive", "reason": "That case installs a restrictive policy. Day75 does not execute phase B or 009"},
    {"id": "acl-live-connections", "reason": "The full Day72 ACL matrix was not copied as one case. The Day75 ACL section covers the acceptance checks separately"},
]


def choose_port() -> int:
    for port in (55493, 55494, 55495):
        probe = socket.socket()
        probe.settimeout(0.5)
        busy = probe.connect_ex(("127.0.0.1", port)) == 0
        probe.close()
        if not busy:
            return port
    raise RuntimeError("ports 55493-55495 are all in use")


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
    if port == PRODUCTION_PORT or DB in {"enterprise", "day71_auth_shadow", "day72_auth_shadow", "day73_auth_migration", "day74_auth_shadow"}:
        raise RuntimeError("refusing a protected database name")
    existing = subprocess.run(["docker", "ps", "-a", "--filter", f"name=^{CONTAINER}$", "--format", "{{.Names}}"], capture_output=True, text=True, check=True)
    if CONTAINER in existing.stdout.split():
        inspect = subprocess.run(["docker", "inspect", CONTAINER], capture_output=True, text=True, check=True)
        if PRODUCTION_VOLUME in inspect.stdout or PRODUCTION_CONTAINER in inspect.stdout:
            raise RuntimeError("day75 container inspect mentions production")
        subprocess.run(["docker", "rm", "-f", CONTAINER], check=True, capture_output=True)
    volumes = subprocess.run(["docker", "volume", "ls", "--format", "{{.Name}}"], capture_output=True, text=True, check=True).stdout.split()
    for required in (PRODUCTION_VOLUME, "day71_auth_shadow_data", "day72_auth_shadow_data", "day73_auth_migration_data", "day74_auth_shadow_data"):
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
    raise RuntimeError("day75 shadow did not become ready")


def psql(port: int, admin_password: str, script: str, variables: dict[str, str] | None = None) -> str:
    local = HERE / "_day75_driver.sql"
    local.write_text(script, encoding="utf-8")
    try:
        subprocess.run(["docker", "exec", CONTAINER, "mkdir", "-p", "/draft"], check=True, capture_output=True)
        subprocess.run(["docker", "cp", str(HERE) + "/.", f"{CONTAINER}:/draft"], check=True, capture_output=True)
        arguments = ["docker", "exec", "-e", f"PGPASSWORD={admin_password}", CONTAINER, "psql", "-U", ADMIN, "-d", DB, "-v", "ON_ERROR_STOP=1"]
        for key, value in (variables or {}).items():
            arguments.extend(["-v", f"{key}={value}"])
        arguments.extend(["-f", "/draft/_day75_driver.sql"])
        completed = subprocess.run(arguments, capture_output=True, text=True)
        message = (completed.stderr or completed.stdout).replace(admin_password, "***")
        if completed.returncode != 0:
            raise RuntimeError(message[-1500:])
        return message[-400:]
    finally:
        local.unlink(missing_ok=True)


def confirm(setting: str, name: str) -> str:
    return f"\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', '{setting}', false);\n\\ir /draft/{name}\n"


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
    admin.execute("CREATE SCHEMA shadow_agent")
    admin.execute(
        """
        CREATE TABLE shadow_agent.memory_audit (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            memory_id uuid NOT NULL,
            tenant_id uuid NOT NULL,
            actor_id uuid NOT NULL,
            action text NOT NULL,
            request_id text,
            content_sha256 text
        )
        """
    )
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
            (memory_id, tenant, user, scope, content, user or TADM, SHA),
        )
    admin.execute(
        "INSERT INTO agent.memory_audit (memory_id, tenant_id, actor_id, action, request_id, content_sha256) VALUES (%s, %s, %s, 'create', 'synthetic-seed', %s)",
        (A1, TA, UA1, SHA),
    )


def labels(rows: list[tuple[object, ...]]) -> list[str]:
    return sorted(LABEL.get(str(row[0]), str(row[0])) for row in rows)


def sqlstate(connection: psycopg.Connection, statement: str, params: tuple[object, ...] = ()) -> str | None:
    try:
        with connection.transaction():
            connection.execute(statement, params)
        return None
    except psycopg.Error as exc:
        return exc.sqlstate


def issue_memory(connection: psycopg.Connection, request: str, tenant: str, actor: str, action: str, scope: str | None, read: bool, write: bool, memory: str | None = None, version: int | None = None, grant_id: str | None = None) -> dict[str, object]:
    try:
        row = connection.execute(
            """
            SELECT grant_id::text, outcome FROM auth.issue_memory_grant(
                %s, %s, %s, %s, %s, 'memory', NULL, %s, %s, %s, NULL, %s, %s,
                pg_catalog.clock_timestamp() + interval '2 minutes')
            """,
            (grant_id or str(uuid.uuid4()), request, tenant, actor, action, scope, read, write, memory, version),
        ).fetchone()
        if not connection.autocommit:
            connection.commit()
        return {"ok": True, "grant_id": row[0], "outcome": row[1]}
    except psycopg.Error as exc:
        if not connection.autocommit:
            connection.rollback()
        return {"ok": False, "sqlstate": exc.sqlstate, "message": exc.diag.message_primary if exc.diag else ""}


def issue_run(connection: psycopg.Connection, request: str, tenant: str, actor: str, thread: str) -> dict[str, object]:
    try:
        row = connection.execute(
            """
            SELECT grant_id::text, outcome FROM auth.issue_run_grant(
                gen_random_uuid(), %s, %s, %s, 'knowledge_qa_stream', %s, true,
                pg_catalog.clock_timestamp() + interval '2 minutes')
            """,
            (request, tenant, actor, thread),
        ).fetchone()
        if not connection.autocommit:
            connection.commit()
        return {"ok": True, "grant_id": row[0], "outcome": row[1]}
    except psycopg.Error as exc:
        if not connection.autocommit:
            connection.rollback()
        return {"ok": False, "sqlstate": exc.sqlstate, "message": exc.diag.message_primary if exc.diag else ""}


def issue_expire(connection: psycopg.Connection, request: str, tenant: str, actor: str, batch: int) -> dict[str, object]:
    try:
        row = connection.execute(
            """
            SELECT grant_id::text, outcome FROM auth.issue_expire_grant(
                gen_random_uuid(), %s, %s, %s, %s, pg_catalog.clock_timestamp() + interval '2 minutes')
            """,
            (request, tenant, actor, batch),
        ).fetchone()
        if not connection.autocommit:
            connection.commit()
        return {"ok": True, "grant_id": row[0], "outcome": row[1]}
    except psycopg.Error as exc:
        if not connection.autocommit:
            connection.rollback()
        return {"ok": False, "sqlstate": exc.sqlstate, "message": exc.diag.message_primary if exc.diag else ""}


def context_labels(app: psycopg.Connection, grant_id: str, guc: tuple[str, str, str, str] | None = None) -> list[str] | str:
    seen: list[str] = []
    try:
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (grant_id,))
            if guc is not None:
                tenant, actor, read, write = guc
                app.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
                app.execute("SELECT set_config('app.actor_id', %s, true)", (actor,))
                app.execute("SELECT set_config('app.tenant_memory_read', %s, true)", (read,))
                app.execute("SELECT set_config('app.tenant_memory_write', %s, true)", (write,))
            seen = labels(app.execute("SELECT id::text FROM agent.memory_item").fetchall())
            raise ProbeRollback()
    except ProbeRollback:
        return seen
    except psycopg.Error as exc:
        return exc.sqlstate or "error"


def guc_labels(app: psycopg.Connection, tenant: str, actor: str, read: str, write: str) -> list[str]:
    seen: list[str] = []
    try:
        with app.transaction():
            app.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
            app.execute("SELECT set_config('app.actor_id', %s, true)", (actor,))
            app.execute("SELECT set_config('app.tenant_memory_read', %s, true)", (read,))
            app.execute("SELECT set_config('app.tenant_memory_write', %s, true)", (write,))
            seen = labels(app.execute("SELECT id::text FROM agent.memory_item").fetchall())
            raise ProbeRollback()
    except ProbeRollback:
        return seen


def affected(app: psycopg.Connection, grant_id: str, statement: str, params: tuple[object, ...]) -> int | str:
    try:
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (grant_id,))
            count = app.execute(statement, params).rowcount
            raise ProbeRollback()
    except ProbeRollback:
        return count
    except psycopg.Error as exc:
        return exc.sqlstate or "error"


def record(results: list[dict[str, object]], name: str, passed: bool, detail: object) -> None:
    results.append({"id": name, "passed": bool(passed), "detail": detail})


def main() -> int:
    port = choose_port()
    env = load_env(ROOT / ".env")
    before = production_snapshot(env)
    admin_password = secrets.token_urlsafe(24)
    authorizer_password = secrets.token_urlsafe(24)
    app_passwords = {role: secrets.token_urlsafe(18) for role in ("agent_app", "agent_migrator", "business_app", "business_migrator", "day75_public_probe")}
    app_passwords["agent_authorizer"] = authorizer_password
    hidden = [admin_password, authorizer_password, env.get("POSTGRES_PASSWORD", ""), *app_passwords.values()]
    ensure_shadow(port, admin_password)
    wait_ready(port, admin_password)
    admin = connect(admin_password, autocommit=True, port=port)
    identity = admin.execute("SELECT system_identifier::text FROM pg_control_system()").fetchone()[0]
    if identity == before["system_identifier"] or int(admin.info.port) == PRODUCTION_PORT or admin.info.dbname != DB:
        raise RuntimeError("shadow identity matches production or the wrong database")
    report: dict[str, object] = {
        "port": port,
        "shadow": {"container": CONTAINER, "volume": VOLUME, "host_port": port, "database": DB, "system_identifier": identity, "dialed_port": int(admin.info.port)},
        "redis": "not connected",
        "phase_b": "not executed",
        "checkpoint_009": "not executed",
        "lifecycle_not_executed": NOT_EXECUTED,
    }
    error = None
    try:
        install_structure(admin, {role: password for role, password in app_passwords.items() if role != "agent_authorizer"})
        seed_memory(admin)
        ids_before = labels(admin.execute("SELECT id::text FROM agent.memory_item").fetchall())
        audit_before = admin.execute("SELECT count(*) FROM agent.memory_audit").fetchone()[0]
        report["rows_before"] = {"memory": ids_before, "audit": audit_before, "checkpoint": admin.execute("SELECT count(*) FROM agent.checkpoints").fetchone()[0], "contract": admin.execute("SELECT count(*) FROM business.contract").fetchone()[0]}
        psql(port, admin_password, confirm("formal-authorization-draft", "001_create_authorization_roles.sql"), {"auth_authorizer_password": authorizer_password, "rotate_authorizer_password": "no"})
        psql(port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\n\\ir /draft/apply_phase1.sql\n")
        authorizer = connect(authorizer_password, user="agent_authorizer", port=port)
        app = connect(app_passwords["agent_app"], user="agent_app", port=port)
        business = connect(app_passwords["business_app"], user="business_app", port=port)
        public_probe = connect(app_passwords["day75_public_probe"], user="day75_public_probe", port=port)
        lifecycle: list[dict[str, object]] = []

        def connect_shadow(user: str, password: str, *, autocommit: bool = False) -> psycopg.Connection:
            return connect(password, user=user, autocommit=autocommit, port=port)

        from lifecycle import run as lifecycle_checks

        level = authorizer.execute("SHOW transaction_isolation").fetchone()[0]
        record(lifecycle, "isolation-read-committed", level == "read committed", {"level": level})
        actions = [
            ("memory_create_user", "user", False, False, None, None),
            ("memory_create_tenant", "tenant", False, True, None, None),
            ("memory_list_user", "user", False, False, None, None),
            ("memory_list_tenant", "tenant", True, False, None, None),
            ("memory_list_visible", None, True, False, None, None),
            ("memory_get", None, False, False, A1, None),
            ("memory_update", None, False, True, A1, 1),
            ("memory_archive", None, False, False, A1, 1),
            ("memory_delete", None, False, False, A1, 1),
        ]
        issued = [issue_memory(authorizer, f"day71-action-{action}", TA, UA1, action, scope, read, write, memory, version) for action, scope, read, write, memory, version in actions]
        record(lifecycle, "memory-nine-actions", all(item.get("outcome") == "issued" for item in issued), {"outcomes": [item.get("outcome") or item.get("sqlstate") for item in issued]})
        widened = issue_memory(authorizer, "day71-widen", TA, UA1, "memory_list_user", "user", True, True)
        record(lifecycle, "memory-cannot-widen", widened.get("sqlstate") == "22023", {"sqlstate": widened.get("sqlstate")})
        memory = issue_memory(authorizer, "day71-memory", TA, UA1, "memory_list_user", "user", False, False)
        reused = issue_memory(authorizer, "day71-memory", TA, UA1, "memory_list_user", "user", False, False)
        other_actor = issue_memory(authorizer, "day71-memory", TA, UA2, "memory_list_user", "user", False, False)
        record(lifecycle, "memory-idempotent-claims", memory.get("outcome") == "issued" and reused.get("outcome") == "reused" and memory.get("grant_id") == reused.get("grant_id") and other_actor.get("sqlstate") == "23505", {"other": other_actor.get("sqlstate")})
        app.execute("SELECT auth.consume_grant(%s)", (memory["grant_id"],))
        app.rollback()
        restored = issue_memory(authorizer, "day71-memory", TA, UA1, "memory_list_user", "user", False, False)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (memory["grant_id"],))
        app.commit()
        consumed = issue_memory(authorizer, "day71-memory", TA, UA1, "memory_list_user", "user", False, False)
        second = sqlstate(app, "SELECT auth.consume_grant(%s)", (memory["grant_id"],))
        record(lifecycle, "memory-rollback-and-consumed", restored.get("outcome") == "reused" and consumed.get("outcome") == "consumed" and second == "28000", {"restored": restored.get("outcome"), "consumed": consumed.get("outcome"), "second": second})
        run = issue_run(authorizer, "day71-run", TA, UA1, "thread-a")
        write_flag = admin.execute("SELECT allow_tenant_write FROM auth.run_grant WHERE grant_id = %s", (run["grant_id"],)).fetchone()[0]
        with app.transaction():
            run_row = app.execute("SELECT run_id::text, thread_id FROM auth.consume_run_grant(%s)", (run["grant_id"],)).fetchone()
            write_rows = app.execute("UPDATE agent.memory_item SET content = 'qa-write' WHERE id = %s", (A1,)).rowcount
        app.commit()
        lifetime = admin.execute("SELECT expires_at > pg_catalog.clock_timestamp() + interval '14 minutes' AND expires_at < pg_catalog.clock_timestamp() + interval '16 minutes' FROM auth.run_authorization WHERE run_id = %s", (run_row[0],)).fetchone()
        record(lifecycle, "run-no-memory-write", write_flag is False and lifetime is not None and lifetime[0] is True and write_rows == 0, {"write_rows": write_rows})
        with app.transaction():
            first = app.execute("SELECT thread_id FROM auth.attach_run(%s)", (run_row[0],)).fetchone()[0]
            second_attach = app.execute("SELECT thread_id FROM auth.attach_run(%s)", (run_row[0],)).fetchone()[0]
            attach_xact = app.execute("SELECT xact_id::text FROM auth.current_context()").fetchone()[0]
        app.commit()
        context_count = admin.execute("SELECT count(*) FROM auth.transaction_context WHERE xact_id::text = %s", (attach_xact,)).fetchone()[0]
        other_run = issue_run(authorizer, "day71-run-other", TA, UA1, "thread-b")
        with app.transaction():
            other_row = app.execute("SELECT run_id::text FROM auth.consume_run_grant(%s)", (other_run["grant_id"],)).fetchone()
        app.commit()
        with app.transaction():
            app.execute("SELECT thread_id FROM auth.attach_run(%s)", (run_row[0],))
            different = sqlstate(app, "SELECT thread_id FROM auth.attach_run(%s)", (other_row[0],))
        app.rollback()
        list_grant = issue_memory(authorizer, "day71-list-blocks-run", TA, UA1, "memory_list_user", "user", False, False)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (list_grant["grant_id"],))
            mixed = sqlstate(app, "SELECT thread_id FROM auth.attach_run(%s)", (run_row[0],))
        app.rollback()
        authorizer.execute("SELECT auth.revoke_run(%s)", (run_row[0],))
        authorizer.commit()
        revoked_attach = sqlstate(app, "SELECT thread_id FROM auth.attach_run(%s)", (run_row[0],))
        admin.execute("UPDATE auth.run_authorization SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE run_id = %s", (other_row[0],))
        expired_attach = sqlstate(app, "SELECT thread_id FROM auth.attach_run(%s)", (other_row[0],))
        missing_attach = sqlstate(app, "SELECT thread_id FROM auth.attach_run(%s)", (str(uuid.uuid4()),))
        record(lifecycle, "attach-idempotent-and-rejected", first == "thread-a" and second_attach == "thread-a" and context_count == 1 and different == "55000" and mixed == "55000" and revoked_attach == "28000" and expired_attach == "28000" and missing_attach == "28000", {"different": different, "mixed": mixed, "revoked": revoked_attach, "expired": expired_attach})
        user_expire = issue_expire(authorizer, "day71-expire-user", TA, UA1, 10)
        planted = sqlstate(admin, "INSERT INTO auth.expire_grant (grant_id, request_id, tenant_id, actor_id, action, batch_limit, allow_tenant_read, expires_at) VALUES (gen_random_uuid(), 'day71-direct-read', %s, %s, 'memory_expire_due', 1, true, pg_catalog.clock_timestamp() + interval '1 minute')", (TA, SYSTEM))
        batch = issue_expire(authorizer, "day71-expire-batch", TA, SYSTEM, 101)
        expire = issue_expire(authorizer, "day71-expire", TA, SYSTEM, 100)
        record(lifecycle, "expire-constraints", user_expire.get("sqlstate") == "22023" and planted == "23514" and batch.get("sqlstate") == "22023" and expire.get("outcome") == "issued", {"user": user_expire.get("sqlstate"), "direct": planted, "batch": batch.get("sqlstate")})
        barrier = threading.Barrier(2)
        slots: list[dict[str, object]] = [{}, {}]

        def same_worker(index: int) -> None:
            connection = connect_shadow("agent_authorizer", authorizer_password, autocommit=True)
            try:
                barrier.wait(5)
                slots[index] = issue_memory(connection, "day71-race-same", TA, UA1, "memory_list_user", "user", False, False)
            finally:
                connection.close()

        threads = [threading.Thread(target=same_worker, args=(index,)) for index in (0, 1)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(15)
        outcomes = sorted(str(item.get("outcome")) for item in slots)
        record(lifecycle, "concurrent-same-claims", outcomes == ["issued", "reused"] and len({item.get("grant_id") for item in slots}) == 1, {"outcomes": outcomes})
        record(lifecycle, "concurrent-different-and-cross-kind", issue_memory(authorizer, "day71-race-same", TB, UA1, "memory_list_user", "user", False, False).get("sqlstate") == "23505" and issue_run(authorizer, "day71-race-same", TA, UA1, "thread-a").get("sqlstate") == "23505" and issue_expire(authorizer, "day71-race-same", TA, SYSTEM, 1).get("sqlstate") == "23505", {})
        planted_grant = str(uuid.uuid4())
        admin.execute("INSERT INTO auth.authorization_grant (grant_id, request_id, tenant_id, actor_id, action, resource_type, scope, allow_tenant_read, allow_tenant_write, expires_at) VALUES (%s, 'day71-planted', %s, %s, 'memory_list_user', 'memory', 'user', false, false, pg_catalog.clock_timestamp() + interval '1 minute')", (planted_grant, TA, UA1))
        collision = issue_memory(authorizer, "day71-collision", TA, UA1, "memory_list_user", "user", False, False, grant_id=planted_grant)
        collision_request = admin.execute("SELECT count(*) FROM auth.authorization_request WHERE request_id = 'day71-collision'").fetchone()[0]
        record(lifecycle, "grant-id-collision-not-success", collision.get("sqlstate") == "23505" and collision.get("message") == "grant id already used" and collision_request == 0, {"message": collision.get("message")})
        holder_connection = connect_shadow("agent_authorizer", authorizer_password)
        held = holder_connection.execute(
            """
            SELECT grant_id::text, outcome FROM auth.issue_memory_grant(
                gen_random_uuid(), 'day71-rollback-winner', %s, %s, 'memory_list_user', 'memory', NULL, 'user', false, false, NULL, NULL, NULL,
                pg_catalog.clock_timestamp() + interval '2 minutes')
            """,
            (TA, UA1),
        ).fetchone()
        box: dict[str, object] = {}

        def waiter() -> None:
            connection = connect_shadow("agent_authorizer", authorizer_password, autocommit=True)
            try:
                connection.execute("SET lock_timeout = '8s'")
                box["result"] = issue_memory(connection, "day71-rollback-winner", TA, UA1, "memory_list_user", "user", False, False)
            finally:
                connection.close()

        waiter_thread = threading.Thread(target=waiter)
        waiter_thread.start()
        time.sleep(0.4)
        holder_connection.rollback()
        holder_connection.close()
        waiter_thread.join(12)
        record(lifecycle, "winner-rollback-then-issued", held[1] == "issued" and box.get("result", {}).get("outcome") == "issued", {"waiter": box.get("result", {}).get("outcome")})
        fresh = issue_memory(authorizer, "day71-refresh", TA, UA1, "memory_list_user", "user", False, False)
        before_expiry = admin.execute("SELECT expires_at FROM auth.authorization_grant WHERE grant_id = %s", (fresh["grant_id"],)).fetchone()[0]
        same_window = issue_memory(authorizer, "day71-refresh", TA, UA1, "memory_list_user", "user", False, False)
        after_same = admin.execute("SELECT expires_at FROM auth.authorization_grant WHERE grant_id = %s", (fresh["grant_id"],)).fetchone()[0]
        admin.execute("UPDATE auth.authorization_grant SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE grant_id = %s", (fresh["grant_id"],))
        refreshed = issue_memory(authorizer, "day71-refresh", TA, UA1, "memory_list_user", "user", False, False)
        after_refresh = admin.execute("SELECT expires_at FROM auth.authorization_grant WHERE grant_id = %s", (fresh["grant_id"],)).fetchone()
        record(lifecycle, "unconsumed-expiry-refresh", same_window.get("outcome") == "reused" and before_expiry == after_same and refreshed.get("outcome") == "reused" and refreshed.get("grant_id") == fresh.get("grant_id") and after_refresh[0] > after_same, {"outcome": refreshed.get("outcome")})
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (fresh["grant_id"],))
        app.commit()
        record(lifecycle, "consumed-not-restored", issue_memory(authorizer, "day71-refresh", TA, UA1, "memory_list_user", "user", False, False).get("outcome") == "consumed", {})
        ticket_run = issue_run(authorizer, "day71-ticket", TA, UA1, "thread-ticket")
        with app.transaction():
            ticket_run_id = app.execute("SELECT run_id::text FROM auth.consume_run_grant(%s)", (ticket_run["grant_id"],)).fetchone()[0]
        app.commit()
        app.execute("SELECT thread_id FROM auth.attach_run(%s)", (ticket_run_id,))
        mismatch = app.execute("SELECT tenant_id::text FROM auth.current_context()").fetchone()[0] != TB
        app.rollback()
        with app.transaction():
            empty_after_rollback = app.execute("SELECT count(*) FROM auth.current_context()").fetchone()[0]
        app.rollback()
        record(lifecycle, "ticket-mismatch-rollback", mismatch and empty_after_rollback == 0, {"empty": empty_after_rollback})
        admin.execute("SET ROLE agent_auth_grant_owner")
        retired_now = admin.execute("SELECT auth.cleanup_retired_requests()").fetchone()[0]
        admin.execute("RESET ROLE")
        held_ledger = issue_memory(authorizer, "day72-ledger-held", TA, UA1, "memory_list_user", "user", False, False)
        old = issue_memory(authorizer, "day72-ledger-old", TA, UA1, "memory_list_user", "user", False, False)
        young = issue_memory(authorizer, "day72-ledger-young", TA, UA1, "memory_list_user", "user", False, False)
        admin.execute("UPDATE auth.authorization_request SET created_at = pg_catalog.clock_timestamp() - interval '31 days' WHERE request_id = 'day72-ledger-held'")
        admin.execute("SET ROLE agent_auth_grant_owner")
        retired_held = admin.execute("SELECT auth.cleanup_retired_requests()").fetchone()[0]
        admin.execute("RESET ROLE")
        held_status = admin.execute("SELECT status FROM auth.authorization_request WHERE request_id = 'day72-ledger-held'").fetchone()[0]
        admin.execute("UPDATE auth.authorization_request SET created_at = pg_catalog.clock_timestamp() - interval '31 days' WHERE request_id IN ('day72-ledger-held', 'day72-ledger-old')")
        admin.execute("UPDATE auth.authorization_request SET created_at = pg_catalog.clock_timestamp() - interval '29 days' WHERE request_id = 'day72-ledger-young'")
        admin.execute("UPDATE auth.authorization_grant SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE request_id IN ('day72-ledger-held', 'day72-ledger-old', 'day72-ledger-young')")
        admin.execute("SET ROLE agent_auth_grant_owner")
        admin.execute("SELECT auth.cleanup_expired_grants()")
        retired_later = admin.execute("SELECT auth.cleanup_retired_requests()").fetchone()[0]
        admin.execute("RESET ROLE")
        held_left = admin.execute("SELECT count(*) FROM auth.authorization_request WHERE request_id = 'day72-ledger-held'").fetchone()[0]
        old_left = admin.execute("SELECT count(*) FROM auth.authorization_request WHERE request_id = 'day72-ledger-old'").fetchone()[0]
        young_row = admin.execute("SELECT status, grant_id::text FROM auth.authorization_request WHERE request_id = 'day72-ledger-young'").fetchone()
        young_grants = admin.execute("SELECT count(*) FROM auth.authorization_grant WHERE request_id = 'day72-ledger-young'").fetchone()[0]
        young_retry = issue_memory(authorizer, "day72-ledger-young", TA, UA1, "memory_list_user", "user", False, False)
        old_retry = issue_memory(authorizer, "day72-ledger-old", TA, UA1, "memory_list_user", "user", False, False)
        old_grants = admin.execute("SELECT count(*) FROM auth.authorization_grant WHERE request_id = 'day72-ledger-old'").fetchone()[0]
        record(lifecycle, "ledger-retained-30-days", retired_now == 0 and retired_held == 0 and held_status == "issued" and held_left == 0 and old_left == 0 and young_row[0] == "terminated" and young_grants == 0 and young_retry.get("outcome") == "terminated" and young_retry.get("grant_id") == young_row[1] and old_retry.get("outcome") == "issued" and old_retry.get("grant_id") != old.get("grant_id") and old_grants == 1 and retired_later == 2, {"held_status": held_status, "young": young_retry.get("outcome"), "old": old_retry.get("outcome"), "retired": retired_later, "held_grant": held_ledger.get("grant_id")})
        open_grant = issue_memory(authorizer, "day71-open-context", TA, UA1, "memory_list_user", "user", False, False)
        holder = connect_shadow("agent_app", app_passwords["agent_app"])
        holder.execute("SELECT auth.consume_grant(%s)", (open_grant["grant_id"],))
        open_xid = holder.execute("SELECT xact_id::text FROM auth.current_context()").fetchone()[0]
        admin.execute("SET ROLE agent_auth_context_owner")
        removed_while_open = admin.execute("SELECT auth.cleanup_finished_contexts()").fetchone()[0]
        admin.execute("RESET ROLE")
        visible_to_holder = holder.execute("SELECT count(*) FROM auth.current_context()").fetchone()[0]
        invisible_to_other = admin.execute("SELECT count(*) FROM auth.transaction_context WHERE xact_id::text = %s", (open_xid,)).fetchone()[0]
        holder.commit()
        holder.close()
        admin.execute("SET ROLE agent_auth_context_owner")
        removed_after_commit = admin.execute("SELECT auth.cleanup_finished_contexts()").fetchone()[0]
        admin.execute("RESET ROLE")
        still_after = admin.execute("SELECT count(*) FROM auth.transaction_context WHERE xact_id::text = %s", (open_xid,)).fetchone()[0]
        app_cleanup = sqlstate(app, "SELECT auth.cleanup_finished_contexts()")
        record(lifecycle, "cleanup-skips-open-transaction", visible_to_holder == 1 and invisible_to_other == 0 and still_after == 0 and app_cleanup == "42501", {"holder": visible_to_holder, "other_session": invisible_to_other, "removed_open": removed_while_open, "after": still_after, "removed_after": removed_after_commit, "app": app_cleanup})
        fk_run = issue_run(authorizer, "day71-fk", TA, UA1, "thread-fk")
        with app.transaction():
            fk_row = app.execute("SELECT run_id::text FROM auth.consume_run_grant(%s)", (fk_run["grant_id"],)).fetchone()[0]
        app.commit()
        admin.execute("UPDATE auth.run_authorization SET expires_at = pg_catalog.clock_timestamp() - interval '2 days' WHERE run_id = %s", (fk_row,))
        admin.execute("SET ROLE agent_auth_run_owner")
        blocked_runs = admin.execute("SELECT auth.cleanup_finished_runs()").fetchone()[0]
        admin.execute("RESET ROLE")
        direct_delete = sqlstate(admin, "DELETE FROM auth.run_authorization WHERE run_id = %s", (fk_row,))
        admin.execute("DELETE FROM auth.transaction_context WHERE run_id = %s", (fk_row,))
        admin.execute("SET ROLE agent_auth_run_owner")
        removed_runs = admin.execute("SELECT auth.cleanup_finished_runs()").fetchone()[0]
        admin.execute("RESET ROLE")
        record(lifecycle, "cleanup-respects-run-fk", blocked_runs == 0 and direct_delete == "23503" and removed_runs == 1, {"blocked": blocked_runs, "direct": direct_delete, "removed": removed_runs})
        report["lifecycle"] = lifecycle
        try:
            lifecycle_checks(admin, authorizer, app, app_passwords, admin_password, lifecycle, issue_memory, issue_run, issue_expire, sqlstate, connect_shadow, record, TA, UA1, UA2, SYSTEM, A1, ADMIN)
        except Exception as exc:
            report["lifecycle_error"] = " ".join(str(exc).split())[-800:]
            authorizer.rollback()
            app.rollback()
        members = admin.execute(
            """
            SELECT member.rolname, granted.rolname
            FROM pg_auth_members AS membership
            JOIN pg_roles AS member ON member.oid = membership.member
            JOIN pg_roles AS granted ON granted.oid = membership.roleid
            WHERE member.rolname = ANY(%s) OR granted.rolname = ANY(%s)
            """,
            (list(FORMAL) + ["agent_app", "agent_migrator", "business_app"], list(FORMAL) + ["agent_app", "agent_migrator", "business_app"]),
        ).fetchall()
        record(lifecycle, "no-role-memberships", members == [], {"members": [list(row) for row in members]})

        old_statements = [statement for statement in split_sql((HERE / "006_add_memory_context_policies.sql").read_text(encoding="utf-8")) if statement.startswith("CREATE POLICY memory_item_context") or statement.startswith("CREATE POLICY memory_audit_context")]
        for statement in old_statements:
            admin.execute(statement)
        old_get = issue_memory(authorizer, "day74-repro", TA, UA1, "memory_get", None, False, False, A1)
        reproduced = context_labels(app, old_get["grant_id"], (TB, UB1, "on", "on"))
        report["day74_reproduction"] = {"rows": reproduced, "matches_day74": reproduced == ["memory-A1", "memory-B1", "memory-B2"]}
        for policy, table in (
            ("memory_item_context_select", "agent.memory_item"),
            ("memory_item_context_insert", "agent.memory_item"),
            ("memory_item_context_update", "agent.memory_item"),
            ("memory_audit_context", "agent.memory_audit"),
        ):
            admin.execute(psycopg.sql.SQL("DROP POLICY {} ON {}").format(psycopg.sql.Identifier(policy), psycopg.sql.SQL(table)))
        psql(port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\nSELECT pg_catalog.set_config('auth.memory_policy_basis', 'plan-2.3-dispatch', false);\n\\ir /draft/apply_memory_phase_a.sql\n")
        attacks: list[dict[str, object]] = []
        get_a1 = issue_memory(authorizer, "row-get-a1", TA, UA1, "memory_get", None, False, False, A1)
        forged_tenant = context_labels(app, get_a1["grant_id"], (TB, UB1, "on", "on"))
        record(attacks, "forged-tenant-b-cannot-read-b", forged_tenant == ["memory-A1"], {"rows": forged_tenant, "sqlstate": None if isinstance(forged_tenant, list) else forged_tenant})
        forged_user = context_labels(app, get_a1["grant_id"], (TA, UA2, "off", "off"))
        record(attacks, "forged-user-a2-cannot-read-a3", forged_user == ["memory-A1"], {"rows": forged_user})
        forged_flags = context_labels(app, get_a1["grant_id"], (TA, UA1, "on", "on"))
        record(attacks, "tenant-flags-cannot-expand-get", forged_flags == ["memory-A1"], {"rows": forged_flags})
        wrong = issue_memory(authorizer, "row-wrong-resource", TA, UA1, "memory_get", None, False, False, B1)
        wrong_rows = context_labels(app, wrong["grant_id"], (TA, UA1, "off", "off"))
        record(attacks, "wrong-memory-id-does-not-fall-back", wrong_rows == [], {"rows": wrong_rows})
        tenant_list = issue_memory(authorizer, "row-list-tenant", TA, TADM, "memory_list_tenant", "tenant", True, False)
        tenant_rows = context_labels(app, tenant_list["grant_id"], (TA, UA1, "off", "off"))
        record(attacks, "tenant-list-does-not-fall-back-to-user-guc", tenant_rows == ["memory-A4"], {"rows": tenant_rows})
        bad_version = issue_memory(authorizer, "row-bad-version", TA, UA1, "memory_update", None, False, True, A1, 9)
        version_rows = context_labels(app, bad_version["grant_id"], (TA, UA1, "off", "off"))
        record(attacks, "version-mismatch-does-not-fall-back", version_rows == [], {"rows": version_rows})
        report["attacks"] = attacks
        attack_failed = any(not item["passed"] for item in attacks)
        report["attack_failed"] = attack_failed
        modes: list[dict[str, object]] = []
        acl: list[dict[str, object]] = []
        if not attack_failed:
            guc_a1 = guc_labels(app, TA, UA1, "off", "off")
            guc_read = guc_labels(app, TA, UA1, "on", "off")
            guc_a2 = guc_labels(app, TA, UA2, "off", "off")
            record(modes, "guc-user-a1", guc_a1 == ["memory-A1", "memory-A2"], {"rows": guc_a1})
            record(modes, "guc-tenant-read", guc_read == ["memory-A1", "memory-A2", "memory-A4"], {"rows": guc_read})
            record(modes, "guc-user-a2", guc_a2 == ["memory-A3"], {"rows": guc_a2})
            record(modes, "guc-no-tenant-b", "memory-B1" not in guc_read and "memory-B2" not in guc_labels(app, TA, UA1, "on", "on"), {})
            list_user = issue_memory(authorizer, "row-list-user", TA, UA1, "memory_list_user", "user", False, False)
            visible = issue_memory(authorizer, "row-list-visible", TA, UA1, "memory_list_visible", None, True, False)
            update_a1 = issue_memory(authorizer, "row-update-a1", TA, UA1, "memory_update", None, False, True, A1, 1)
            archive_a1 = issue_memory(authorizer, "row-archive-a1", TA, UA1, "memory_archive", None, False, True, A1, 1)
            delete_a1 = issue_memory(authorizer, "row-delete-a1", TA, UA1, "memory_delete", None, False, True, A1, 1)
            record(modes, "context-get-a1", context_labels(app, get_a1["grant_id"]) == ["memory-A1"], {"rows": context_labels(app, get_a1["grant_id"])})
            user_rows = context_labels(app, list_user["grant_id"])
            record(modes, "context-list-user", user_rows == ["memory-A1", "memory-A2"], {"rows": user_rows})
            shared_rows = context_labels(app, tenant_list["grant_id"])
            record(modes, "context-list-tenant", shared_rows == ["memory-A4"], {"rows": shared_rows})
            visible_rows = context_labels(app, visible["grant_id"])
            record(modes, "context-list-visible", visible_rows == ["memory-A1", "memory-A2", "memory-A4"], {"rows": visible_rows})
            record(modes, "update-cannot-touch-a2", affected(app, update_a1["grant_id"], "UPDATE agent.memory_item SET content = 'changed', version = version + 1, status = 'active', updated_by = %s WHERE id = %s", (UA1, A2)) == 0, {})
            record(modes, "archive-cannot-touch-a2", affected(app, archive_a1["grant_id"], "UPDATE agent.memory_item SET status = 'archived', version = version + 1, updated_by = %s WHERE id = %s", (UA1, A2)) == 0, {})
            record(modes, "delete-cannot-touch-a2", affected(app, delete_a1["grant_id"], "UPDATE agent.memory_item SET status = 'deleted', content = '', metadata = '{}'::jsonb, deleted_at = now(), version = version + 1, updated_by = %s WHERE id = %s", (UA1, A2)) == 0, {})
            record(modes, "version-mismatch-affects-zero", affected(app, bad_version["grant_id"], "UPDATE agent.memory_item SET content = 'changed', version = version + 1, updated_by = %s WHERE id = %s", (UA1, A1)) == 0, {})
            forged_admin = issue_memory(authorizer, "row-forged-admin", TA, UA1, "memory_list_user", "user", True, True)
            record(modes, "ordinary-user-cannot-claim-tenant-flags", forged_admin.get("sqlstate") == "22023", {"sqlstate": forged_admin.get("sqlstate")})
            stale = issue_memory(authorizer, "row-stale", TA, UA1, "memory_get", None, False, False, A1)
            admin.execute("UPDATE auth.authorization_grant SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE grant_id = %s", (stale["grant_id"],))
            stale_state = sqlstate(app, "SELECT auth.consume_grant(%s)", (stale["grant_id"],))
            record(modes, "expired-consume-rejected", stale_state == "28000", {"sqlstate": stale_state})
            record(modes, "guc-after-expired-consume-is-old-mode", guc_labels(app, TA, UA1, "off", "off") == ["memory-A1", "memory-A2"], {"rows": guc_labels(app, TA, UA1, "off", "off")})
            revoked_row = issue_memory(authorizer, "row-revoked", TA, UA1, "memory_get", None, False, False, A1)
            authorizer.execute("SELECT auth.revoke_unconsumed_grant(%s)", (revoked_row["grant_id"],))
            authorizer.commit()
            revoked_state = sqlstate(app, "SELECT auth.consume_grant(%s)", (revoked_row["grant_id"],))
            record(modes, "revoked-consume-rejected", revoked_state == "28000", {"sqlstate": revoked_state})
            record(modes, "guc-after-revoked-consume-is-old-mode", guc_labels(app, TA, UA1, "off", "off") == ["memory-A1", "memory-A2"], {})
            record(acl, "app-cannot-issue", sqlstate(app, "SELECT auth.issue_memory_grant(gen_random_uuid(), 'app-issue', %s, %s, 'memory_list_user', 'memory', NULL, 'user', false, false, NULL, NULL, NULL, pg_catalog.clock_timestamp() + interval '1 minute')", (TA, UA1)) == "42501", {})
            record(acl, "app-cannot-update-grant", sqlstate(app, "UPDATE auth.authorization_grant SET action = 'memory_delete'") == "42501", {})
            record(acl, "app-cannot-delete-context", sqlstate(app, "DELETE FROM auth.transaction_context") == "42501", {})
            record(acl, "authorizer-cannot-consume", sqlstate(authorizer, "SELECT auth.consume_grant(%s)", (get_a1["grant_id"],)) == "42501", {})
            record(acl, "business-no-auth-usage", sqlstate(business, "SELECT count(*) FROM auth.authorization_request") == "42501", {})
            record(acl, "public-no-execute", sqlstate(public_probe, "SELECT auth.current_context()") == "42501", {})
            owners = admin.execute("SELECT count(*) FROM pg_roles WHERE rolname = ANY(%s) AND NOT rolcanlogin AND NOT rolsuper AND NOT rolbypassrls AND NOT rolcreaterole AND NOT rolinherit", (list(FORMAL[:4]),)).fetchone()[0]
            definers = admin.execute("SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'auth' AND p.prosecdef AND p.proconfig::text LIKE '%search_path=pg_catalog%'").fetchone()[0]
            public_execute = admin.execute("SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'auth' AND has_function_privilege('public', p.oid, 'EXECUTE')").fetchone()[0]
            record(acl, "owners-and-definer-functions", owners == 4 and definers == 23 and public_execute == 0, {"owners": owners, "definers": definers, "public_execute": public_execute})
        report["modes"] = modes
        report["acl"] = acl
        rollback: dict[str, object] = {}
        ids_mid = labels(admin.execute("SELECT id::text FROM agent.memory_item").fetchall())
        rollback["memory_ids_unchanged"] = ids_mid == ids_before
        psql(port, admin_password, confirm("restore-guc", "rollback_memory_policies.sql"))
        rollback["guc_rows_after_restore"] = guc_labels(app, TA, UA1, "off", "off")
        rollback["context_policies"] = admin.execute("SELECT count(*) FROM pg_policy WHERE polname LIKE '%context%'").fetchone()[0]
        for table in ("transaction_context", "run_authorization", "authorization_grant", "run_grant", "expire_grant", "authorization_request"):
            admin.execute(psycopg.sql.SQL("DELETE FROM auth.{}").format(psycopg.sql.Identifier(table)))
        psql(port, admin_password, confirm("formal-authorization-rollback", "rollback_phase1.sql"))
        rollback["auth_schema"] = admin.execute("SELECT to_regnamespace('auth')").fetchone()[0]
        rollback["formal_roles"] = [row[0] for row in admin.execute("SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)", (list(FORMAL),)).fetchall()]
        rollback["memory_ids"] = labels(admin.execute("SELECT id::text FROM agent.memory_item").fetchall())
        rollback["audit_rows"] = admin.execute("SELECT count(*) FROM agent.memory_audit").fetchone()[0]
        rollback["checkpoint_rows"] = admin.execute("SELECT count(*) FROM agent.checkpoints").fetchone()[0]
        rollback["contract_rows"] = admin.execute("SELECT count(*) FROM business.contract").fetchone()[0]
        rollback["proto_role"] = admin.execute("SELECT rolname FROM pg_roles WHERE rolname = 'agent_auth_proto_keep'").fetchone()[0]
        report["rollback"] = rollback
        authorizer.close()
        app.close()
        business.close()
        public_probe.close()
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
    lifecycle_rows = report.get("lifecycle", [])
    report["lifecycle_summary"] = {
        "executed": len(lifecycle_rows) if isinstance(lifecycle_rows, list) else 0,
        "passed": sum(1 for item in lifecycle_rows if item.get("passed")) if isinstance(lifecycle_rows, list) else 0,
        "failed": sum(1 for item in lifecycle_rows if not item.get("passed")) if isinstance(lifecycle_rows, list) else 0,
        "not_executed": len(NOT_EXECUTED),
    }
    text = json.dumps(report, indent=2, default=str)
    for secret in hidden:
        text = text.replace(secret, "***")
    (HERE / "day75_results.json").write_text(text, encoding="utf-8")
    print(text)
    return 0 if error is None and report["production_unchanged"] and not report.get("attack_failed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
