"""Day72 grant-lifecycle shadow. Refuses the production cluster before any DDL."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import tempfile
import threading
import time
import uuid
from multiprocessing import Process, Queue
from pathlib import Path

import psycopg
from psycopg import sql

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
JAVA = Path(r"D:\Program Files\Java\jdk-25.0.4.1+1\bin")
M2 = Path.home() / ".m2" / "repository"
JDBC_JAR = M2 / "org/postgresql/postgresql/42.7.11/postgresql-42.7.11.jar"
SPRING_JARS = [
    "org/springframework/boot/spring-boot/3.5.16/spring-boot-3.5.16.jar",
    "org/springframework/boot/spring-boot-test/3.5.16/spring-boot-test-3.5.16.jar",
    "org/springframework/spring-aop/6.2.19/spring-aop-6.2.19.jar",
    "org/springframework/spring-beans/6.2.19/spring-beans-6.2.19.jar",
    "org/springframework/spring-context/6.2.19/spring-context-6.2.19.jar",
    "org/springframework/spring-core/6.2.19/spring-core-6.2.19.jar",
    "org/springframework/spring-expression/6.2.19/spring-expression-6.2.19.jar",
    "org/springframework/spring-jcl/6.2.19/spring-jcl-6.2.19.jar",
    "org/springframework/spring-jdbc/6.2.19/spring-jdbc-6.2.19.jar",
    "org/springframework/spring-tx/6.2.19/spring-tx-6.2.19.jar",
    "org/springframework/spring-test/6.2.19/spring-test-6.2.19.jar",
    "com/zaxxer/HikariCP/6.3.3/HikariCP-6.3.3.jar",
    "org/slf4j/slf4j-api/2.0.18/slf4j-api-2.0.18.jar",
    "ch/qos/logback/logback-classic/1.5.34/logback-classic-1.5.34.jar",
    "ch/qos/logback/logback-core/1.5.34/logback-core-1.5.34.jar",
    "org/assertj/assertj-core/3.27.7/assertj-core-3.27.7.jar",
    "org/postgresql/postgresql/42.7.11/postgresql-42.7.11.jar",
]
CONTAINER = "enterprise-agent-day72-auth-shadow"
VOLUME = "day72_auth_shadow_data"
SHADOW_PORT = 55488
SHADOW_DB = "day72_auth_shadow"
SHADOW_ADMIN = "day72_admin"
TENANT_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"
TENANT_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2"
ACTOR_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11"
ACTOR_A2 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa12"
ACTOR_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbb21"
SYSTEM = "ffffffff-ffff-4fff-8fff-ffffffffff01"
ROW_A = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee71"
ROW_OTHER = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee72"
ROW_B = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee73"
ROW_DUE = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee74"
ROW_FRESH = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee75"
ROW_DUE2 = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee76"
PRODUCTION_TABLES = (
    "agent.memory_item", "agent.memory_audit", "agent.checkpoints", "agent.checkpoint_blobs",
    "agent.checkpoint_writes", "agent.thread_run", "agent.knowledge_document", "agent.knowledge_chunk",
    "agent.schema_migrations", "business.contract", "business.flyway_schema_history",
)
PRODUCTION_ROLES = ("agent_app", "agent_migrator", "business_app", "business_migrator")
LOGIN_ROLES = ("agent_authorizer", "agent_app", "agent_migrator", "business_app", "day72_public_probe")


def record(results: list[dict[str, object]], test_id: str, passed: bool, detail: object) -> None:
    results.append({"id": test_id, "passed": passed, "detail": detail})


def load_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def split_sql(script: str) -> list[str]:
    statements: list[str] = []
    buf: list[str] = []
    index = 0
    while index < len(script):
        if script.startswith("--", index):
            newline = script.find("\n", index)
            index = len(script) if newline < 0 else newline + 1
            continue
        char = script[index]
        if char == "'":
            buf.append(char)
            index += 1
            while index < len(script):
                buf.append(script[index])
                if script[index] == "'":
                    index += 1
                    break
                index += 1
            continue
        if char == "$":
            end_tag = index + 1
            while end_tag < len(script) and (script[end_tag].isalnum() or script[end_tag] == "_"):
                end_tag += 1
            if end_tag < len(script) and script[end_tag] == "$":
                tag = script[index:end_tag + 1]
                closing = script.find(tag, end_tag + 1)
                buf.append(script[index:closing + len(tag)])
                index = closing + len(tag)
                continue
        if char == ";":
            statement = "".join(buf).strip()
            if statement:
                statements.append(statement)
            buf = []
            index += 1
            continue
        buf.append(char)
        index += 1
    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements


def apply_sql(connection: psycopg.Connection, path: Path) -> None:
    for number, statement in enumerate(split_sql(path.read_text(encoding="utf-8")), start=1):
        try:
            connection.execute(statement)
        except psycopg.Error as exc:
            raise RuntimeError(f"{path.name} statement {number} failed: {exc.sqlstate} {' '.join(statement.split())[:180]}") from exc


def production_snapshot(env: dict[str, str]) -> dict[str, object]:
    connection = psycopg.connect(
        host=env.get("POSTGRES_HOST", "127.0.0.1"), port=int(env.get("POSTGRES_PORT", "5432")),
        dbname=env["POSTGRES_DB"], user=env["POSTGRES_USER"], password=env["POSTGRES_PASSWORD"],
        connect_timeout=5, autocommit=True,
    )
    connection.execute("SET default_transaction_read_only = on")
    try:
        counts = {}
        for table in PRODUCTION_TABLES:
            present = connection.execute("SELECT to_regclass(%s)", (table,)).fetchone()
            counts[table] = None if present is None or present[0] is None else connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        policies = [row[0] for row in connection.execute(
            """
            SELECT namespace.nspname || '.' || relation.relname || ':' || policy.polname
            FROM pg_policy AS policy
            JOIN pg_class AS relation ON relation.oid = policy.polrelid
            JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
            WHERE namespace.nspname IN ('agent', 'business') ORDER BY 1
            """
        ).fetchall()]
        roles = [list(row) for row in connection.execute(
            """
            SELECT rolname, rolcanlogin, rolsuper, rolbypassrls, rolcreaterole, rolinherit
            FROM pg_roles WHERE rolname = ANY(%s) OR rolname LIKE 'agent_auth%%' OR rolname = 'agent_authorizer'
            ORDER BY 1
            """,
            (list(PRODUCTION_ROLES),),
        ).fetchall()]
        schemas = [row[0] for row in connection.execute(
            """
            SELECT nspname FROM pg_namespace
            WHERE nspname IN ('auth', 'auth_proto', 'auth_shadow', 'memory_rls_shadow', 'expire_rls_shadow', 'auth_unified_shadow')
            ORDER BY 1
            """
        ).fetchall()]
        identity = connection.execute(
            "SELECT system_identifier::text, current_database(), inet_server_addr()::text, inet_server_port() FROM pg_control_system(), (SELECT inet_server_addr(), inet_server_port()) AS listener"
        ).fetchone()
        return {
            "system_identifier": identity[0], "database": identity[1], "address": identity[2], "port": identity[3],
            "counts": counts, "policies": policies, "roles": roles, "schemas": schemas,
            "read_only": True,
        }
    finally:
        connection.close()


def ensure_shadow(password: str) -> None:
    if SHADOW_PORT == 5432 or SHADOW_DB != "day72_auth_shadow" or "postgres-1" in CONTAINER:
        raise RuntimeError("refusing to use the production database")
    listed = subprocess.run(["docker", "volume", "ls", "--format", "{{.Name}}"], capture_output=True, text=True, check=True)
    existing = subprocess.run(["docker", "ps", "-a", "--filter", f"name=^{CONTAINER}$", "--format", "{{.Names}}"], capture_output=True, text=True, check=True)
    if CONTAINER in existing.stdout.split():
        inspect = subprocess.run(["docker", "inspect", CONTAINER], capture_output=True, text=True, check=True)
        if "enterprise-agent_postgres-data" in inspect.stdout or "enterprise-agent-postgres-1" in inspect.stdout:
            raise RuntimeError("shadow container is attached to the production volume")
        subprocess.run(["docker", "rm", "-f", CONTAINER], check=True, capture_output=True)
    if VOLUME in listed.stdout.split():
        subprocess.run(["docker", "volume", "rm", VOLUME], check=True, capture_output=True)
    subprocess.run([
        "docker", "run", "-d", "--name", CONTAINER,
        "-p", f"127.0.0.1:{SHADOW_PORT}:5432",
        "-e", f"POSTGRES_USER={SHADOW_ADMIN}",
        "-e", f"POSTGRES_PASSWORD={password}",
        "-e", f"POSTGRES_DB={SHADOW_DB}",
        "-v", f"{VOLUME}:/var/lib/postgresql/data",
        "pgvector/pgvector:0.8.7-pg16",
    ], check=True, capture_output=True)
    inspect = subprocess.run(["docker", "inspect", CONTAINER], capture_output=True, text=True, check=True)
    if VOLUME not in inspect.stdout or "enterprise-agent_postgres-data" in inspect.stdout:
        raise RuntimeError("shadow volume check failed")


def wait_shadow(password: str) -> None:
    last = "not started"
    for _ in range(40):
        try:
            connection = psycopg.connect(
                host="127.0.0.1", port=SHADOW_PORT, dbname=SHADOW_DB, user=SHADOW_ADMIN, password=password, connect_timeout=2,
            )
            connection.close()
            return
        except psycopg.Error as exc:
            last = exc.sqlstate or "waiting"
            time.sleep(1)
    raise RuntimeError(f"shadow database did not become ready: {last}")


def connect_shadow(user: str, password: str, *, autocommit: bool = False) -> psycopg.Connection:
    if user == "postgres":
        raise RuntimeError("shadow connections do not use the production superuser name")
    return psycopg.connect(
        host="127.0.0.1", port=SHADOW_PORT, dbname=SHADOW_DB, user=user, password=password,
        connect_timeout=5, autocommit=autocommit,
    )


def assert_isolated(admin: psycopg.Connection, production: dict[str, object]) -> dict[str, object]:
    row = admin.execute(
        "SELECT system_identifier::text, current_database(), inet_server_port(), current_user FROM pg_control_system(), (SELECT inet_server_port()) AS listener"
    ).fetchone()
    dialed_port = int(admin.info.port)
    identity = {
        "system_identifier": row[0], "database": row[1], "container_port": row[2],
        "user": row[3], "dialed_port": dialed_port,
    }
    # inet_server_port() is the port inside the container, so both clusters report 5432.
    # Isolation uses the cluster system identifier and the host port the client actually dialed.
    if (
        identity["system_identifier"] == production["system_identifier"]
        or identity["database"] != SHADOW_DB
        or dialed_port != SHADOW_PORT
        or dialed_port == int(production["port"])
    ):
        raise RuntimeError("connection is not the independent shadow cluster; DDL stopped")
    return identity


def error_state(connection: psycopg.Connection, statement: str, params: tuple[object, ...] = ()) -> str | None:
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
        if connection.autocommit:
            return {"ok": True, "grant_id": row[0], "outcome": row[1]}
        connection.commit()
        return {"ok": True, "grant_id": row[0], "outcome": row[1]}
    except psycopg.Error as exc:
        if not connection.autocommit:
            connection.rollback()
        return {"ok": False, "sqlstate": exc.sqlstate, "message": exc.diag.message_primary if exc.diag else ""}


def issue_run(connection: psycopg.Connection, request: str, tenant: str, actor: str, thread: str, grant_id: str | None = None) -> dict[str, object]:
    try:
        row = connection.execute(
            """
            SELECT grant_id::text, outcome FROM auth.issue_run_grant(
                %s, %s, %s, %s, 'knowledge_qa_stream', %s, true,
                pg_catalog.clock_timestamp() + interval '2 minutes')
            """,
            (grant_id or str(uuid.uuid4()), request, tenant, actor, thread),
        ).fetchone()
        connection.commit()
        return {"ok": True, "grant_id": row[0], "outcome": row[1]}
    except psycopg.Error as exc:
        connection.rollback()
        return {"ok": False, "sqlstate": exc.sqlstate, "message": exc.diag.message_primary if exc.diag else ""}


def issue_expire(connection: psycopg.Connection, request: str, tenant: str, actor: str, batch: int) -> dict[str, object]:
    try:
        row = connection.execute(
            """
            SELECT grant_id::text, outcome FROM auth.issue_expire_grant(
                %s, %s, %s, %s, %s, pg_catalog.clock_timestamp() + interval '2 minutes')
            """,
            (str(uuid.uuid4()), request, tenant, actor, batch),
        ).fetchone()
        connection.commit()
        return {"ok": True, "grant_id": row[0], "outcome": row[1]}
    except psycopg.Error as exc:
        connection.rollback()
        return {"ok": False, "sqlstate": exc.sqlstate, "message": exc.diag.message_primary if exc.diag else ""}


def seed(admin: psycopg.Connection) -> None:
    rows = [
        (ROW_A, TENANT_A, ACTOR_A, "user", "shadow-a", None),
        (ROW_OTHER, TENANT_A, ACTOR_A2, "user", "shadow-other", None),
        (ROW_B, TENANT_B, ACTOR_B, "user", "shadow-b", None),
        (ROW_DUE, TENANT_A, ACTOR_A, "user", "shadow-due", "pg_catalog.clock_timestamp() - interval '2 minutes'"),
        (ROW_FRESH, TENANT_A, ACTOR_A, "user", "shadow-fresh", "pg_catalog.clock_timestamp() + interval '1 day'"),
        (ROW_DUE2, TENANT_A, ACTOR_A, "user", "shadow-due-2", "pg_catalog.clock_timestamp() - interval '2 minutes'"),
    ]
    for row_id, tenant, user, scope, content, expires in rows:
        expires_sql = expires or "NULL"
        admin.execute(
            f"""
            INSERT INTO shadow_agent.memory_item (
                id, tenant_id, user_id, scope, content, content_sha256, status, version, expires_at
            ) VALUES (%s, %s, %s, %s, %s, %s, 'active', 1, {expires_sql})
            """,
            (row_id, tenant, user, scope, content, "a" * 64),
        )


def visible(connection: psycopg.Connection) -> list[str]:
    return sorted(row[0] for row in connection.execute("SELECT content FROM shadow_agent.memory_item").fetchall())


def process_visible(port: int, database: str, user: str, password: str, grant_id: str, queue: Queue) -> None:
    connection = psycopg.connect(host="127.0.0.1", port=port, dbname=database, user=user, password=password, connect_timeout=5)
    try:
        connection.execute("SELECT auth.consume_grant(%s)", (grant_id,))
        rows = sorted(row[0] for row in connection.execute("SELECT content FROM shadow_agent.memory_item").fetchall())
        connection.commit()
        queue.put({"ok": True, "rows": rows})
    except psycopg.Error as exc:
        connection.rollback()
        queue.put({"ok": False, "sqlstate": exc.sqlstate})
    finally:
        connection.close()


def run_checks(admin: psycopg.Connection, passwords: dict[str, str], admin_password: str, results: list[dict[str, object]]) -> None:
    authorizer = connect_shadow("agent_authorizer", passwords["agent_authorizer"])
    app = connect_shadow("agent_app", passwords["agent_app"])
    migrator = connect_shadow("agent_migrator", passwords["agent_migrator"])
    business = connect_shadow("business_app", passwords["business_app"])
    public_probe = connect_shadow("day72_public_probe", passwords["day72_public_probe"])
    try:
        level = authorizer.execute("SHOW transaction_isolation").fetchone()[0]
        record(results, "isolation-read-committed", level == "read committed", {"level": level})
        actions = [
            ("memory_create_user", "user", False, False, None, None),
            ("memory_create_tenant", "tenant", False, True, None, None),
            ("memory_list_user", "user", False, False, None, None),
            ("memory_list_tenant", "tenant", True, False, None, None),
            ("memory_list_visible", None, True, False, None, None),
            ("memory_get", None, False, False, ROW_A, None),
            ("memory_update", None, False, True, ROW_A, 1),
            ("memory_archive", None, False, False, ROW_A, 1),
            ("memory_delete", None, False, False, ROW_A, 1),
        ]
        issued = [issue_memory(authorizer, f"day71-action-{action}", TENANT_A, ACTOR_A, action, scope, read, write, memory, version) for action, scope, read, write, memory, version in actions]
        record(results, "memory-nine-actions", all(item.get("outcome") == "issued" for item in issued), {"outcomes": [item.get("outcome") or item.get("sqlstate") for item in issued]})
        widened = issue_memory(authorizer, "day71-widen", TENANT_A, ACTOR_A, "memory_list_user", "user", True, True)
        record(results, "memory-cannot-widen", widened.get("sqlstate") == "22023", {"sqlstate": widened.get("sqlstate")})
        memory = issue_memory(authorizer, "day71-memory", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        reused = issue_memory(authorizer, "day71-memory", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        other_actor = issue_memory(authorizer, "day71-memory", TENANT_A, ACTOR_A2, "memory_list_user", "user", False, False)
        record(results, "memory-idempotent-claims", memory.get("outcome") == "issued" and reused.get("outcome") == "reused" and memory.get("grant_id") == reused.get("grant_id") and other_actor.get("sqlstate") == "23505", {"other": other_actor.get("sqlstate")})
        app.execute("SELECT auth.consume_grant(%s)", (memory["grant_id"],))
        app.rollback()
        restored = issue_memory(authorizer, "day71-memory", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (memory["grant_id"],))
        app.commit()
        consumed = issue_memory(authorizer, "day71-memory", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        second = error_state(app, "SELECT auth.consume_grant(%s)", (memory["grant_id"],))
        record(results, "memory-rollback-and-consumed", restored.get("outcome") == "reused" and consumed.get("outcome") == "consumed" and second == "28000", {"restored": restored.get("outcome"), "consumed": consumed.get("outcome"), "second": second})

        run = issue_run(authorizer, "day71-run", TENANT_A, ACTOR_A, "thread-a")
        write_flag = admin.execute("SELECT allow_tenant_write FROM auth.run_grant WHERE grant_id = %s", (run["grant_id"],)).fetchone()[0]
        with app.transaction():
            run_row = app.execute("SELECT run_id::text, thread_id FROM auth.consume_run_grant(%s)", (run["grant_id"],)).fetchone()
            write_rows = app.execute("UPDATE shadow_agent.memory_item SET content = 'qa-write' WHERE id = %s", (ROW_A,)).rowcount
        app.commit()
        lifetime = admin.execute("SELECT expires_at > pg_catalog.clock_timestamp() + interval '14 minutes' AND expires_at < pg_catalog.clock_timestamp() + interval '16 minutes' FROM auth.run_authorization WHERE run_id = %s", (run_row[0],)).fetchone()
        record(results, "run-no-memory-write", write_flag is False and lifetime is not None and lifetime[0] is True and write_rows == 0, {"write_rows": write_rows})
        with app.transaction():
            first = app.execute("SELECT thread_id FROM auth.attach_run(%s)", (run_row[0],)).fetchone()[0]
            second_attach = app.execute("SELECT thread_id FROM auth.attach_run(%s)", (run_row[0],)).fetchone()[0]
            attach_xact = app.execute("SELECT xact_id::text FROM auth.current_context()").fetchone()[0]
        app.commit()
        context_count = admin.execute("SELECT count(*) FROM auth.transaction_context WHERE xact_id::text = %s", (attach_xact,)).fetchone()[0]
        other_run = issue_run(authorizer, "day71-run-other", TENANT_A, ACTOR_A, "thread-b")
        with app.transaction():
            other_row = app.execute("SELECT run_id::text FROM auth.consume_run_grant(%s)", (other_run["grant_id"],)).fetchone()
        app.commit()
        with app.transaction():
            app.execute("SELECT thread_id FROM auth.attach_run(%s)", (run_row[0],))
            different = error_state(app, "SELECT thread_id FROM auth.attach_run(%s)", (other_row[0],))
        app.rollback()
        list_grant = issue_memory(authorizer, "day71-list-blocks-run", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (list_grant["grant_id"],))
            mixed = error_state(app, "SELECT thread_id FROM auth.attach_run(%s)", (run_row[0],))
        app.rollback()
        authorizer.execute("SELECT auth.revoke_run(%s)", (run_row[0],))
        authorizer.commit()
        revoked = error_state(app, "SELECT thread_id FROM auth.attach_run(%s)", (run_row[0],))
        admin.execute("UPDATE auth.run_authorization SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE run_id = %s", (other_row[0],))
        expired = error_state(app, "SELECT thread_id FROM auth.attach_run(%s)", (other_row[0],))
        missing = error_state(app, "SELECT thread_id FROM auth.attach_run(%s)", (str(uuid.uuid4()),))
        record(results, "attach-idempotent-and-rejected", first == "thread-a" and second_attach == "thread-a" and context_count == 1 and different == "55000" and mixed == "55000" and revoked == "28000" and expired == "28000" and missing == "28000", {"different": different, "mixed": mixed, "revoked": revoked, "expired": expired})

        ticket_run = issue_run(authorizer, "day71-ticket", TENANT_A, ACTOR_A, "thread-ticket")
        with app.transaction():
            ticket_run_id = app.execute("SELECT run_id::text FROM auth.consume_run_grant(%s)", (ticket_run["grant_id"],)).fetchone()[0]
        app.commit()
        app.execute("SELECT thread_id FROM auth.attach_run(%s)", (ticket_run_id,))
        mismatch = app.execute("SELECT tenant_id::text FROM auth.current_context()").fetchone()[0] != TENANT_B
        app.rollback()
        with app.transaction():
            empty_after_rollback = app.execute("SELECT count(*) FROM auth.current_context()").fetchone()[0]
        app.rollback()
        record(results, "ticket-mismatch-rollback", mismatch and empty_after_rollback == 0, {"empty": empty_after_rollback})

        user_expire = issue_expire(authorizer, "day71-expire-user", TENANT_A, ACTOR_A, 10)
        planted = error_state(admin, """
            INSERT INTO auth.expire_grant (grant_id, request_id, tenant_id, actor_id, action, batch_limit, allow_tenant_read, expires_at)
            VALUES (gen_random_uuid(), 'day71-direct-read', %s, %s, 'memory_expire_due', 1, true, pg_catalog.clock_timestamp() + interval '1 minute')
            """, (TENANT_A, SYSTEM))
        batch = issue_expire(authorizer, "day71-expire-batch", TENANT_A, SYSTEM, 101)
        expire = issue_expire(authorizer, "day71-expire", TENANT_A, SYSTEM, 100)
        record(results, "expire-constraints", user_expire.get("sqlstate") == "22023" and planted == "23514" and batch.get("sqlstate") == "22023" and expire.get("outcome") == "issued", {"user": user_expire.get("sqlstate"), "direct": planted, "batch": batch.get("sqlstate")})
        with app.transaction():
            app.execute("SELECT auth.consume_expire_grant(%s)", (expire["grant_id"],))
            changed = app.execute(
                """
                UPDATE shadow_agent.memory_item
                SET status = 'expired', version = version + 1, updated_at = pg_catalog.clock_timestamp(), updated_by = %s
                WHERE id = %s
                RETURNING content
                """,
                (SYSTEM, ROW_DUE),
            ).fetchall()
            content_change = error_state(app, "UPDATE shadow_agent.memory_item SET content = 'changed', status = 'expired', version = version + 1, updated_by = %s WHERE id = %s", (SYSTEM, ROW_FRESH))
            app.execute(
                "INSERT INTO shadow_agent.memory_audit (memory_id, tenant_id, actor_id, action, request_id, content_sha256) VALUES (%s, %s, %s, 'expire', 'day71-expire', %s)",
                (ROW_DUE, TENANT_A, SYSTEM, "a" * 64),
            )
            forged = error_state(app, "INSERT INTO shadow_agent.memory_audit (memory_id, tenant_id, actor_id, action, request_id, content_sha256) VALUES (%s, %s, %s, 'expire', 'forged', %s)", (ROW_DUE, TENANT_A, ACTOR_A, "a" * 64))
            audit_update = error_state(app, "UPDATE shadow_agent.memory_audit SET action = 'delete'")
        app.commit()
        due_status = admin.execute("SELECT content, status FROM shadow_agent.memory_item WHERE id = %s", (ROW_DUE,)).fetchone()
        tiny = issue_expire(authorizer, "day71-expire-one", TENANT_A, SYSTEM, 1)
        with app.transaction():
            app.execute("SELECT auth.consume_expire_grant(%s)", (tiny["grant_id"],))
            app.execute(
                "UPDATE shadow_agent.memory_item SET status = 'expired', version = version + 1, updated_by = %s WHERE id = %s",
                (SYSTEM, ROW_DUE2),
            )
            overflow = error_state(
                app,
                "UPDATE shadow_agent.memory_item SET status = 'expired', version = version + 1, updated_by = %s WHERE id = %s",
                (SYSTEM, ROW_A),
            )
        app.rollback()
        record(results, "expire-content-audit-batch", [row[0] for row in changed] == ["shadow-due"] and due_status[0] == "shadow-due" and due_status[1] == "expired" and content_change == "42501" and overflow == "42501" and forged == "42501" and audit_update == "42501", {"content": content_change, "overflow": overflow, "forged": forged, "audit": audit_update})

        version_grant = issue_memory(authorizer, "day71-version", TENANT_A, ACTOR_A, "memory_update", None, False, True, ROW_A, 2)
        version_state = None
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (version_grant["grant_id"],))
            version_state = error_state(app, "UPDATE shadow_agent.memory_item SET content = 'edited', version = version + 1, updated_by = %s WHERE id = %s", (ACTOR_A, ROW_A))
        app.rollback()
        record(results, "version-mismatch", version_state == "42501", {"sqlstate": version_state})

        same = []
        barrier = threading.Barrier(2)

        def same_worker(slot: list[dict[str, object]], index: int) -> None:
            connection = connect_shadow("agent_authorizer", passwords["agent_authorizer"])
            try:
                barrier.wait(5)
                slot[index] = issue_memory(connection, "day71-race-same", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
            finally:
                connection.close()

        slots: list[dict[str, object]] = [{}, {}]
        threads = [threading.Thread(target=same_worker, args=(slots, index)) for index in (0, 1)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(15)
        grant_count = admin.execute("SELECT count(*) FROM auth.authorization_grant WHERE request_id = 'day71-race-same'").fetchone()[0]
        outcomes = sorted(str(item.get("outcome")) for item in slots)
        grant_ids = {item.get("grant_id") for item in slots}
        record(results, "concurrent-same-claims", outcomes == ["issued", "reused"] and len(grant_ids) == 1 and grant_count == 1, {"outcomes": outcomes, "grants": grant_count})
        different = issue_memory(authorizer, "day71-race-same", TENANT_B, ACTOR_A, "memory_list_user", "user", False, False)
        cross_run = issue_run(authorizer, "day71-race-same", TENANT_A, ACTOR_A, "thread-a")
        cross_expire = issue_expire(authorizer, "day71-race-same", TENANT_A, SYSTEM, 1)
        record(results, "concurrent-different-and-cross-kind", different.get("sqlstate") == "23505" and cross_run.get("sqlstate") == "23505" and cross_expire.get("sqlstate") == "23505", {"different": different.get("sqlstate"), "run": cross_run.get("sqlstate"), "expire": cross_expire.get("sqlstate")})

        planted_grant = str(uuid.uuid4())
        admin.execute(
            """
            INSERT INTO auth.authorization_grant (
                grant_id, request_id, tenant_id, actor_id, action, resource_type, scope,
                allow_tenant_read, allow_tenant_write, expires_at
            ) VALUES (%s, 'day71-planted', %s, %s, 'memory_list_user', 'memory', 'user', false, false, pg_catalog.clock_timestamp() + interval '1 minute')
            """,
            (planted_grant, TENANT_A, ACTOR_A),
        )
        collision = issue_memory(authorizer, "day71-collision", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False, grant_id=planted_grant)
        collision_request = admin.execute("SELECT count(*) FROM auth.authorization_request WHERE request_id = 'day71-collision'").fetchone()[0]
        record(results, "grant-id-collision-not-success", collision.get("sqlstate") == "23505" and collision.get("message") == "grant id already used" and collision_request == 0, {"message": collision.get("message"), "requests": collision_request})

        ready = threading.Event()
        rollback_box: dict[str, object] = {}

        def holder() -> None:
            connection = connect_shadow("agent_authorizer", passwords["agent_authorizer"])
            try:
                connection.execute("SET lock_timeout = '8s'")
                issued = issue_memory(connection, "day71-rollback-winner", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
                # issue_memory commits. Re-do inside an open transaction instead.
                rollback_box["unexpected"] = issued
            finally:
                connection.close()
                ready.set()

        holder_connection = connect_shadow("agent_authorizer", passwords["agent_authorizer"])
        held = holder_connection.execute(
            """
            SELECT grant_id::text, outcome FROM auth.issue_memory_grant(
                %s, 'day71-rollback-winner', %s, %s, 'memory_list_user', 'memory', NULL, 'user', false, false, NULL, NULL, NULL,
                pg_catalog.clock_timestamp() + interval '2 minutes')
            """,
            (str(uuid.uuid4()), TENANT_A, ACTOR_A),
        ).fetchone()
        ready.set()

        def waiter() -> None:
            ready.wait(5)
            connection = connect_shadow("agent_authorizer", passwords["agent_authorizer"])
            try:
                connection.execute("SET lock_timeout = '8s'")
                rollback_box["result"] = issue_memory(connection, "day71-rollback-winner", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
            finally:
                connection.close()

        waiter_thread = threading.Thread(target=waiter)
        waiter_thread.start()
        time.sleep(0.4)
        holder_connection.rollback()
        holder_connection.close()
        waiter_thread.join(12)
        record(results, "winner-rollback-then-issued", held[1] == "issued" and rollback_box.get("result", {}).get("outcome") == "issued", {"waiter": rollback_box.get("result", {}).get("outcome")})

        fresh = issue_memory(authorizer, "day71-refresh", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        before_expiry = admin.execute("SELECT expires_at FROM auth.authorization_grant WHERE grant_id = %s", (fresh["grant_id"],)).fetchone()[0]
        same_window = issue_memory(authorizer, "day71-refresh", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        after_same = admin.execute("SELECT expires_at FROM auth.authorization_grant WHERE grant_id = %s", (fresh["grant_id"],)).fetchone()[0]
        admin.execute("UPDATE auth.authorization_grant SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE grant_id = %s", (fresh["grant_id"],))
        refreshed = issue_memory(authorizer, "day71-refresh", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        after_refresh = admin.execute("SELECT expires_at, count(*) OVER () FROM auth.authorization_grant WHERE request_id = 'day71-refresh'").fetchone()
        record(results, "unconsumed-expiry-refresh", same_window.get("outcome") == "reused" and before_expiry == after_same and refreshed.get("outcome") == "reused" and refreshed.get("grant_id") == fresh.get("grant_id") and after_refresh[0] > after_same and after_refresh[1] == 1, {"outcome": refreshed.get("outcome")})
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (fresh["grant_id"],))
        app.commit()
        consumed_again = issue_memory(authorizer, "day71-refresh", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        record(results, "consumed-not-restored", consumed_again.get("outcome") == "consumed", {"outcome": consumed_again.get("outcome")})

        admin.execute("SET ROLE agent_auth_grant_owner")
        retired_now = admin.execute("SELECT auth.cleanup_retired_requests()").fetchone()[0]
        admin.execute("RESET ROLE")
        held = issue_memory(authorizer, "day72-ledger-held", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        old = issue_memory(authorizer, "day72-ledger-old", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        young = issue_memory(authorizer, "day72-ledger-young", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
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
        young_retry = issue_memory(authorizer, "day72-ledger-young", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        old_retry = issue_memory(authorizer, "day72-ledger-old", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        old_grants = admin.execute("SELECT count(*) FROM auth.authorization_grant WHERE request_id = 'day72-ledger-old'").fetchone()[0]
        record(results, "ledger-retained-30-days", retired_now == 0 and retired_held == 0 and held_status == "issued" and held_left == 0 and old_left == 0 and young_row[0] == "terminated" and young_grants == 0 and young_retry.get("outcome") == "terminated" and young_retry.get("grant_id") == young_row[1] and old_retry.get("outcome") == "issued" and old_retry.get("grant_id") != old["grant_id"] and old_grants == 1 and retired_later == 2, {"held_status": held_status, "young": young_retry.get("outcome"), "old": old_retry.get("outcome"), "retired": retired_later})

        open_grant = issue_memory(authorizer, "day71-open-context", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        holder = connect_shadow("agent_app", passwords["agent_app"])
        holder.execute("SELECT auth.consume_grant(%s)", (open_grant["grant_id"],))
        open_xid = holder.execute("SELECT xact_id::text FROM auth.current_context()").fetchone()[0]
        admin.execute("SET ROLE agent_auth_context_owner")
        removed_while_open = admin.execute("SELECT auth.cleanup_finished_contexts()").fetchone()[0]
        admin.execute("RESET ROLE")
        # Another session cannot see this uncommitted row. The holder must still see it after cleanup.
        visible_to_holder = holder.execute("SELECT count(*) FROM auth.current_context()").fetchone()[0]
        invisible_to_other = admin.execute("SELECT count(*) FROM auth.transaction_context WHERE xact_id::text = %s", (open_xid,)).fetchone()[0]
        holder.commit()
        holder.close()
        admin.execute("SET ROLE agent_auth_context_owner")
        removed_after_commit = admin.execute("SELECT auth.cleanup_finished_contexts()").fetchone()[0]
        admin.execute("RESET ROLE")
        still_after = admin.execute("SELECT count(*) FROM auth.transaction_context WHERE xact_id::text = %s", (open_xid,)).fetchone()[0]
        app_cleanup = error_state(app, "SELECT auth.cleanup_finished_contexts()")
        record(results, "cleanup-skips-open-transaction", visible_to_holder == 1 and invisible_to_other == 0 and still_after == 0 and app_cleanup == "42501", {"holder": visible_to_holder, "other_session": invisible_to_other, "removed_open": removed_while_open, "after": still_after, "removed_after": removed_after_commit, "app": app_cleanup})

        fk_run = issue_run(authorizer, "day71-fk", TENANT_A, ACTOR_A, "thread-fk")
        with app.transaction():
            fk_row = app.execute("SELECT run_id::text FROM auth.consume_run_grant(%s)", (fk_run["grant_id"],)).fetchone()[0]
        app.commit()
        admin.execute("UPDATE auth.run_authorization SET expires_at = pg_catalog.clock_timestamp() - interval '2 days' WHERE run_id = %s", (fk_row,))
        admin.execute("SET ROLE agent_auth_run_owner")
        blocked_runs = admin.execute("SELECT auth.cleanup_finished_runs()").fetchone()[0]
        admin.execute("RESET ROLE")
        direct_delete = error_state(admin, "DELETE FROM auth.run_authorization WHERE run_id = %s", (fk_row,))
        admin.execute("DELETE FROM auth.transaction_context WHERE run_id = %s", (fk_row,))
        admin.execute("SET ROLE agent_auth_run_owner")
        removed_runs = admin.execute("SELECT auth.cleanup_finished_runs()").fetchone()[0]
        admin.execute("RESET ROLE")
        record(results, "cleanup-respects-run-fk", blocked_runs == 0 and direct_delete == "23503" and removed_runs == 1, {"blocked": blocked_runs, "direct": direct_delete, "removed": removed_runs})

        from lifecycle import run as lifecycle_checks
        lifecycle_checks(admin, authorizer, app, passwords, admin_password, results, issue_memory, issue_run, issue_expire, error_state, connect_shadow, record, TENANT_A, ACTOR_A, ACTOR_A2, SYSTEM, ROW_A, SHADOW_ADMIN)

        acl_cases = {
            "authorizer-select": error_state(authorizer, "SELECT count(*) FROM auth.authorization_grant"),
            "authorizer-select-version": error_state(authorizer, "SELECT version FROM auth.schema_version"),
            "authorizer-insert": error_state(authorizer, "INSERT INTO auth.authorization_grant (grant_id, request_id, tenant_id, actor_id, action, resource_type, allow_tenant_read, allow_tenant_write, expires_at) VALUES (gen_random_uuid(), 'acl', %s, %s, 'memory_list_user', 'memory', false, false, pg_catalog.clock_timestamp() + interval '1 minute')", (TENANT_A, ACTOR_A)),
            "authorizer-update": error_state(authorizer, "UPDATE auth.authorization_grant SET action = 'memory_delete'"),
            "authorizer-delete": error_state(authorizer, "DELETE FROM auth.authorization_grant"),
            "authorizer-context": error_state(authorizer, "INSERT INTO auth.transaction_context (xact_id, grant_id, tenant_id, actor_id, action, resource_type, allow_tenant_read, allow_tenant_write, consumed_at) VALUES (pg_catalog.pg_current_xact_id(), gen_random_uuid(), %s, %s, 'memory_list_user', 'memory', false, false, pg_catalog.clock_timestamp())", (TENANT_A, ACTOR_A)),
            "authorizer-set-role": error_state(authorizer, "SET ROLE agent_auth_grant_owner"),
            "app-issue": error_state(app, "SELECT auth.issue_memory_grant(gen_random_uuid(), 'app-issue', %s, %s, 'memory_list_user', 'memory', NULL, 'user', false, false, NULL, NULL, NULL, pg_catalog.clock_timestamp() + interval '1 minute')", (TENANT_A, ACTOR_A)),
            "app-update-grant": error_state(app, "UPDATE auth.authorization_grant SET action = 'memory_delete'"),
            "app-context": error_state(app, "DELETE FROM auth.transaction_context"),
            "app-set-role": error_state(app, "SET ROLE agent_auth_owner"),
            "migrator-issue": error_state(migrator, "SELECT auth.issue_run_grant(gen_random_uuid(), 'migrator', %s, %s, 'knowledge_qa_stream', 'thread', true, pg_catalog.clock_timestamp() + interval '1 minute')", (TENANT_A, ACTOR_A)),
            "migrator-consume": error_state(migrator, "SELECT auth.consume_grant(%s)", (str(uuid.uuid4()),)),
            "business-schema": error_state(business, "SELECT count(*) FROM auth.authorization_request"),
            "public-execute": error_state(public_probe, "SELECT auth.current_context()"),
            "authorizer-finish": error_state(authorizer, "SELECT * FROM auth.finish_existing_request('acl-finish', pg_catalog.clock_timestamp() + interval '1 minute')"),
            "authorizer-mark": error_state(authorizer, "SELECT auth.mark_request_consumed(%s, 'memory')", (str(uuid.uuid4()),)),
            "app-cleanup": error_state(app, "SELECT auth.cleanup_expired_grants()"),
            "app-revoke": error_state(app, "SELECT auth.revoke_unconsumed_grant(%s)", (str(uuid.uuid4()),)),
            "app-lock": error_state(app, "SELECT auth.lock_consumable_request(%s, 'memory')", (str(uuid.uuid4()),)),
            "public-retry-window": error_state(public_probe, "SELECT auth.retry_window()"),
        }
        record(results, "acl-live-connections", all(value == "42501" for value in acl_cases.values()), acl_cases)
        watched_roles = [
            "agent_auth_owner", "agent_auth_grant_owner", "agent_auth_context_owner", "agent_auth_run_owner",
            "agent_authorizer", "agent_app", "agent_migrator", "business_app", "day72_public_probe",
        ]
        members = admin.execute(
            """
            SELECT member.rolname, granted.rolname
            FROM pg_auth_members AS membership
            JOIN pg_roles AS member ON member.oid = membership.member
            JOIN pg_roles AS granted ON granted.oid = membership.roleid
            WHERE member.rolname = ANY(%s) OR granted.rolname = ANY(%s)
            """,
            (watched_roles, watched_roles),
        ).fetchall()
        record(results, "no-role-memberships", members == [], {"members": [list(row) for row in members]})

        guc_grant = issue_memory(authorizer, "day71-guc", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (guc_grant["grant_id"],))
            before_guc = visible(app)
            app.execute("SELECT set_config('app.tenant_id', %s, true)", (TENANT_B,))
            app.execute("SELECT set_config('app.tenant_memory_write', 'on', true)")
            after_guc = visible(app)
        app.rollback()
        record(results, "guc-does-not-expand", before_guc == ["shadow-a", "shadow-due", "shadow-due-2", "shadow-fresh"] and after_guc == before_guc, {"rows": before_guc})

        left = issue_memory(authorizer, "day71-proc-a", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        right = issue_memory(authorizer, "day71-proc-b", TENANT_B, ACTOR_B, "memory_list_user", "user", False, False)
        left_queue: Queue = Queue()
        right_queue: Queue = Queue()
        processes = [
            Process(target=process_visible, args=(SHADOW_PORT, SHADOW_DB, "agent_app", passwords["agent_app"], left["grant_id"], left_queue)),
            Process(target=process_visible, args=(SHADOW_PORT, SHADOW_DB, "agent_app", passwords["agent_app"], right["grant_id"], right_queue)),
        ]
        for process in processes:
            process.start()
        left_result = left_queue.get(timeout=20)
        right_result = right_queue.get(timeout=20)
        for process in processes:
            process.join(10)
        record(results, "multiprocess-cross-tenant", left_result.get("rows") == ["shadow-a", "shadow-due", "shadow-due-2", "shadow-fresh"] and right_result.get("rows") == ["shadow-b"], {"left": left_result, "right": right_result})

        from psycopg_pool import ConnectionPool
        pooled = issue_memory(authorizer, "day71-pool", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        pool = ConnectionPool(conninfo=f"host=127.0.0.1 port={SHADOW_PORT} dbname={SHADOW_DB} user=agent_app password={passwords['agent_app']}", min_size=1, max_size=1, open=True)
        try:
            with pool.connection() as first:
                first.execute("SELECT auth.consume_grant(%s)", (pooled["grant_id"],))
                first_rows = visible(first)
                first_pid = first.execute("SELECT pg_backend_pid()").fetchone()[0]
            with pool.connection() as second:
                second_rows = visible(second)
                second.rollback()
                second_pid = second.execute("SELECT pg_backend_pid()").fetchone()[0]
        finally:
            pool.close()
        record(results, "pool-does-not-inherit", first_rows == ["shadow-a", "shadow-due", "shadow-due-2", "shadow-fresh"] and second_rows == [] and first_pid == second_pid, {"pid": [first_pid, second_pid]})

        admin.execute(
            """
            CREATE TABLE shadow_agent.guc_probe (
                id pg_catalog.uuid PRIMARY KEY,
                tenant_id pg_catalog.uuid NOT NULL,
                content pg_catalog.text NOT NULL
            )
            """
        )
        admin.execute("ALTER TABLE shadow_agent.guc_probe ENABLE ROW LEVEL SECURITY")
        admin.execute("ALTER TABLE shadow_agent.guc_probe FORCE ROW LEVEL SECURITY")
        admin.execute("GRANT SELECT ON shadow_agent.guc_probe TO agent_app")
        admin.execute(
            "INSERT INTO shadow_agent.guc_probe (id, tenant_id, content) VALUES (%s, %s, 'probe-a'), (%s, %s, 'probe-b')",
            (str(uuid.uuid4()), TENANT_A, str(uuid.uuid4()), TENANT_B),
        )
        admin.execute(
            """
            CREATE POLICY guc_probe_tenant ON shadow_agent.guc_probe
            AS PERMISSIVE FOR SELECT
            USING (tenant_id = NULLIF(pg_catalog.current_setting('app.tenant_id', true), '')::pg_catalog.uuid)
            """
        )

        def probe_visible(connection: psycopg.Connection) -> list[str]:
            return sorted(row[0] for row in connection.execute("SELECT content FROM shadow_agent.guc_probe").fetchall())

        with app.transaction():
            app.execute("SELECT set_config('app.tenant_id', %s, true)", (TENANT_A,))
            guc_only = probe_visible(app)
        app.rollback()
        admin.execute(
            """
            CREATE POLICY guc_probe_context ON shadow_agent.guc_probe
            AS PERMISSIVE FOR SELECT
            USING (tenant_id = (SELECT ctx.tenant_id FROM auth.current_context() AS ctx))
            """
        )
        with app.transaction():
            app.execute("SELECT set_config('app.tenant_id', %s, true)", (TENANT_A,))
            guc_with_permissive_context = probe_visible(app)
        app.rollback()
        context_only_grant = issue_memory(authorizer, "day71-context-only", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (context_only_grant["grant_id"],))
            context_only = probe_visible(app)
        app.rollback()
        admin.execute(
            """
            CREATE POLICY guc_probe_restrict ON shadow_agent.guc_probe
            AS RESTRICTIVE FOR SELECT
            USING ((SELECT ctx.xact_id FROM auth.current_context() AS ctx) = pg_catalog.pg_current_xact_id())
            """
        )
        with app.transaction():
            app.execute("SELECT set_config('app.tenant_id', %s, true)", (TENANT_A,))
            after_restrictive = probe_visible(app)
        app.rollback()
        context_grant = issue_memory(authorizer, "day71-after-restrictive", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (context_grant["grant_id"],))
            with_context = probe_visible(app)
        app.rollback()
        admin.execute("DROP TABLE shadow_agent.guc_probe")
        record(
            results,
            "memory-rls-dual-then-restrictive",
            guc_only == ["probe-a"] and guc_with_permissive_context == ["probe-a"] and context_only == ["probe-a"] and after_restrictive == [] and with_context == ["probe-a"],
            {"guc": guc_only, "guc_during_dual": guc_with_permissive_context, "context_only": context_only, "restricted": after_restrictive, "context": with_context},
        )
    finally:
        for connection in (authorizer, app, migrator, business, public_probe):
            connection.close()


def compile_java(java_class: str, sources: list[Path], classpath: str, process_env: dict[str, str], hidden: list[str]) -> dict[str, object]:
    output = Path(tempfile.mkdtemp(prefix="day71-java-"))
    compiled = subprocess.run(
        [str(JAVA / "javac.exe"), "--release", "25", "-encoding", "UTF-8", "-cp", classpath, "-d", str(output), *[str(path) for path in sources]],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )
    if compiled.returncode != 0:
        return {"executed": False, "reason": "javac failed", "compiler": (compiled.stdout + compiled.stderr)[:800]}
    process = subprocess.run(
        [str(JAVA / "java.exe"), "-cp", str(output) + os.pathsep + classpath, java_class],
        env=process_env, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=90,
    )
    parsed: dict[str, object] = {"cases": []}
    marker = process.stdout.rfind("DAY71_JSON:")
    if marker >= 0:
        payload = process.stdout[marker + len("DAY71_JSON:"):].splitlines()[0]
        for secret in hidden:
            payload = payload.replace(secret, "***")
        try:
            parsed = json.loads(payload)
        except json.JSONDecodeError:
            parsed = {"cases": [], "parse_error": True}
    return {"executed": True, "exit_code": process.returncode, "cases": parsed.get("cases", []), "parse_error": bool(parsed.get("parse_error"))}


def main() -> int:
    env_path = ROOT / ".env"
    env = load_env(env_path)
    production_before = production_snapshot(env)
    admin_password = secrets.token_urlsafe(24)
    passwords = {role: secrets.token_urlsafe(24) for role in LOGIN_ROLES}
    hidden = list(passwords.values()) + [admin_password, env.get("POSTGRES_PASSWORD", "")]
    ensure_shadow(admin_password)
    wait_shadow(admin_password)
    admin = connect_shadow(SHADOW_ADMIN, admin_password, autocommit=True)
    results: list[dict[str, object]] = []
    jdbc: dict[str, object] = {"executed": False}
    spring: dict[str, object] = {"executed": False}
    try:
        identity = assert_isolated(admin, production_before)
        apply_sql(admin, HERE / "rollback.sql")
        apply_sql(admin, HERE / "roles.sql")
        for role, password in passwords.items():
            admin.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS").format(sql.Identifier(role), sql.Literal(password)))
        admin.execute("REVOKE ALL ON DATABASE day72_auth_shadow FROM PUBLIC")
        admin.execute("GRANT CONNECT ON DATABASE day72_auth_shadow TO day72_admin, agent_authorizer, agent_app, agent_migrator, business_app, day72_public_probe")
        apply_sql(admin, HERE / "schema.sql")
        apply_sql(admin, HERE / "functions.sql")
        apply_sql(admin, HERE / "grants.sql")
        apply_sql(admin, HERE / "shadow_target.sql")
        seed(admin)
        run_checks(admin, passwords, admin_password, results)
        jdbc_env = os.environ.copy()
        jdbc_env.update({
            "DAY71_DB": SHADOW_DB, "DAY71_PORT": str(SHADOW_PORT),
            "DAY71_AUTHORIZER_USER": "agent_authorizer", "DAY71_AUTHORIZER_PASSWORD": passwords["agent_authorizer"],
        })
        sources = [
            ROOT / "backend-java/src/main/java/com/example/enterprise/internal/auth/AuthorizationGrantException.java",
            ROOT / "backend-java/src/main/java/com/example/enterprise/internal/auth/AuthorizationGrantWriter.java",
            HERE / "java/Day71JdbcProbe.java",
        ]
        if (JAVA / "javac.exe").is_file() and JDBC_JAR.is_file():
            jdbc = compile_java("com.example.enterprise.internal.auth.Day71JdbcProbe", sources, str(JDBC_JAR), jdbc_env, hidden)
        else:
            jdbc = {"executed": False, "reason": "jdk or jdbc jar missing"}
        missing = [name for name in SPRING_JARS if not (M2 / name).is_file()]
        if not missing and (JAVA / "javac.exe").is_file():
            spring_env = jdbc_env.copy()
            spring_env["DAY71_BUSINESS_PASSWORD"] = passwords["business_app"]
            spring = compile_java(
                "com.example.enterprise.internal.auth.Day71SpringProbe",
                sources + [
                    ROOT / "backend-java/src/main/java/com/example/enterprise/internal/auth/AuthorizationDataSourceCondition.java",
                    ROOT / "backend-java/src/main/java/com/example/enterprise/internal/auth/AuthorizationDataSourceConfig.java",
                    HERE / "java/Day71SpringProbe.java",
                ],
                os.pathsep.join(str(M2 / name) for name in SPRING_JARS),
                spring_env, hidden,
            )
            spring["launcher"] = "ApplicationContextRunner"
            spring["maven_test"] = False
        else:
            spring = {"executed": False, "reason": "spring jars missing"}
        privileges = {
            "schemas": [list(row) for row in admin.execute(
                "SELECT nspname, pg_get_userbyid(nspowner), nspacl::text FROM pg_namespace WHERE nspname IN ('auth', 'shadow_agent', 'business') ORDER BY 1"
            ).fetchall()],
            "tables": [list(row) for row in admin.execute(
                """
                SELECT n.nspname, c.relname, pg_get_userbyid(c.relowner), c.relacl::text, c.relrowsecurity, c.relforcerowsecurity
                FROM pg_class AS c JOIN pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = 'auth' AND c.relkind = 'r' ORDER BY 2
                """
            ).fetchall()],
            "columns": [list(row) for row in admin.execute(
                """
                SELECT c.relname, a.attname, a.attacl::text
                FROM pg_attribute AS a
                JOIN pg_class AS c ON c.oid = a.attrelid
                JOIN pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = 'auth' AND a.attacl IS NOT NULL
                ORDER BY 1, 2
                """
            ).fetchall()],
            "functions": [list(row) for row in admin.execute(
                """
                SELECT p.proname, pg_get_userbyid(p.proowner), p.prosecdef, p.proconfig, p.proacl::text
                FROM pg_proc AS p JOIN pg_namespace AS n ON n.oid = p.pronamespace
                WHERE n.nspname = 'auth' ORDER BY 1
                """
            ).fetchall()],
        }
        roles = [list(row) for row in admin.execute(
            """
            SELECT rolname, rolcanlogin, rolsuper, rolbypassrls, rolcreaterole, rolinherit
            FROM pg_roles
            WHERE rolname LIKE 'agent_%%' OR rolname IN ('business_app', 'day72_public_probe', 'day72_admin')
            ORDER BY 1
            """
        ).fetchall()]
        production_after = production_snapshot(env)
        payload = {
            "shadow": identity, "container": CONTAINER, "volume": VOLUME, "port": SHADOW_PORT,
            "roles": roles, "privileges": privileges, "postgres_tests": results, "jdbc": jdbc, "spring": spring,
            "production_before": production_before, "production_after": production_after,
            "production_unchanged": production_before == production_after,
            "redis_contacted": False, "maven_executable": None,
        }
        text = json.dumps(payload, indent=2, default=str)
        for secret in hidden:
            text = text.replace(secret, "***")
        (HERE / "last_run_results.json").write_text(text, encoding="utf-8")
        failed = [item["id"] for item in results if not item["passed"]]
        print(f"postgres={len(results)} failed={len(failed)} production_unchanged={production_before == production_after}")
        print(f"jdbc_exit={jdbc.get('exit_code')} spring_exit={spring.get('exit_code')}")
        for item in results:
            print(("PASS " if item["passed"] else "FAIL ") + str(item["id"]))
        return 0 if not failed and jdbc.get("exit_code") == 0 and spring.get("exit_code") == 0 and production_before == production_after else 1
    finally:
        admin.close()


if __name__ == "__main__":
    raise SystemExit(main())
