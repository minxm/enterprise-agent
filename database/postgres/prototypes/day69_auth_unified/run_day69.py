"""Day69 unified authorization shadow. Passwords stay in process memory."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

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
TENANT_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"
TENANT_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2"
ACTOR_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11"
ACTOR_A2 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa12"
ACTOR_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbb21"
SYSTEM = "ffffffff-ffff-4fff-8fff-ffffffffff01"
ROW_A = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee31"
ROW_OTHER = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee32"
ROW_B = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee33"
ROW_DUE = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee34"
ROW_FRESH = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee35"
ROW_SHARED = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee36"
TABLES = (
    "agent.memory_item", "agent.memory_audit", "agent.checkpoints", "agent.checkpoint_blobs",
    "agent.checkpoint_writes", "agent.thread_run", "agent.knowledge_document", "agent.knowledge_chunk",
    "agent.schema_migrations", "business.contract", "business.flyway_schema_history",
)
PRODUCTION_ROLES = ("agent_app", "agent_migrator", "business_app", "business_migrator")


def find_env() -> Path:
    for parent in HERE.parents:
        candidate = parent / ".env"
        if candidate.is_file():
            return candidate
    raise SystemExit("missing .env")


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
            raise RuntimeError(f"{path.name} statement {number} failed: {exc.sqlstate} {' '.join(statement.split())[:160]}") from exc


def redact(text: str, hidden: list[str]) -> str:
    cleaned = text
    for secret in hidden:
        if secret:
            cleaned = cleaned.replace(secret, "***")
    return cleaned


def snapshot(connection: psycopg.Connection) -> dict[str, object]:
    counts = {}
    for table in TABLES:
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
    rls = [list(row) for row in connection.execute(
        """
        SELECT relation.relname, relation.relrowsecurity, relation.relforcerowsecurity
        FROM pg_class AS relation
        JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE namespace.nspname = 'agent'
          AND relation.relname IN ('memory_item', 'memory_audit', 'checkpoints', 'knowledge_document')
        ORDER BY 1
        """
    ).fetchall()]
    roles = [list(row) for row in connection.execute(
        "SELECT rolname, rolsuper, rolbypassrls, rolcreaterole FROM pg_roles WHERE rolname = ANY(%s) ORDER BY 1",
        (list(PRODUCTION_ROLES),),
    ).fetchall()]
    return {"counts": counts, "policies": policies, "rls": rls, "production_roles": roles}


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def record(results: list[dict[str, object]], test_id: str, passed: bool, detail: object) -> None:
    results.append({"id": test_id, "passed": passed, "detail": detail})


def connect(env: dict[str, str], user: str, password: str) -> psycopg.Connection:
    return psycopg.connect(
        host=env.get("POSTGRES_HOST", "127.0.0.1"), port=int(env.get("POSTGRES_PORT", "5432")),
        dbname=env["POSTGRES_DB"], user=user, password=password, connect_timeout=5,
    )


def call_issue(connection: psycopg.Connection, statement: str, params: tuple[object, ...]) -> dict[str, object]:
    try:
        row = connection.execute(statement, params).fetchone()
        connection.commit()
        return {"ok": True, "grant_id": row[0], "outcome": row[1]}
    except psycopg.Error as exc:
        connection.rollback()
        return {"ok": False, "sqlstate": exc.sqlstate}


def issue_memory(connection: psycopg.Connection, request: str, tenant: str, actor: str, action: str, scope: str | None, read: bool, write: bool) -> dict[str, object]:
    return call_issue(connection, """
        SELECT grant_id::text, outcome FROM auth_unified_shadow.issue_memory_grant(
            %s, %s, %s, %s, %s, 'memory', NULL, %s, %s, %s, NULL, NULL, NULL,
            pg_catalog.clock_timestamp() + interval '2 minutes')
        """, (str(uuid.uuid4()), request, tenant, actor, action, scope, read, write))


def issue_run(connection: psycopg.Connection, request: str, tenant: str, actor: str, thread: str) -> dict[str, object]:
    return call_issue(connection, """
        SELECT grant_id::text, outcome FROM auth_unified_shadow.issue_run_grant(
            %s, %s, %s, %s, 'knowledge_qa_stream', %s, true,
            pg_catalog.clock_timestamp() + interval '2 minutes')
        """, (str(uuid.uuid4()), request, tenant, actor, thread))


def issue_expire(connection: psycopg.Connection, request: str, tenant: str, actor: str, batch: int) -> dict[str, object]:
    return call_issue(connection, """
        SELECT grant_id::text, outcome FROM auth_unified_shadow.issue_expire_grant(
            %s, %s, %s, %s, %s, pg_catalog.clock_timestamp() + interval '2 minutes')
        """, (str(uuid.uuid4()), request, tenant, actor, batch))


def error_state(connection: psycopg.Connection, statement: str, params: tuple[object, ...] = ()) -> str | None:
    try:
        with connection.transaction():
            connection.execute(statement, params)
        return None
    except psycopg.Error as exc:
        return exc.sqlstate


def seed(connection: psycopg.Connection) -> None:
    rows = [
        (ROW_A, TENANT_A, ACTOR_A, "user", "unified-a", False),
        (ROW_OTHER, TENANT_A, ACTOR_A2, "user", "unified-other", False),
        (ROW_B, TENANT_B, ACTOR_B, "user", "unified-b", False),
        (ROW_DUE, TENANT_A, ACTOR_A, "user", "unified-due", True),
        (ROW_FRESH, TENANT_A, ACTOR_A, "user", "unified-fresh", False),
        (ROW_SHARED, TENANT_A, None, "tenant", "unified-shared", True),
    ]
    for row_id, tenant, user, scope, content, due in rows:
        expires = "pg_catalog.clock_timestamp() - interval '2 minutes'" if due else "pg_catalog.clock_timestamp() + interval '1 day'"
        if content == "unified-a":
            expires = "NULL"
        connection.execute(
            f"""
            INSERT INTO auth_unified_shadow.memory_item (
                id, tenant_id, user_id, scope, memory_type, content, source, confidence,
                status, created_by, version, metadata, content_sha256, expires_at
            ) VALUES (
                %s, %s, %s, %s, 'preference', %s, 'user_explicit', 1.00,
                'active', %s, 1, %s, %s, {expires}
            )
            """,
            (row_id, tenant, user, scope, content, user or ACTOR_A, Jsonb({}), digest(content)),
        )


def visible(connection: psycopg.Connection) -> list[str]:
    return sorted(row[0] for row in connection.execute(
        "SELECT content FROM auth_unified_shadow.memory_item WHERE status <> 'deleted'"
    ).fetchall())


def run_sql(env: dict[str, str], passwords: dict[str, str], superuser: psycopg.Connection, results: list[dict[str, object]]) -> None:
    authorizer = connect(env, "agent_auth_shadow_authorizer", passwords["agent_auth_shadow_authorizer"])
    app = connect(env, "agent_auth_shadow_app", passwords["agent_auth_shadow_app"])
    try:
        memory = issue_memory(authorizer, "day69-memory", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        reused = issue_memory(authorizer, "day69-memory", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        other_actor = issue_memory(authorizer, "day69-memory", TENANT_A, ACTOR_A2, "memory_list_user", "user", False, False)
        widened = issue_memory(authorizer, "day69-widen", TENANT_A, ACTOR_A, "memory_list_user", "user", True, True)
        record(results, "memory-idempotent-and-claims",
               memory.get("outcome") == "issued" and reused.get("outcome") == "reused"
               and memory.get("grant_id") == reused.get("grant_id") and other_actor.get("sqlstate") == "23505"
               and widened.get("sqlstate") == "22023",
               {"reused": reused.get("outcome"), "other_actor": other_actor.get("sqlstate"), "widened": widened.get("sqlstate")})
        cross_run = issue_run(authorizer, "day69-memory", TENANT_A, ACTOR_A, "thread-a")
        cross_expire = issue_expire(authorizer, "day69-memory", TENANT_A, SYSTEM, 10)
        record(results, "cross-kind-rejected", cross_run.get("sqlstate") == "23505" and cross_expire.get("sqlstate") == "23505",
               {"run": cross_run.get("sqlstate"), "expire": cross_expire.get("sqlstate")})

        run = issue_run(authorizer, "day69-run", TENANT_A, ACTOR_A, "thread-a")
        run_reused = issue_run(authorizer, "day69-run", TENANT_A, ACTOR_A, "thread-a")
        run_thread = issue_run(authorizer, "day69-run", TENANT_A, ACTOR_A, "thread-b")
        record(results, "run-idempotent", run.get("outcome") == "issued" and run_reused.get("outcome") == "reused"
               and run.get("grant_id") == run_reused.get("grant_id") and run_thread.get("sqlstate") == "23505",
               {"thread": run_thread.get("sqlstate")})

        user_expire = issue_expire(authorizer, "day69-expire-user", TENANT_A, ACTOR_A, 10)
        expire = issue_expire(authorizer, "day69-expire", TENANT_A, SYSTEM, 1)
        expire_reused = issue_expire(authorizer, "day69-expire", TENANT_A, SYSTEM, 1)
        expire_batch = issue_expire(authorizer, "day69-expire", TENANT_A, SYSTEM, 2)
        record(results, "expire-contract", user_expire.get("sqlstate") == "22023" and expire.get("outcome") == "issued"
               and expire_reused.get("outcome") == "reused" and expire_batch.get("sqlstate") == "23505",
               {"user": user_expire.get("sqlstate"), "batch": expire_batch.get("sqlstate")})

        app.execute("SELECT auth_unified_shadow.consume_grant(%s)", (memory["grant_id"],))
        before = visible(app)
        app.execute("SELECT set_config('app.tenant_id', %s, true)", (TENANT_B,))
        app.execute("SELECT set_config('app.tenant_memory_write', 'on', true)")
        tampered = visible(app)
        app.rollback()
        restored = issue_memory(authorizer, "day69-memory", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        record(results, "memory-rollback-and-guc", before == ["unified-a", "unified-due", "unified-fresh"] and tampered == before
               and restored.get("outcome") == "reused", {"rows": before, "restored": restored.get("outcome")})

        with app.transaction():
            app.execute("SELECT auth_unified_shadow.consume_grant(%s)", (memory["grant_id"],))
        app.commit()
        consumed = issue_memory(authorizer, "day69-memory", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        with app.transaction():
            empty = visible(app)
        app.rollback()
        record(results, "memory-consumed-and-no-context-reuse", consumed.get("outcome") == "consumed" and empty == [],
               {"outcome": consumed.get("outcome")})

        other = issue_memory(authorizer, "day69-other-tenant", TENANT_B, ACTOR_B, "memory_list_user", "user", False, False)
        with app.transaction():
            app.execute("SELECT auth_unified_shadow.consume_grant(%s)", (other["grant_id"],))
            other_rows = visible(app)
        app.commit()
        record(results, "cross-tenant-denied", other_rows == ["unified-b"], {"rows": other_rows})

        app.execute("SELECT auth_unified_shadow.consume_run_grant(%s)", (run["grant_id"],))
        app.rollback()
        run_restored = issue_run(authorizer, "day69-run", TENANT_A, ACTOR_A, "thread-a")
        with app.transaction():
            run_row = app.execute("SELECT run_id::text, thread_id FROM auth_unified_shadow.consume_run_grant(%s)", (run["grant_id"],)).fetchone()
            write_attempt = app.execute("UPDATE auth_unified_shadow.memory_item SET content = 'qa-write' WHERE id = %s", (ROW_A,)).rowcount
        app.commit()
        attached = None
        attach_state = None
        with app.transaction():
            try:
                attached = app.execute("SELECT thread_id FROM auth_unified_shadow.attach_run(%s)", (run_row[0],)).fetchone()[0]
            except psycopg.Error as exc:
                attach_state = exc.sqlstate
        app.commit()
        write_flag = superuser.execute(
            "SELECT allow_tenant_write, count(*) FROM auth_unified_shadow.run_authorization WHERE request_id = 'day69-run' GROUP BY 1"
        ).fetchone()
        record(results, "run-rollback-attach-and-no-write",
               run_restored.get("outcome") == "reused" and write_attempt == 0 and attached == "thread-a"
               and write_flag is not None and write_flag[0] is False and write_flag[1] == 1,
               {"restored": run_restored.get("outcome"), "write_attempt": write_attempt, "thread": attached, "attach_state": attach_state})
        run_consumed = issue_run(authorizer, "day69-run", TENANT_A, ACTOR_A, "thread-a")
        authorizer.execute("SELECT auth_unified_shadow.revoke_run(%s)", (run_row[0],))
        authorizer.commit()
        revoked = error_state(app, "SELECT thread_id FROM auth_unified_shadow.attach_run(%s)", (run_row[0],))
        record(results, "run-consumed-and-revoke", run_consumed.get("outcome") == "consumed" and revoked == "28000",
               {"outcome": run_consumed.get("outcome"), "revoked": revoked})

        with app.transaction():
            app.execute("SELECT auth_unified_shadow.consume_expire_grant(%s)", (expire["grant_id"],))
            first = app.execute(
                """
                WITH due AS (
                    SELECT id FROM auth_unified_shadow.memory_item
                    WHERE status = 'active' AND expires_at IS NOT NULL AND expires_at <= pg_catalog.clock_timestamp()
                    ORDER BY id LIMIT 1 FOR UPDATE
                )
                UPDATE auth_unified_shadow.memory_item AS item
                SET status = 'expired', version = item.version + 1, updated_at = pg_catalog.clock_timestamp(), updated_by = %s
                FROM due WHERE item.id = due.id
                RETURNING item.content
                """,
                (SYSTEM,),
            ).fetchall()
            overflow = error_state(app, """
                UPDATE auth_unified_shadow.memory_item
                SET status = 'expired', version = version + 1, updated_at = pg_catalog.clock_timestamp(), updated_by = %s
                WHERE id = %s AND status = 'active'
                """, (SYSTEM, ROW_SHARED))
            app.execute(
                """
                INSERT INTO auth_unified_shadow.memory_audit (memory_id, tenant_id, actor_id, action, request_id, content_sha256)
                VALUES (%s, %s, %s, 'expire', 'day69-expire', %s)
                """,
                (ROW_DUE, TENANT_A, SYSTEM, digest("unified-due")),
            )
            forged = error_state(app, """
                INSERT INTO auth_unified_shadow.memory_audit (memory_id, tenant_id, actor_id, action, request_id, content_sha256)
                VALUES (%s, %s, %s, 'expire', 'day69-forged', %s)
                """, (ROW_DUE, TENANT_A, ACTOR_A, digest("unified-due")))
        app.commit()
        due_row = superuser.execute("SELECT content, status FROM auth_unified_shadow.memory_item WHERE id = %s", (ROW_DUE,)).fetchone()
        shared_row = superuser.execute("SELECT status FROM auth_unified_shadow.memory_item WHERE id = %s", (ROW_SHARED,)).fetchone()[0]
        fresh_row = superuser.execute("SELECT status FROM auth_unified_shadow.memory_item WHERE id = %s", (ROW_FRESH,)).fetchone()[0]
        other_tenant = superuser.execute("SELECT status FROM auth_unified_shadow.memory_item WHERE id = %s", (ROW_B,)).fetchone()[0]
        record(results, "expire-content-audit-and-batch",
               [row[0] for row in first] == ["unified-due"] and due_row[0] == "unified-due" and due_row[1] == "expired"
               and overflow == "42501" and forged == "42501" and shared_row == "active" and fresh_row == "active" and other_tenant == "active",
               {"overflow": overflow, "forged": forged, "shared": shared_row})

        rest = issue_expire(authorizer, "day69-expire-rest", TENANT_A, SYSTEM, 100)
        with app.transaction():
            app.execute("SELECT auth_unified_shadow.consume_expire_grant(%s)", (rest["grant_id"],))
            app.execute("SELECT set_config('app.tenant_id', %s, true)", (TENANT_B,))
            changed = app.execute(
                """
                UPDATE auth_unified_shadow.memory_item
                SET status = 'expired', version = version + 1, updated_at = pg_catalog.clock_timestamp(), updated_by = %s
                WHERE status = 'active' AND expires_at IS NOT NULL AND expires_at <= pg_catalog.clock_timestamp()
                RETURNING content
                """,
                (SYSTEM,),
            ).fetchall()
        app.commit()
        shared_after = superuser.execute("SELECT status FROM auth_unified_shadow.memory_item WHERE id = %s", (ROW_SHARED,)).fetchone()[0]
        tenant_b_after = superuser.execute("SELECT status FROM auth_unified_shadow.memory_item WHERE id = %s", (ROW_B,)).fetchone()[0]
        record(results, "expire-rest-ignores-guc", [row[0] for row in changed] == ["unified-shared"] and shared_after == "expired" and tenant_b_after == "active",
               {"changed": [row[0] for row in changed]})
        again = issue_expire(authorizer, "day69-expire-repeat", TENANT_A, SYSTEM, 100)
        with app.transaction():
            app.execute("SELECT auth_unified_shadow.consume_expire_grant(%s)", (again["grant_id"],))
            repeated = app.execute(
                """
                UPDATE auth_unified_shadow.memory_item
                SET status = 'expired', version = version + 1, updated_by = %s
                WHERE status = 'active' AND expires_at <= pg_catalog.clock_timestamp()
                """,
                (SYSTEM,),
            ).rowcount
        app.commit()
        record(results, "expire-repeat", repeated == 0, {"rows": repeated})

        list_grant = issue_memory(authorizer, "day69-list-no-expire", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        with app.transaction():
            app.execute("SELECT auth_unified_shadow.consume_grant(%s)", (list_grant["grant_id"],))
            blocked = app.execute(
                "UPDATE auth_unified_shadow.memory_item SET status = 'expired', updated_by = %s WHERE id = %s",
                (SYSTEM, ROW_FRESH),
            ).rowcount
        app.rollback()
        record(results, "list-grant-cannot-expire", blocked == 0, {"rows": blocked})
        live_memory = issue_memory(authorizer, "day69-live-memory", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        live_expire = issue_expire(authorizer, "day69-live-expire", TENANT_A, SYSTEM, 10)
        live_run = issue_run(authorizer, "day69-live-run", TENANT_A, ACTOR_A, "thread-live")
        record(results, "grant-types-cannot-impersonate",
               error_state(app, "SELECT auth_unified_shadow.consume_grant(%s)", (live_expire["grant_id"],)) == "28000"
               and error_state(app, "SELECT auth_unified_shadow.consume_expire_grant(%s)", (live_memory["grant_id"],)) == "28000"
               and error_state(app, "SELECT auth_unified_shadow.consume_grant(%s)", (live_run["grant_id"],)) == "28000"
               and error_state(app, "SELECT auth_unified_shadow.consume_run_grant(%s)", (live_memory["grant_id"],)) == "28000",
               {})

        aged = issue_memory(authorizer, "day69-aged", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        superuser.execute("UPDATE auth_unified_shadow.authorization_grant SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE grant_id = %s", (aged["grant_id"],))
        aged_consume = error_state(app, "SELECT auth_unified_shadow.consume_grant(%s)", (aged["grant_id"],))
        aged_again = issue_memory(authorizer, "day69-aged", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        record(results, "expired-grant-rejected", aged_consume == "28000" and aged_again.get("outcome") == "reused",
               {"consume": aged_consume, "issue": aged_again.get("outcome")})

        production_state = None
        production_password = env.get("AGENT_APP_PASSWORD")
        if production_password:
            production_app = connect(env, "agent_app", production_password)
            try:
                production_state = error_state(
                    production_app, "SELECT count(*) FROM auth_unified_shadow.authorization_grant")
            finally:
                production_app.close()
        record(results, "production-agent-app-cannot-read-grants", production_state == "42501",
               {"sqlstate": production_state})
        record(results, "app-cannot-issue-or-mutate",
               error_state(app, "SELECT auth_unified_shadow.issue_memory_grant(gen_random_uuid(), 'day69-app', %s, %s, 'memory_list_user', 'memory', NULL, 'user', false, false, NULL, NULL, NULL, pg_catalog.clock_timestamp() + interval '1 minute')", (TENANT_A, ACTOR_A)) == "42501"
               and error_state(app, "UPDATE auth_unified_shadow.authorization_grant SET action = 'memory_delete'") == "42501"
               and error_state(app, "INSERT INTO auth_unified_shadow.transaction_context (xact_id) VALUES (pg_catalog.pg_current_xact_id())") == "42501"
               and error_state(authorizer, "SELECT count(*) FROM auth_unified_shadow.authorization_grant") == "42501",
               {})

        pooled = issue_memory(authorizer, "day69-pool", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        pool = ConnectionPool(psycopg.conninfo.make_conninfo(
            host=env.get("POSTGRES_HOST", "127.0.0.1"), port=int(env.get("POSTGRES_PORT", "5432")),
            dbname=env["POSTGRES_DB"], user="agent_auth_shadow_app", password=passwords["agent_auth_shadow_app"],
        ), min_size=1, max_size=1, open=True)
        try:
            with pool.connection() as first:
                first.execute("SELECT auth_unified_shadow.consume_grant(%s)", (pooled["grant_id"],))
                first_rows = visible(first)
                first_pid = first.execute("SELECT pg_backend_pid()").fetchone()[0]
            with pool.connection() as second:
                second_rows = visible(second)
                second.rollback()
                second_pid = second.execute("SELECT pg_backend_pid()").fetchone()[0]
        finally:
            pool.close()
        record(results, "pool-does-not-inherit-context",
               first_rows == ["unified-a", "unified-due", "unified-fresh"] and second_rows == [] and first_pid == second_pid,
               {"rows": first_rows, "pid": [first_pid, second_pid]})

        race = issue_memory(authorizer, "day69-race", TENANT_A, ACTOR_A, "memory_list_user", "user", False, False)
        boxes = ["", ""]
        threads = [
            threading.Thread(target=race_consume, args=(env, passwords["agent_auth_shadow_app"], race["grant_id"], boxes, 0)),
            threading.Thread(target=race_consume, args=(env, passwords["agent_auth_shadow_app"], race["grant_id"], boxes, 1)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        record(results, "concurrent-consume", sorted(boxes) == ["28000", "ok"], {"workers": boxes})
    finally:
        authorizer.close()
        app.close()


def race_consume(env: dict[str, str], password: str, grant_id: str, boxes: list[str], index: int) -> None:
    connection = connect(env, "agent_auth_shadow_app", password)
    try:
        connection.execute("SET lock_timeout = '3s'")
        connection.execute("SELECT auth_unified_shadow.consume_grant(%s)", (grant_id,))
        connection.commit()
        boxes[index] = "ok"
    except psycopg.Error as exc:
        connection.rollback()
        boxes[index] = exc.sqlstate or "error"
    finally:
        connection.close()


def compile_and_run(java_class: str, sources: list[Path], classpath: str, process_env: dict[str, str], hidden: list[str]) -> dict[str, object]:
    output = Path(tempfile.mkdtemp(prefix="day69-java-"))
    compiled = subprocess.run(
        [str(JAVA / "javac.exe"), "--release", "25", "-encoding", "UTF-8", "-cp", classpath, "-d", str(output), *[str(path) for path in sources]],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )
    if compiled.returncode != 0:
        return {"executed": False, "reason": "javac failed", "compiler": redact(compiled.stdout + compiled.stderr, hidden)[:800]}
    process = subprocess.run(
        [str(JAVA / "java.exe"), "-cp", str(output) + os.pathsep + classpath, java_class],
        env=process_env, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=90,
    )
    parsed: dict[str, object] = {"cases": []}
    marker = process.stdout.rfind("DAY69_JSON:")
    start = process.stdout.find("{") if marker < 0 else marker + len("DAY69_JSON:")
    if start >= 0:
        payload = process.stdout[start:].splitlines()[0]
        try:
            parsed = json.loads(payload)
        except json.JSONDecodeError:
            parsed = {"cases": [], "parse_error": True, "stdout": redact(process.stdout, hidden)[:500]}
    return {
        "executed": True,
        "exit_code": process.returncode,
        "stderr": redact(process.stderr, hidden)[:500],
        "stdout_chars": len(process.stdout),
        "cases": parsed.get("cases", []),
        "parse_error": bool(parsed.get("parse_error")),
    }


def main() -> int:
    env = load_env(find_env())
    hidden = [env.get(name, "") for name in (
        "POSTGRES_PASSWORD", "AGENT_APP_PASSWORD", "AGENT_MIGRATOR_PASSWORD",
        "BUSINESS_APP_PASSWORD", "BUSINESS_MIGRATOR_PASSWORD", "JWT_SECRET", "REDIS_PASSWORD",
    )]
    passwords = {
        "agent_auth_shadow_authorizer": secrets.token_urlsafe(24),
        "agent_auth_shadow_app": secrets.token_urlsafe(24),
    }
    hidden.extend(passwords.values())
    superuser = psycopg.connect(
        host=env.get("POSTGRES_HOST", "127.0.0.1"), port=int(env.get("POSTGRES_PORT", "5432")),
        dbname=env["POSTGRES_DB"], user=env["POSTGRES_USER"], password=env["POSTGRES_PASSWORD"],
        connect_timeout=5, autocommit=True,
    )
    results: list[dict[str, object]] = []
    jdbc: dict[str, object] = {"executed": False}
    spring: dict[str, object] = {"executed": False}
    exit_code = 1
    try:
        before = snapshot(superuser)
        schemas = superuser.execute(
            """
            SELECT to_regnamespace('auth_shadow') IS NOT NULL,
                   to_regnamespace('auth_proto') IS NOT NULL,
                   to_regnamespace('memory_rls_shadow') IS NOT NULL,
                   to_regnamespace('expire_rls_shadow') IS NOT NULL,
                   to_regnamespace('auth') IS NOT NULL
            """
        ).fetchone()
        if not all(schemas[:4]):
            raise RuntimeError("Day65-68 shadow schemas must remain installed")
        if schemas[4]:
            raise RuntimeError("formal auth schema exists")
        apply_sql(superuser, HERE / "rollback.sql")
        superuser.execute("""
            CREATE ROLE agent_auth_shadow_unified_owner NOLOGIN
            NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS
            """)
        for role, password in passwords.items():
            superuser.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(role), sql.Literal(password)))
        apply_sql(superuser, HERE / "setup.sql")
        seed(superuser)
        run_sql(env, passwords, superuser, results)
        jdbc_sources = [
            ROOT / "backend-java/src/main/java/com/example/enterprise/internal/auth/AuthorizationGrantException.java",
            ROOT / "backend-java/src/main/java/com/example/enterprise/internal/auth/AuthorizationGrantWriter.java",
            ROOT / "backend-java/src/test/java/com/example/enterprise/internal/auth/UnifiedGrantJdbcProbe.java",
        ]
        jdbc_env = os.environ.copy()
        jdbc_env.update({
            "PGHOST": env.get("POSTGRES_HOST", "127.0.0.1"),
            "PGPORT": env.get("POSTGRES_PORT", "5432"),
            "PGDATABASE": env["POSTGRES_DB"],
            "DAY69_AUTHORIZER_USER": "agent_auth_shadow_authorizer",
            "DAY69_AUTHORIZER_PASSWORD": passwords["agent_auth_shadow_authorizer"],
        })
        if (JAVA / "javac.exe").is_file() and JDBC_JAR.is_file():
            jdbc = compile_and_run(
                "com.example.enterprise.internal.auth.UnifiedGrantJdbcProbe",
                jdbc_sources, str(JDBC_JAR), jdbc_env, hidden,
            )
        else:
            jdbc = {"executed": False, "reason": "jdk or jdbc jar missing"}
        missing = [name for name in SPRING_JARS if not (M2 / name).is_file()]
        if not missing and (JAVA / "javac.exe").is_file():
            spring_env = os.environ.copy()
            spring_env.update({
                "ENTERPRISE_AUTH_DB_URL": f"jdbc:postgresql://{env.get('POSTGRES_HOST', '127.0.0.1')}:{env.get('POSTGRES_PORT', '5432')}/{env['POSTGRES_DB']}",
                "ENTERPRISE_AUTH_DB_PASSWORD": passwords["agent_auth_shadow_authorizer"],
            })
            spring = compile_and_run(
                "com.example.enterprise.internal.auth.UnifiedGrantSpringProbe",
                jdbc_sources + [
                    ROOT / "backend-java/src/main/java/com/example/enterprise/internal/auth/AuthorizationDataSourceCondition.java",
                    ROOT / "backend-java/src/main/java/com/example/enterprise/internal/auth/AuthorizationDataSourceConfig.java",
                    ROOT / "backend-java/src/test/java/com/example/enterprise/internal/auth/UnifiedGrantSpringProbe.java",
                ],
                os.pathsep.join(str(M2 / name) for name in SPRING_JARS),
                spring_env, hidden,
            )
            spring["launcher"] = "ApplicationContextRunner"
            spring["maven_test"] = False
        else:
            spring = {"executed": False, "reason": "spring jars missing", "missing": missing[:6]}
        after = snapshot(superuser)
        failed = [item["id"] for item in results if not item["passed"]]
        jdbc_failed = [item["id"] for item in jdbc.get("cases", []) if isinstance(item, dict) and not item.get("passed")]
        spring_failed = [item["id"] for item in spring.get("cases", []) if isinstance(item, dict) and not item.get("passed")]
        payload = {
            "server_version": superuser.execute("SHOW server_version").fetchone()[0],
            "formal_auth_schema": False,
            "previous_shadows_present": True,
            "redis_contacted": False,
            "maven_executable": None,
            "business_unchanged": before == after,
            "before": before,
            "after": after,
            "postgres_tests": results,
            "jdbc": jdbc,
            "spring": spring,
        }
        (HERE / "last_run_results.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"postgres={len(results)} failed={len(failed)} business_unchanged={before == after}")
        print(f"jdbc_exit={jdbc.get('exit_code')} jdbc_failed={len(jdbc_failed)} spring_exit={spring.get('exit_code')} spring_failed={len(spring_failed)}")
        for item in results:
            print(("PASS " if item["passed"] else "FAIL ") + str(item["id"]))
        jdbc_cases = [item for item in jdbc.get("cases", []) if isinstance(item, dict)]
        spring_cases = [item for item in spring.get("cases", []) if isinstance(item, dict)]
        exit_code = 0 if (
            not failed and before == after and jdbc.get("exit_code") == 0 and spring.get("exit_code") == 0
            and jdbc_cases and spring_cases and not jdbc.get("parse_error") and not spring.get("parse_error")
            and all(item.get("passed") for item in jdbc_cases)
            and all(item.get("passed") for item in spring_cases)
        ) else 1
    except Exception as exc:
        print("ERROR " + redact(str(exc), hidden))
        (HERE / "last_run_results.json").write_text(json.dumps({
            "error": redact(str(exc), hidden), "postgres_tests": results, "jdbc": jdbc, "spring": spring,
        }, indent=2), encoding="utf-8")
        exit_code = 1
    finally:
        superuser.close()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
