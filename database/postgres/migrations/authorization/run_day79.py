"""Day79 fail-closed check on an independent authorization shadow.

The raw psycopg connection reproduces the savepoint downgrade. The production
pool class must reject later statements. This script does not change production
data, does not apply phase B, and does not apply 009.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import psycopg
from psycopg.pq import TransactionStatus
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
CONTAINER = "enterprise-agent-day79-auth-shadow"
VOLUME = "day79_auth_shadow_data"
DB = "day79_auth_shadow"
ADMIN = "day79_admin"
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
DUE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11"
FUTURE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa14"
TENANT_ROW = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa12"
SEED_SHA = "ab" * 32
ROLLED = "synthetic-should-roll-back"
ROLLED_SHA = hashlib.sha256(ROLLED.encode("utf-8")).hexdigest()
UPDATED = "synthetic-updated-a1"
UPDATED_SHA = hashlib.sha256(UPDATED.encode("utf-8")).hexdigest()
FORMAL = (
    "agent_auth_owner", "agent_auth_grant_owner", "agent_auth_context_owner",
    "agent_auth_run_owner", "agent_authorizer",
)
PROTECTED_VOLUMES = (
    PRODUCTION_VOLUME, "day72_auth_shadow_data", "day73_auth_migration_data",
    "day74_auth_shadow_data", "day75_auth_shadow_data", "day76_auth_shadow_data",
    "day77_auth_shadow_data", "day78_auth_shadow_data",
)


def choose_port() -> int:
    for port in (55504, 55505, 55506):
        probe = socket.socket()
        probe.settimeout(0.5)
        busy = probe.connect_ex(("127.0.0.1", port)) == 0
        probe.close()
        if not busy:
            return port
    raise RuntimeError("ports 55504-55506 are all in use")


def connect(password: str, user: str, port: int, autocommit: bool = False) -> psycopg.Connection:
    if port == PRODUCTION_PORT:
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
    if port == PRODUCTION_PORT or DB in {"enterprise", "day71_auth_shadow", "day72_auth_shadow", "day73_auth_migration", "day74_auth_shadow", "day75_auth_shadow", "day76_auth_shadow", "day77_auth_shadow", "day78_auth_shadow"}:
        raise RuntimeError("refusing a protected database")
    existing = subprocess.run(["docker", "ps", "-a", "--filter", f"name=^{CONTAINER}$", "--format", "{{.Names}}"], capture_output=True, text=True, check=True)
    if CONTAINER in existing.stdout.split():
        subprocess.run(["docker", "rm", "-f", CONTAINER], check=True, capture_output=True)
    volumes = subprocess.run(["docker", "volume", "ls", "--format", "{{.Name}}"], capture_output=True, text=True, check=True).stdout.split()
    for required in PROTECTED_VOLUMES:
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
    raise RuntimeError("day79 shadow did not become ready")


def psql(port: int, admin_password: str, script: str, variables: dict[str, str] | None = None) -> None:
    local = HERE / "_day79_driver.sql"
    local.write_text(script, encoding="utf-8")
    try:
        subprocess.run(["docker", "exec", CONTAINER, "mkdir", "-p", "/draft"], check=True, capture_output=True)
        subprocess.run(["docker", "cp", str(HERE) + "/.", f"{CONTAINER}:/draft"], check=True, capture_output=True)
        arguments = ["docker", "exec", "-e", f"PGPASSWORD={admin_password}", CONTAINER, "psql", "-U", ADMIN, "-d", DB, "-v", "ON_ERROR_STOP=1"]
        for key, value in (variables or {}).items():
            arguments.extend(["-v", f"{key}={value}"])
        arguments.extend(["-f", "/draft/_day79_driver.sql"])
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


def seed(admin: psycopg.Connection) -> None:
    admin.execute(
        """
        INSERT INTO agent.memory_item (
            id, tenant_id, user_id, scope, memory_type, content, source, confidence,
            status, created_by, version, metadata, content_sha256, expires_at
        ) VALUES
        (%s, %s, %s, 'user', 'preference', 'synthetic-personal-a1', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, NULL),
        (%s, %s, %s, 'user', 'preference', 'synthetic-personal-a2', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, NULL),
        (%s, %s, %s, 'user', 'preference', 'synthetic-personal-a3', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, NULL),
        (%s, %s, %s, 'user', 'preference', 'synthetic-personal-b1', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, NULL),
        (%s, %s, %s, 'user', 'preference', 'synthetic-due-user', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, now() - interval '1 hour'),
        (%s, %s, %s, 'user', 'preference', 'synthetic-future', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, now() + interval '2 days'),
        (%s, %s, NULL, 'tenant', 'preference', 'synthetic-tenant', 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, NULL)
        """,
        (
            A1, TA, UA1, UA1, SEED_SHA,
            A2, TA, UA1, UA1, SEED_SHA,
            A3, TA, UA2, UA2, SEED_SHA,
            B1, TB, UB1, UB1, SEED_SHA,
            DUE, TA, UA1, UA1, SEED_SHA,
            FUTURE, TA, UA1, UA1, SEED_SHA,
            TENANT_ROW, TA, TADM, SEED_SHA,
        ),
    )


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


def issue_expire(connection: psycopg.Connection, request: str) -> str:
    row = connection.execute(
        """
        SELECT grant_id::text FROM auth.issue_expire_grant(
            gen_random_uuid(), %s, %s, %s, 10, pg_catalog.clock_timestamp() + interval '2 minutes')
        """,
        (request, TA, SYSTEM),
    ).fetchone()
    return row[0]


def bind_guc(connection, tenant: str, actor: str) -> None:
    connection.execute(
        """
        SELECT set_config('app.tenant_id', %s, true),
               set_config('app.actor_id', %s, true),
               set_config('app.tenant_memory_read', 'off', true),
               set_config('app.tenant_memory_write', 'off', true)
        """,
        (tenant, actor),
    )


def ids_of(connection) -> list[str]:
    return [row[0] for row in connection.execute("SELECT id::text FROM agent.memory_item ORDER BY 1").fetchall()]


def content_of(admin: psycopg.Connection, memory_id: str) -> tuple[str, int, str]:
    row = admin.execute("SELECT content, version, status FROM agent.memory_item WHERE id = %s", (memory_id,)).fetchone()
    return row[0], row[1], row[2]


def attempt(connection, sql: str, params: tuple = ()) -> dict[str, object]:
    try:
        cursor = connection.execute(sql, params)
        return {"ok": True, "rows": cursor.rowcount}
    except AuthorizationTransactionFailed as exc:
        return {"ok": False, "error": "AuthorizationTransactionFailed", "sqlstate": exc.sqlstate}
    except psycopg.Error as exc:
        return {"ok": False, "error": "psycopg.Error", "sqlstate": exc.sqlstate}


def tx_status(connection) -> str:
    return TransactionStatus(connection.pgconn.transaction_status).name


def main() -> int:
    port = choose_port()
    env = load_env(ROOT / ".env")
    before = production_snapshot(env)
    admin_password = secrets.token_urlsafe(24)
    authorizer_password = secrets.token_urlsafe(24)
    app_password = secrets.token_urlsafe(18)
    hidden = [admin_password, authorizer_password, app_password, env.get("POSTGRES_PASSWORD", "")]
    ensure_shadow(port, admin_password)
    wait_ready(port, admin_password)
    admin = connect(admin_password, ADMIN, port, autocommit=True)
    identity = admin.execute("SELECT system_identifier::text FROM pg_control_system()").fetchone()[0]
    if identity == before["system_identifier"] or admin.info.dbname != DB:
        raise RuntimeError("shadow identity matches production or the wrong database")
    results: list[dict[str, object]] = []
    error = None

    def record(name: str, passed: bool, detail: object, kind: str) -> None:
        results.append({"id": name, "passed": bool(passed), "kind": kind, "detail": detail})

    pool: ConnectionPool | None = None
    try:
        install_structure(admin, {"agent_app": app_password, "agent_migrator": secrets.token_urlsafe(18), "business_app": secrets.token_urlsafe(18)})
        seed(admin)
        psql(port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\n\\ir /draft/001_create_authorization_roles.sql\n", {"auth_authorizer_password": authorizer_password, "rotate_authorizer_password": "no"})
        psql(port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\n\\ir /draft/apply_phase1.sql\n")
        psql(port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\nSELECT pg_catalog.set_config('auth.memory_policy_basis', 'plan-2.3-dispatch', false);\n\\ir /draft/apply_memory_phase_a.sql\n")
        authorizer = connect(authorizer_password, "agent_authorizer", port, autocommit=True)
        raw = connect(app_password, "agent_app", port)
        own = sorted([A1, A2, DUE, FUTURE])
        bind_guc(raw, TA, UA1)
        try:
            with raw.transaction():
                raw.execute("SELECT auth.consume_grant(%s)", (str(uuid.uuid4()),))
            raw_error = None
        except psycopg.Error as exc:
            raw_error = exc.sqlstate
        raw_status = tx_status(raw)
        raw_rows = ids_of(raw)
        raw.rollback()
        raw.close()
        record("raw-savepoint-attack-still-reads-guc", raw_error == "28000" and raw_status == "INTRANS" and raw_rows == own, {"sqlstate": raw_error, "status": raw_status, "rows": raw_rows}, "database")

        pool = ConnectionPool(
            f"host=127.0.0.1 port={port} dbname={DB} user=agent_app password={app_password} connect_timeout=5",
            connection_class=FailClosedConnection,
            reset=release_authorization_failure,
            min_size=1,
            max_size=1,
            timeout=10,
            open=True,
        )
        bad = str(uuid.uuid4())
        caught = None
        status_after_savepoint = None
        follow = {"ok": False, "error": "not-run"}
        with memory_transaction(pool, tenant_id=TA, actor_id=UA1, allow_tenant_read=False, allow_tenant_write=False) as connection:
            connection.execute(
                "UPDATE agent.memory_item SET content = %s, content_sha256 = %s, version = version + 1, updated_by = %s WHERE id = %s AND version = 1",
                (ROLLED, ROLLED_SHA, UA1, A2),
            )
            try:
                with connection.transaction():
                    connection.execute("SELECT auth.consume_grant(%s)", (bad,))
            except psycopg.Error as exc:
                caught = exc.sqlstate
            else:
                caught = None
            status_after_savepoint = tx_status(connection)
            connection.authorization_failure = None
            follow = attempt(connection, "SELECT id::text FROM agent.memory_item WHERE id = %s", (A1,))
            if follow["ok"]:
                raise RuntimeError("poisoned transaction returned rows")
        record("savepoint-rollback-does-not-clear-failure", False, {"note": "memory_transaction committed"}, "database")
    except AuthorizationTransactionFailed as exc:
        record(
            "savepoint-rollback-does-not-clear-failure",
            caught == "28000" and status_after_savepoint == "INTRANS" and follow["error"] == "AuthorizationTransactionFailed" and content_of(admin, A2) == ("synthetic-personal-a2", 1, "active"),
            {"consume": caught, "db_status": status_after_savepoint, "follow": follow, "commit": exc.sqlstate, "a2": content_of(admin, A2)},
            "database",
        )
    except Exception as exc:
        error = " ".join(str(exc).split())
        for secret in hidden:
            error = error.replace(secret, "***")
    else:
        if not any(item["id"] == "savepoint-rollback-does-not-clear-failure" for item in results):
            record("savepoint-rollback-does-not-clear-failure", False, {"note": "commit was not rejected"}, "database")

    if error is None and pool is not None:
        try:
            operations: dict[str, object] = {}
            with memory_transaction(pool, tenant_id=TA, actor_id=UA1, allow_tenant_read=False, allow_tenant_write=False) as connection:
                def inner(grant_id: str) -> str:
                    try:
                        with connection.transaction():
                            connection.execute("SELECT auth.consume_grant(%s)", (grant_id,))
                        return "inner-ok"
                    except psycopg.Error as exc:
                        return exc.sqlstate or "error"

                def outer(grant_id: str) -> str:
                    try:
                        return inner(grant_id)
                    except AuthorizationTransactionFailed:
                        return "outer-cleared"

                operations["nested"] = outer(str(uuid.uuid4()))
                operations["memory_get"] = attempt(connection, "SELECT id::text FROM agent.memory_item WHERE id = %s", (A1,))
                operations["memory_list_user"] = attempt(connection, "SELECT id::text FROM agent.memory_item WHERE scope = 'user'")
                operations["memory_list_tenant"] = attempt(connection, "SELECT id::text FROM agent.memory_item WHERE scope = 'tenant'")
                operations["update"] = attempt(connection, "UPDATE agent.memory_item SET content = %s, content_sha256 = %s, version = version + 1, updated_by = %s WHERE id = %s", (UPDATED, UPDATED_SHA, UA1, A1))
                operations["delete"] = attempt(connection, "DELETE FROM agent.memory_item WHERE id = %s", (A1,))
                operations["commit"] = attempt_commit(connection)
            record("caught-28000-blocks-later-operations", False, operations, "database")
        except AuthorizationTransactionFailed as exc:
            blocked = all(
                isinstance(operations.get(name), dict) and operations[name]["ok"] is False and operations[name]["error"] == "AuthorizationTransactionFailed"
                for name in ("memory_get", "memory_list_user", "memory_list_tenant", "update", "delete")
            )
            record(
                "caught-28000-blocks-later-operations",
                blocked and operations.get("nested") == "28000" and isinstance(operations.get("commit"), dict) and operations["commit"]["ok"] is False and content_of(admin, A1)[0] == "synthetic-personal-a1",
                {"operations": operations, "exit": exc.sqlstate, "a1": content_of(admin, A1)},
                "database",
            )
        except Exception as exc:
            error = " ".join(str(exc).split())
            for secret in hidden:
                error = error.replace(secret, "***")

    if error is None and pool is not None:
        try:
            expired = issue_memory(authorizer, "day79-expired", TA, UA1, "memory_get", None, False, False, A1)
            admin.execute("UPDATE auth.authorization_grant SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE grant_id = %s", (expired,))
            revoked = issue_memory(authorizer, "day79-revoked", TA, UA1, "memory_get", None, False, False, A1)
            authorizer.execute("SELECT auth.revoke_unconsumed_grant(%s)", (revoked,))
            for name, grant_id in (("expired-grant", expired), ("revoked-grant", revoked)):
                outcome = closed_consume(pool, grant_id)
                record(name, outcome["consume"] == "28000" and outcome["follow"] == "AuthorizationTransactionFailed" and outcome["exit"] == "AuthorizationTransactionFailed", outcome, "database")

            valid = issue_memory(authorizer, "day79-valid-get", TA, UA1, "memory_get", None, False, False, A1)
            with memory_transaction(pool, tenant_id=TB, actor_id=UB1, allow_tenant_read=True, allow_tenant_write=True) as connection:
                first_pid = connection.execute("SELECT pg_backend_pid()").fetchone()[0]
                connection.execute("SELECT auth.consume_grant(%s)", (valid,))
                visible = ids_of(connection)
            with pool.connection() as connection:
                second_pid = connection.execute("SELECT pg_backend_pid()").fetchone()[0]
                settings = connection.execute(
                    "SELECT current_setting('app.tenant_id', true), current_setting('app.actor_id', true)"
                ).fetchone()
                context_rows = connection.execute("SELECT count(*) FROM auth.current_context()").fetchone()[0]
                probe = connection.execute("SELECT 1").fetchone()[0]
            guc_unbound = all(value in (None, "") for value in settings)
            record(
                "valid-grant-commits-and-next-checkout-is-clean",
                visible == [A1] and guc_unbound and context_rows == 0 and probe == 1 and first_pid == second_pid,
                {"visible": visible, "next_guc": settings, "context": context_rows, "same_backend": first_pid == second_pid},
                "pool",
            )

            fresh = issue_memory(authorizer, "day79-update", TA, UA1, "memory_update", None, False, True, A1, 1)
            with memory_transaction(pool, tenant_id=TA, actor_id=UA1, allow_tenant_read=False, allow_tenant_write=False) as connection:
                connection.execute("SELECT auth.consume_grant(%s)", (fresh,))
                updated_rows = connection.execute(
                    "UPDATE agent.memory_item SET content = %s, content_sha256 = %s, version = version + 1, updated_at = now(), updated_by = %s WHERE id = %s AND version = 1 AND status = 'active'",
                    (UPDATED, UPDATED_SHA, UA1, A1),
                ).rowcount
            record("regression-legal-update", updated_rows == 1 and content_of(admin, A1) == (UPDATED, 2, "active"), {"rowcount": updated_rows}, "database")

            stale = issue_memory(authorizer, "day79-stale", TA, UA1, "memory_update", None, False, True, A1, 1)
            with memory_transaction(pool, tenant_id=TA, actor_id=UA1, allow_tenant_read=False, allow_tenant_write=False) as connection:
                connection.execute("SELECT auth.consume_grant(%s)", (stale,))
                stale_rows = connection.execute(
                    "UPDATE agent.memory_item SET content = 'nope', content_sha256 = %s, version = version + 1, updated_by = %s WHERE id = %s AND version = 2 AND status = 'active'",
                    (UPDATED_SHA, UA1, A1),
                ).rowcount
            record("regression-stale-version-zero", stale_rows == 0 and content_of(admin, A1) == (UPDATED, 2, "active"), {"rowcount": stale_rows}, "database")

            listed = issue_memory(authorizer, "day79-list", TA, UA1, "memory_list_user", "user", False, False)
            with memory_transaction(pool, tenant_id=TB, actor_id=UB1, allow_tenant_read=True, allow_tenant_write=True) as connection:
                connection.execute("SELECT auth.consume_grant(%s)", (listed,))
                listed_rows = ids_of(connection)
            record("regression-list-user-isolation", B1 not in listed_rows and A3 not in listed_rows and A1 in listed_rows, {"rows": listed_rows}, "database")

            expire = issue_expire(authorizer, "day79-expire")
            with memory_transaction(pool, tenant_id=TA, actor_id=SYSTEM, allow_tenant_read=False, allow_tenant_write=False) as connection:
                connection.execute("SELECT auth.consume_expire_grant(%s)", (expire,))
                expired_ids = [row[0] for row in connection.execute(
                    """
                    UPDATE agent.memory_item
                    SET status = 'expired', version = version + 1, updated_at = now(), updated_by = %s
                    WHERE status = 'active' AND expires_at IS NOT NULL AND expires_at <= now()
                    RETURNING id::text
                    """,
                    (SYSTEM,),
                ).fetchall()]
            record(
                "regression-expire",
                expired_ids == [DUE] and content_of(admin, DUE)[2] == "expired" and content_of(admin, FUTURE)[2] == "active",
                {"ids": expired_ids, "future": content_of(admin, FUTURE)[2]},
                "database",
            )
            authorizer.close()
        except Exception as exc:
            error = " ".join(str(exc).split())
            for secret in hidden:
                error = error.replace(secret, "***")
        finally:
            pool.close()
    admin.close()
    after = production_snapshot(env)
    report = {
        "port": port,
        "shadow": {"container": CONTAINER, "volume": VOLUME, "host_port": port, "database": DB, "system_identifier": identity},
        "call_chain": {
            "python": "MemoryService uses memory_transaction. That checks out PostgresResources' psycopg pool, sets four transaction-local GUCs, and yields the connection. The pool commits on a normal exit and rolls back when the block raises. Production MemoryService does not call consume_grant.",
            "java": "AuthorizationGrantWriter only issues grants on the authorization DataSource with autocommit. It does not call consume_grant and is not used by MemoryAgentClient.",
            "database": "ROLLBACK TO SAVEPOINT removes a failed consume and any SET made after that savepoint. The database does not retain an application failure flag.",
        },
        "phase_b": "not executed",
        "checkpoint_009": "not executed",
        "redis": "not connected",
        "results": results,
        "error": error,
        "summary": {
            "executed": len(results),
            "passed": sum(1 for item in results if item["passed"]),
            "failed": sum(1 for item in results if not item["passed"]),
        },
        "production_unchanged": before == after,
        "production": {key: before[key] for key in ("system_identifier", "database", "port", "policy_count", "formal_roles", "auth", "counts")},
    }
    text = json.dumps(report, indent=2, default=str)
    for secret in hidden:
        text = text.replace(secret, "***")
    (HERE / "day79_results.json").write_text(text, encoding="utf-8")
    print(text)
    failed = report["summary"]["failed"]
    return 0 if error is None and report["production_unchanged"] and failed == 0 else 1


def attempt_commit(connection) -> dict[str, object]:
    try:
        connection.commit()
        return {"ok": True}
    except AuthorizationTransactionFailed as exc:
        return {"ok": False, "error": "AuthorizationTransactionFailed", "sqlstate": exc.sqlstate}


def closed_consume(pool: ConnectionPool, grant_id: str) -> dict[str, object]:
    outcome: dict[str, object] = {}
    try:
        with memory_transaction(pool, tenant_id=TA, actor_id=UA1, allow_tenant_read=False, allow_tenant_write=False) as connection:
            try:
                with connection.transaction():
                    connection.execute("SELECT auth.consume_grant(%s)", (grant_id,))
                outcome["consume"] = "ok"
            except psycopg.Error as exc:
                outcome["consume"] = exc.sqlstate
            follow = attempt(connection, "SELECT 1")
            outcome["follow"] = follow["error"] if not follow["ok"] else "ok"
        outcome["exit"] = "committed"
    except AuthorizationTransactionFailed:
        outcome["exit"] = "AuthorizationTransactionFailed"
    return outcome


if __name__ == "__main__":
    raise SystemExit(main())
