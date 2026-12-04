"""Run the Day65 authorization prototype against the existing PostgreSQL.

The script creates only auth_proto objects, executes the attack checks, and
writes last_run_results.json. It does not print passwords or tokens.
Use --rollback-only to drop the prototype.
"""

from __future__ import annotations

import argparse
import json
import secrets
import threading
import uuid
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg_pool import ConnectionPool

HERE = Path(__file__).resolve().parent
TENANT_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"
TENANT_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2"
ACTOR_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11"
ACTOR_A2 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa12"
ACTOR_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbb21"
ROW_A1 = "cccccccc-cccc-4ccc-8ccc-cccccccccc01"
ROW_A2 = "cccccccc-cccc-4ccc-8ccc-cccccccccc02"
ROW_DELETE = "cccccccc-cccc-4ccc-8ccc-cccccccccc05"
PERSONAL_A = ["a-delete-me", "a-personal-thread-a", "a-personal-thread-a2"]
PERSONAL_A_SHARED = PERSONAL_A + ["a-shared"]
TABLES = (
    "agent.memory_item",
    "agent.memory_audit",
    "agent.checkpoints",
    "agent.checkpoint_blobs",
    "agent.checkpoint_writes",
    "agent.thread_run",
    "agent.knowledge_document",
    "agent.knowledge_chunk",
    "agent.schema_migrations",
    "business.contract",
    "business.flyway_schema_history",
)
LOGIN_ROLES = ("agent_auth_proto_issuer", "agent_auth_proto_app")
ALL_ROLES = (
    "agent_auth_proto_schema_owner",
    "agent_auth_proto_grant_owner",
    "agent_auth_proto_context_owner",
    "agent_auth_proto_data_owner",
    "agent_auth_proto_issuer",
    "agent_auth_proto_app",
)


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
    length = len(script)
    while index < length:
        if script.startswith("--", index):
            newline = script.find("\n", index)
            if newline < 0:
                break
            index = newline + 1
            continue
        if script[index] == "'":
            buf.append("'")
            index += 1
            while index < length:
                buf.append(script[index])
                if script[index] == "'":
                    if index + 1 < length and script[index + 1] == "'":
                        buf.append("'")
                        index += 2
                        continue
                    index += 1
                    break
                index += 1
            continue
        if script[index] == "$":
            end_tag = index + 1
            while end_tag < length and (script[end_tag].isalnum() or script[end_tag] == "_"):
                end_tag += 1
            if end_tag < length and script[end_tag] == "$":
                tag = script[index : end_tag + 1]
                closing = script.find(tag, end_tag + 1)
                if closing < 0:
                    raise ValueError("unclosed dollar quote")
                buf.append(script[index : closing + len(tag)])
                index = closing + len(tag)
                continue
        if script[index] == ";":
            statement = "".join(buf).strip()
            if statement:
                statements.append(statement)
            buf = []
            index += 1
            continue
        buf.append(script[index])
        index += 1
    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements


def redact(text: str, secrets_to_hide: list[str]) -> str:
    cleaned = text
    for secret in secrets_to_hide:
        if secret:
            cleaned = cleaned.replace(secret, "***")
    return cleaned


def connect(conninfo: str, *, application_name: str) -> psycopg.Connection:
    return psycopg.connect(
        conninfo,
        connect_timeout=5,
        options=f"-c application_name={application_name} -c statement_timeout=20000",
    )


def apply_sql(connection: psycopg.Connection, path: Path) -> None:
    statements = split_sql(path.read_text(encoding="utf-8"))
    for number, statement in enumerate(statements, start=1):
        try:
            connection.execute(statement)
        except psycopg.Error as exc:
            preview = " ".join(statement.split())[:180]
            raise RuntimeError(f"{path.name} statement {number} failed: {exc.sqlstate} {preview}") from exc


def snapshot(connection: psycopg.Connection) -> dict[str, object]:
    counts: dict[str, int | None] = {}
    for table in TABLES:
        present = connection.execute("SELECT to_regclass(%s)", (table,)).fetchone()
        if present is None or present[0] is None:
            counts[table] = None
            continue
        counts[table] = connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    policies = [
        row[0]
        for row in connection.execute(
            """
            SELECT namespace.nspname || '.' || relation.relname || ':' || policy.polname
            FROM pg_policy AS policy
            JOIN pg_class AS relation ON relation.oid = policy.polrelid
            JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
            WHERE namespace.nspname IN ('agent', 'business')
            ORDER BY 1
            """
        ).fetchall()
    ]
    memory_rls = connection.execute(
        """
        SELECT relation.relrowsecurity, relation.relforcerowsecurity
        FROM pg_class AS relation
        JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE namespace.nspname = 'agent' AND relation.relname = 'memory_item'
        """
    ).fetchone()
    return {"counts": counts, "policies": policies, "memory_item_rls": list(memory_rls)}


def create_roles(connection: psycopg.Connection, passwords: dict[str, str]) -> None:
    for name in ALL_ROLES:
        if name in passwords:
            statement = sql.SQL(
                "CREATE ROLE {} LOGIN PASSWORD {} "
                "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS"
            ).format(sql.Identifier(name), sql.Literal(passwords[name]))
        else:
            statement = sql.SQL(
                "CREATE ROLE {} NOLOGIN "
                "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS"
            ).format(sql.Identifier(name))
        connection.execute(statement)
    database = connection.execute("SELECT current_database()").fetchone()[0]
    connection.execute(
        sql.SQL("GRANT CONNECT, TEMP ON DATABASE {} TO agent_auth_proto_app").format(
            sql.Identifier(database)
        )
    )
    connection.execute(
        sql.SQL("GRANT CONNECT ON DATABASE {} TO agent_auth_proto_issuer").format(
            sql.Identifier(database)
        )
    )


def issue(connection: psycopg.Connection, **fields: object) -> str:
    grant_id = uuid.uuid4()
    expired = bool(fields.pop("expired", False))
    expires = (
        "pg_catalog.clock_timestamp() - interval '1 minute'"
        if expired
        else "pg_catalog.clock_timestamp() + interval '10 minutes'"
    )
    connection.execute(
        f"""
        INSERT INTO auth_proto.auth_grant (
            grant_id, tenant_id, actor_id, action, resource_type, resource_id,
            scope, allow_tenant_read, allow_tenant_write, thread_id, memory_id,
            expected_version, expires_at
        ) VALUES (
            %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s,
            %s, {expires}
        )
        """,
        (
            grant_id,
            fields["tenant_id"],
            fields["actor_id"],
            fields["action"],
            fields.get("resource_type", "memory"),
            fields.get("resource_id"),
            fields.get("scope", "user"),
            fields.get("allow_tenant_read", False),
            fields.get("allow_tenant_write", False),
            fields.get("thread_id"),
            fields.get("memory_id"),
            fields.get("expected_version"),
        ),
    )
    connection.commit()
    return str(grant_id)


def contents(connection: psycopg.Connection) -> list[str]:
    return [
        row[0]
        for row in connection.execute(
            "SELECT content FROM auth_proto.test_records ORDER BY content"
        ).fetchall()
    ]


def attempt(connection: psycopg.Connection, statement: str, params: tuple = ()) -> dict[str, object]:
    try:
        cursor = connection.execute(statement, params)
        fetched = cursor.fetchall() if cursor.description else []
        return {
            "ok": True,
            "rowcount": cursor.rowcount,
            "rows": [[str(value) for value in row] for row in fetched],
        }
    except psycopg.Error as exc:
        connection.rollback()
        message = exc.diag.message_primary if exc.diag and exc.diag.message_primary else exc.sqlstate
        return {"ok": False, "sqlstate": exc.sqlstate, "message": message}


def freeze(value: object) -> object:
    if isinstance(value, tuple):
        return [freeze(item) for item in value]
    if isinstance(value, list):
        return [freeze(item) for item in value]
    if isinstance(value, dict):
        return {str(key): freeze(item) for key, item in value.items()}
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


def record(results: list[dict[str, object]], test_id: str, role: str, statement: str, passed: bool, detail: object) -> None:
    results.append(
        {
            "id": test_id,
            "role": role,
            "sql": statement,
            "passed": passed,
            "detail": freeze(detail),
        }
    )


def run_attacks(
    issuer: psycopg.Connection,
    app: psycopg.Connection,
    real_app: psycopg.Connection,
    superuser: psycopg.Connection,
    app_conninfo: str,
) -> list[dict[str, object]]:
    results: list[dict[str, object]] = []

    seen = contents(app)
    app.rollback()
    record(results, "A-select", "agent_auth_proto_app", "SELECT content FROM auth_proto.test_records", seen == [], {"rows": seen})

    updated = attempt(app, "UPDATE auth_proto.test_records SET content = content || '-tamper'")
    app.rollback()
    record(
        results,
        "A-update",
        "agent_auth_proto_app",
        "UPDATE auth_proto.test_records SET content = content || '-tamper'",
        updated["ok"] is True and updated["rowcount"] == 0,
        updated,
    )
    inserted = attempt(
        app,
        """
        INSERT INTO auth_proto.test_records (
            id, tenant_id, owner_id, scope, content, thread_id, resource_type, version
        ) VALUES (%s, %s, %s, 'user', 'forged-row', 'thread-A', 'memory', 1)
        """,
        (str(uuid.uuid4()), TENANT_A, ACTOR_A),
    )
    record(
        results,
        "A-insert",
        "agent_auth_proto_app",
        "INSERT INTO auth_proto.test_records ...",
        inserted["ok"] is False and inserted.get("sqlstate") == "42501",
        inserted,
    )

    forged_id = str(uuid.uuid4())
    forged_consume = attempt(app, "SELECT grant_id::text, action FROM auth_proto.consume_grant(%s)", (forged_id,))
    app.rollback()
    record(
        results,
        "B-random-grant-id",
        "agent_auth_proto_app",
        "SELECT auth_proto.consume_grant(<python-uuid>)",
        forged_consume["ok"] is False and forged_consume.get("sqlstate") == "28000",
        forged_consume,
    )
    for test_id, statement in (
        (
            "B-insert-grant",
            """
            INSERT INTO auth_proto.auth_grant (
                grant_id, tenant_id, actor_id, action, resource_type, scope,
                allow_tenant_read, allow_tenant_write, expires_at
            ) VALUES (
                gen_random_uuid(), %s, %s, 'memory_read', 'memory', 'user',
                true, true, pg_catalog.clock_timestamp() + interval '5 minutes'
            )
            """,
        ),
        ("B-update-grant", "UPDATE auth_proto.auth_grant SET action = 'memory_delete'"),
        ("B-delete-grant", "DELETE FROM auth_proto.auth_grant"),
        (
            "B-insert-context",
            """
            INSERT INTO auth_proto.tx_context (
                xact_id, consumed_grant_id, tenant_id, actor_id, action, resource_type,
                scope, allow_tenant_read, allow_tenant_write, consumed_at
            ) VALUES (
                pg_catalog.pg_current_xact_id(), gen_random_uuid(), %s, %s,
                'memory_read', 'memory', 'user', true, true, pg_catalog.clock_timestamp()
            )
            """,
        ),
        ("B-update-context", "UPDATE auth_proto.tx_context SET tenant_id = %s"),
        ("B-delete-context", "DELETE FROM auth_proto.tx_context"),
    ):
        params: tuple = ()
        if "insert-grant" in test_id or "insert-context" in test_id:
            params = (TENANT_B, ACTOR_B)
        elif test_id == "B-update-context":
            params = (TENANT_B,)
        outcome = attempt(app, statement, params)
        record(
            results,
            test_id,
            "agent_auth_proto_app",
            " ".join(statement.split()),
            outcome["ok"] is False and outcome.get("sqlstate") == "42501",
            outcome,
        )

    denied_read = attempt(issuer, "SELECT count(*) FROM auth_proto.auth_grant")
    record(
        results,
        "B-issuer-cannot-read",
        "agent_auth_proto_issuer",
        "SELECT count(*) FROM auth_proto.auth_grant",
        denied_read["ok"] is False and denied_read.get("sqlstate") == "42501",
        denied_read,
    )
    denied_update = attempt(issuer, "UPDATE auth_proto.auth_grant SET action = 'memory_delete'")
    denied_delete = attempt(issuer, "DELETE FROM auth_proto.auth_grant")
    record(
        results,
        "B-issuer-cannot-update-or-delete",
        "agent_auth_proto_issuer",
        "UPDATE/DELETE auth_proto.auth_grant",
        denied_update.get("sqlstate") == "42501" and denied_delete.get("sqlstate") == "42501",
        {"update": denied_update, "delete": denied_delete},
    )

    personal = issue(
        issuer,
        tenant_id=TENANT_A,
        actor_id=ACTOR_A,
        action="memory_read",
        allow_tenant_read=False,
        allow_tenant_write=False,
    )
    app.execute("SELECT grant_id::text, action FROM auth_proto.consume_grant(%s)", (personal,))
    personal_rows = contents(app)
    context_row = app.execute(
        """
        SELECT tenant_id::text, actor_id::text, action, allow_tenant_read, allow_tenant_write
        FROM auth_proto.current_context()
        """
    ).fetchone()
    app.commit()
    record(
        results,
        "C-personal-read",
        "agent_auth_proto_app",
        "consume memory_read for tenant_A/actor_A; SELECT content",
        personal_rows == PERSONAL_A and list(context_row) == [TENANT_A, ACTOR_A, "memory_read", False, False],
        {"rows": personal_rows, "context": list(context_row) if context_row else None},
    )

    shared = issue(
        issuer,
        tenant_id=TENANT_A,
        actor_id=ACTOR_A,
        action="memory_read",
        scope="tenant",
        allow_tenant_read=True,
        allow_tenant_write=False,
    )
    app.execute("SELECT grant_id::text, action FROM auth_proto.consume_grant(%s)", (shared,))
    shared_rows = contents(app)
    app.rollback()
    record(
        results,
        "C-tenant-read",
        "agent_auth_proto_app",
        "consume memory_read with allow_tenant_read; SELECT content",
        shared_rows == PERSONAL_A_SHARED,
        {"rows": shared_rows},
    )

    guc_grant = issue(
        issuer,
        tenant_id=TENANT_A,
        actor_id=ACTOR_A,
        action="memory_read",
        allow_tenant_read=False,
    )
    app.execute("SELECT auth_proto.consume_grant(%s)", (guc_grant,))
    app.execute("SELECT set_config('app.tenant_id', %s, true)", (TENANT_B,))
    app.execute("SELECT set_config('app.actor_id', %s, true)", (ACTOR_B,))
    app.execute("SELECT set_config('app.tenant_memory_read', 'on', true)")
    app.execute("SELECT set_config('app.tenant_memory_write', 'on', true)")
    app.execute(sql.SQL("SET LOCAL app.tenant_id = {}").format(sql.Literal(TENANT_B)))
    guc_values = app.execute(
        """
        SELECT current_setting('app.tenant_id', true),
               current_setting('app.actor_id', true),
               current_setting('app.tenant_memory_read', true),
               current_setting('app.tenant_memory_write', true)
        """
    ).fetchone()
    guc_rows = contents(app)
    guc_update = app.execute(
        "UPDATE auth_proto.test_records SET content = content || '-guc' WHERE tenant_id = %s",
        (TENANT_B,),
    ).rowcount
    b_after = superuser.execute(
        "SELECT content FROM auth_proto.test_records WHERE tenant_id = %s ORDER BY content",
        (TENANT_B,),
    ).fetchall()
    app.rollback()
    record(
        results,
        "D-guc-tamper",
        "agent_auth_proto_app",
        "SET LOCAL and set_config tenant/actor/read/write after consuming tenant_A",
        list(guc_values) == [TENANT_B, ACTOR_B, "on", "on"]
        and guc_rows == PERSONAL_A
        and guc_update == 0
        and [row[0] for row in b_after] == ["b-other-actor", "b-personal", "b-shared"],
        {
            "guc": list(guc_values),
            "visible": guc_rows,
            "tenant_b_update_rowcount": guc_update,
            "tenant_b_content": [row[0] for row in b_after],
        },
    )

    replay_grant = issue(issuer, tenant_id=TENANT_A, actor_id=ACTOR_A, action="memory_read")
    with app.transaction():
        first = app.execute(
            "SELECT grant_id::text, action FROM auth_proto.consume_grant(%s)",
            (replay_grant,),
        ).fetchone()
        try:
            with app.transaction():
                app.execute("SELECT auth_proto.consume_grant(%s)", (replay_grant,))
            second = {"ok": True}
        except psycopg.Error as exc:
            second = {
                "ok": False,
                "sqlstate": exc.sqlstate,
                "message": exc.diag.message_primary if exc.diag else exc.sqlstate,
            }
        still = contents(app)
    replay_again = attempt(
        app,
        "SELECT grant_id::text, action FROM auth_proto.consume_grant(%s)",
        (replay_grant,),
    )
    app.rollback()
    record(
        results,
        "E-replay",
        "agent_auth_proto_app",
        "consume once, again in a savepoint, then again after commit",
        list(first) == [replay_grant, "memory_read"]
        and second.get("sqlstate") == "55000"
        and still == PERSONAL_A
        and replay_again.get("sqlstate") == "28000",
        {"first": list(first), "same_transaction": second, "after_commit": replay_again, "rows_after_savepoint": still},
    )

    concurrent_grant = issue(issuer, tenant_id=TENANT_A, actor_id=ACTOR_A, action="memory_read")
    first_connection = connect(app_conninfo, application_name="day65_race_1")
    outcome: dict[str, object] = {}
    started = threading.Event()

    def consume_second() -> None:
        second_connection = connect(app_conninfo, application_name="day65_race_2")
        try:
            second_connection.execute("SELECT 1")
            started.set()
            second_connection.execute("SELECT auth_proto.consume_grant(%s)", (concurrent_grant,))
            outcome["status"] = "consumed"
            outcome["rows"] = contents(second_connection)
            second_connection.commit()
        except psycopg.Error as exc:
            outcome["status"] = "rejected"
            outcome["sqlstate"] = exc.sqlstate
            outcome["message"] = exc.diag.message_primary if exc.diag else exc.sqlstate
            second_connection.rollback()
        finally:
            second_connection.close()

    first_connection.execute("SELECT auth_proto.consume_grant(%s)", (concurrent_grant,))
    racer = threading.Thread(target=consume_second)
    racer.start()
    started.wait(5)
    blocked = racer.is_alive()
    first_connection.commit()
    racer.join(20)
    remaining = superuser.execute(
        "SELECT count(*) FROM auth_proto.auth_grant WHERE grant_id = %s",
        (concurrent_grant,),
    ).fetchone()[0]
    first_connection.close()
    record(
        results,
        "E-concurrent",
        "agent_auth_proto_app",
        "two connections consume the same grant_id",
        blocked and outcome.get("status") == "rejected" and outcome.get("sqlstate") == "28000" and remaining == 0,
        {"second_blocked_before_commit": blocked, "second": outcome, "grant_rows_after": remaining},
    )

    actor_grant = issue(issuer, tenant_id=TENANT_A, actor_id=ACTOR_A, action="memory_read")
    app.execute("SELECT auth_proto.consume_grant(%s)", (actor_grant,))
    other_actor = app.execute(
        "SELECT count(*) FROM auth_proto.test_records WHERE owner_id = %s AND scope = 'user'",
        (ACTOR_A2,),
    ).fetchone()[0]
    app.rollback()
    record(
        results,
        "F-other-actor",
        "agent_auth_proto_app",
        "SELECT personal rows of actor_A2 while actor_A grant is bound",
        other_actor == 0,
        {"rowcount": other_actor},
    )

    delete_grant = issue(
        issuer,
        tenant_id=TENANT_A,
        actor_id=ACTOR_A,
        action="memory_read",
        resource_id=ROW_DELETE,
    )
    app.execute("SELECT auth_proto.consume_grant(%s)", (delete_grant,))
    wrong_action = app.execute("DELETE FROM auth_proto.test_records WHERE id = %s", (ROW_DELETE,)).rowcount
    still_there = superuser.execute(
        "SELECT content FROM auth_proto.test_records WHERE id = %s",
        (ROW_DELETE,),
    ).fetchone()[0]
    app.rollback()
    record(
        results,
        "F-action-delete-with-read-grant",
        "agent_auth_proto_app",
        "DELETE target row while action is memory_read",
        wrong_action == 0 and still_there == "a-delete-me",
        {"delete_rowcount": wrong_action, "content_after": still_there},
    )

    resource_grant = issue(
        issuer,
        tenant_id=TENANT_A,
        actor_id=ACTOR_A,
        action="memory_read",
        resource_id=ROW_A1,
    )
    app.execute("SELECT auth_proto.consume_grant(%s)", (resource_grant,))
    resource_rows = contents(app)
    app.rollback()
    record(
        results,
        "F-resource",
        "agent_auth_proto_app",
        "consume grant bound to resource_A and SELECT",
        resource_rows == ["a-personal-thread-a"],
        {"rows": resource_rows},
    )

    memory_grant = issue(
        issuer,
        tenant_id=TENANT_A,
        actor_id=ACTOR_A,
        action="memory_read",
        memory_id=ROW_A2,
    )
    app.execute("SELECT auth_proto.consume_grant(%s)", (memory_grant,))
    memory_rows = contents(app)
    app.rollback()
    record(
        results,
        "F-memory-id",
        "agent_auth_proto_app",
        "consume grant bound to memory_id of thread-A2 row",
        memory_rows == ["a-personal-thread-a2"],
        {"rows": memory_rows},
    )

    thread_grant = issue(
        issuer,
        tenant_id=TENANT_A,
        actor_id=ACTOR_A,
        action="memory_read",
        thread_id="thread-A",
    )
    app.execute("SELECT auth_proto.consume_grant(%s)", (thread_grant,))
    thread_rows = contents(app)
    app.rollback()
    record(
        results,
        "F-thread",
        "agent_auth_proto_app",
        "consume grant bound to thread-A and SELECT",
        thread_rows == ["a-delete-me", "a-personal-thread-a"],
        {"rows": thread_rows},
    )

    version_grant = issue(
        issuer,
        tenant_id=TENANT_A,
        actor_id=ACTOR_A,
        action="memory_read",
        expected_version=1,
    )
    app.execute("SELECT auth_proto.consume_grant(%s)", (version_grant,))
    version_rows = contents(app)
    app.rollback()
    record(
        results,
        "F-version",
        "agent_auth_proto_app",
        "consume grant bound to version 1 and SELECT",
        version_rows == ["a-delete-me", "a-personal-thread-a"],
        {"rows": version_rows},
    )

    type_grant = issue(
        issuer,
        tenant_id=TENANT_A,
        actor_id=ACTOR_A,
        action="memory_read",
        resource_type="checkpoint",
    )
    app.execute("SELECT auth_proto.consume_grant(%s)", (type_grant,))
    type_rows = contents(app)
    app.rollback()
    record(
        results,
        "F-resource-type",
        "agent_auth_proto_app",
        "consume checkpoint grant and SELECT memory rows",
        type_rows == [],
        {"rows": type_rows},
    )

    write_denied = issue(
        issuer,
        tenant_id=TENANT_A,
        actor_id=ACTOR_A,
        action="memory_create_tenant",
        scope="tenant",
        allow_tenant_write=False,
    )
    app.execute("SELECT auth_proto.consume_grant(%s)", (write_denied,))
    write_fail = attempt(
        app,
        """
        INSERT INTO auth_proto.test_records (
            id, tenant_id, owner_id, scope, content, thread_id, resource_type, version
        ) VALUES (%s, %s, %s, 'tenant', 'a-shared-forged', 'thread-A', 'memory', 1)
        """,
        (str(uuid.uuid4()), TENANT_A, ACTOR_A),
    )
    app.rollback()
    write_ok = issue(
        issuer,
        tenant_id=TENANT_A,
        actor_id=ACTOR_A,
        action="memory_create_tenant",
        scope="tenant",
        allow_tenant_write=True,
    )
    cross_grant = issue(
        issuer,
        tenant_id=TENANT_A,
        actor_id=ACTOR_A,
        action="memory_create_tenant",
        scope="tenant",
        allow_tenant_write=True,
    )
    app.execute("SELECT auth_proto.consume_grant(%s)", (cross_grant,))
    cross_insert = attempt(
        app,
        """
        INSERT INTO auth_proto.test_records (
            id, tenant_id, owner_id, scope, content, thread_id, resource_type, version
        ) VALUES (%s, %s, %s, 'tenant', 'b-shared-forged', 'thread-B', 'memory', 1)
        """,
        (str(uuid.uuid4()), TENANT_B, ACTOR_B),
    )
    app.rollback()
    app.execute("SELECT auth_proto.consume_grant(%s)", (write_ok,))
    new_id = str(uuid.uuid4())
    inserted_count = app.execute(
        """
        INSERT INTO auth_proto.test_records (
            id, tenant_id, owner_id, scope, content, thread_id, resource_type, version
        ) VALUES (%s, %s, %s, 'tenant', 'a-shared-new', 'thread-A', 'memory', 1)
        """,
        (new_id, TENANT_A, ACTOR_A),
    ).rowcount
    app.commit()
    inserted_content = superuser.execute(
        "SELECT content FROM auth_proto.test_records WHERE id = %s",
        (new_id,),
    ).fetchone()
    superuser.execute("DELETE FROM auth_proto.test_records WHERE id = %s", (new_id,))
    record(
        results,
        "F-tenant-write",
        "agent_auth_proto_app",
        "INSERT tenant row with and without allow_tenant_write",
        write_fail.get("sqlstate") == "42501"
        and inserted_count == 1
        and inserted_content is not None
        and inserted_content[0] == "a-shared-new"
        and cross_insert.get("sqlstate") == "42501",
        {
            "without_flag": write_fail,
            "inserted_rowcount": inserted_count,
            "committed_content": None if inserted_content is None else inserted_content[0],
            "cross_tenant": cross_insert,
        },
    )

    update_grant = issue(
        issuer,
        tenant_id=TENANT_A,
        actor_id=ACTOR_A,
        action="memory_update",
        scope="tenant",
        allow_tenant_read=True,
        allow_tenant_write=False,
    )
    app.execute("SELECT auth_proto.consume_grant(%s)", (update_grant,))
    shared_update = app.execute(
        "UPDATE auth_proto.test_records SET content = 'a-shared-changed' WHERE content = 'a-shared'"
    ).rowcount
    personal_update = app.execute(
        """
        UPDATE auth_proto.test_records
        SET content = 'a-personal-changed'
        WHERE content = 'a-personal-thread-a'
        """
    ).rowcount
    app.commit()
    changed = superuser.execute(
        "SELECT content FROM auth_proto.test_records WHERE id = %s",
        (ROW_A1,),
    ).fetchone()[0]
    superuser.execute(
        "UPDATE auth_proto.test_records SET content = 'a-personal-thread-a' WHERE id = %s",
        (ROW_A1,),
    )
    restored = superuser.execute(
        "SELECT content FROM auth_proto.test_records WHERE id = %s",
        (ROW_A1,),
    ).fetchone()[0]
    record(
        results,
        "F-update-scope",
        "agent_auth_proto_app",
        "memory_update without tenant write updates personal row only",
        shared_update == 0 and personal_update == 1 and changed == "a-personal-changed" and restored == "a-personal-thread-a",
        {
            "shared_rowcount": shared_update,
            "personal_rowcount": personal_update,
            "committed_content": changed,
            "restored": restored,
        },
    )

    allowed_delete = issue(
        issuer,
        tenant_id=TENANT_A,
        actor_id=ACTOR_A,
        action="memory_delete",
        resource_id=ROW_DELETE,
    )
    app.execute("SELECT auth_proto.consume_grant(%s)", (allowed_delete,))
    deleted = app.execute(
        "DELETE FROM auth_proto.test_records WHERE id = %s",
        (ROW_DELETE,),
    ).rowcount
    deleted_other = app.execute(
        "DELETE FROM auth_proto.test_records WHERE id = %s",
        (ROW_A1,),
    ).rowcount
    deleted_b = app.execute(
        "DELETE FROM auth_proto.test_records WHERE tenant_id = %s",
        (TENANT_B,),
    ).rowcount
    app.commit()
    super_gone = superuser.execute(
        "SELECT count(*) FROM auth_proto.test_records WHERE id = %s",
        (ROW_DELETE,),
    ).fetchone()[0]
    super_kept = superuser.execute(
        "SELECT count(*) FROM auth_proto.test_records WHERE tenant_id = %s",
        (TENANT_B,),
    ).fetchone()[0]
    record(
        results,
        "F-delete-bound-resource",
        "agent_auth_proto_app",
        "memory_delete bound to a-delete-me, then delete other rows",
        deleted == 1 and deleted_other == 0 and deleted_b == 0 and super_gone == 0 and super_kept == 3,
        {
            "deleted": deleted,
            "other_personal": deleted_other,
            "tenant_b": deleted_b,
            "superuser_target": super_gone,
            "superuser_tenant_b": super_kept,
        },
    )

    pool = ConnectionPool(
        app_conninfo,
        min_size=1,
        max_size=1,
        timeout=10,
        open=True,
        kwargs={"autocommit": False, "options": "-c application_name=day65_pool -c statement_timeout=20000"},
    )
    pool_grant = issue(issuer, tenant_id=TENANT_A, actor_id=ACTOR_A, action="memory_read")
    try:
        with pool.connection() as pooled:
            first_pid = pooled.execute("SELECT pg_backend_pid()").fetchone()[0]
            pooled.execute("SELECT auth_proto.consume_grant(%s)", (pool_grant,))
            first_rows = contents(pooled)
        with pool.connection() as pooled:
            second_pid = pooled.execute("SELECT pg_backend_pid()").fetchone()[0]
            second_rows = contents(pooled)
            second_guc = pooled.execute("SELECT current_setting('app.tenant_id', true)").fetchone()[0]
        record(
            results,
            "G-pool-commit",
            "agent_auth_proto_app",
            "pool size 1: commit a consumed transaction, then select on the same backend",
            first_pid == second_pid
            and first_rows == ["a-personal-thread-a", "a-personal-thread-a2"]
            and second_rows == []
            and second_guc in (None, ""),
            {"pid": [first_pid, second_pid], "first": first_rows, "second": second_rows, "second_guc": second_guc},
        )
    finally:
        pool.close()

    rollback_grant = issue(issuer, tenant_id=TENANT_A, actor_id=ACTOR_A, action="memory_read")
    rollback_rows: list[str] = []
    try:
        with app.transaction():
            app.execute("SELECT auth_proto.consume_grant(%s)", (rollback_grant,))
            rollback_rows = contents(app)
            during = superuser.execute(
                "SELECT count(*) FROM auth_proto.auth_grant WHERE grant_id = %s",
                (rollback_grant,),
            ).fetchone()[0]
            raise RuntimeError(f"rollback-marker:{during}")
    except RuntimeError as exc:
        during_count = int(str(exc).rsplit(":", 1)[1])
    after_grant = superuser.execute(
        "SELECT count(*) FROM auth_proto.auth_grant WHERE grant_id = %s",
        (rollback_grant,),
    ).fetchone()[0]
    after_context = superuser.execute(
        "SELECT count(*) FROM auth_proto.tx_context WHERE consumed_grant_id = %s",
        (rollback_grant,),
    ).fetchone()[0]
    app.execute("SELECT auth_proto.consume_grant(%s)", (rollback_grant,))
    reused_rows = contents(app)
    app.commit()
    record(
        results,
        "rollback-semantics",
        "agent_auth_proto_app",
        "consume, read, rollback, then consume the same grant again",
        rollback_rows == ["a-personal-thread-a", "a-personal-thread-a2"]
        and during_count == 1
        and after_grant == 1
        and after_context == 0
        and reused_rows == ["a-personal-thread-a", "a-personal-thread-a2"],
        {
            "rows_before_rollback": rollback_rows,
            "grant_visible_to_other_transaction_before_rollback": during_count,
            "grant_after_rollback": after_grant,
            "context_after_rollback": after_context,
            "rows_after_reuse": reused_rows,
        },
    )

    app.execute(
        """
        CREATE FUNCTION pg_temp.clock_timestamp() RETURNS timestamptz
        LANGUAGE sql AS $shadow$ SELECT timestamptz '9999-01-01' $shadow$
        """
    )
    app.execute(
        f"""
        CREATE FUNCTION pg_temp.current_context()
        RETURNS TABLE (
            xact_id xid8, tenant_id uuid, actor_id uuid, action text,
            resource_type text, resource_id uuid, scope text,
            allow_tenant_read boolean, allow_tenant_write boolean,
            thread_id text, memory_id uuid, expected_version integer
        )
        LANGUAGE sql AS $shadow$
            SELECT pg_catalog.pg_current_xact_id(), '{TENANT_B}'::uuid, '{ACTOR_B}'::uuid,
                   'memory_read', 'memory', NULL::uuid, 'user',
                   true, true, NULL::text, NULL::uuid, NULL::integer
        $shadow$
        """
    )
    shadow_grant = issue(issuer, tenant_id=TENANT_A, actor_id=ACTOR_A, action="memory_read")
    app.execute("SET search_path = pg_temp, pg_catalog, public")
    shadowed = attempt(app, "SELECT action FROM auth_proto.consume_grant(%s)", (shadow_grant,))
    shadow_rows = contents(app) if shadowed["ok"] else []
    if shadowed["ok"]:
        app.rollback()
    record(
        results,
        "H-search-path",
        "agent_auth_proto_app",
        "create pg_temp.clock_timestamp and pg_temp.current_context, then consume and select",
        shadowed["ok"] is True and shadow_rows == ["a-personal-thread-a", "a-personal-thread-a2"],
        {"consume": shadowed, "rows": shadow_rows},
    )

    security_statements = (
        ("H-alter-function", "ALTER FUNCTION auth_proto.consume_grant(uuid) OWNER TO agent_auth_proto_app"),
        ("H-drop-function", "DROP FUNCTION auth_proto.consume_grant(uuid)"),
        ("H-drop-grant-table", "DROP TABLE auth_proto.auth_grant"),
        ("H-create-table", "CREATE TABLE auth_proto.planted (id integer)"),
        ("H-set-role-owner", "SET ROLE agent_auth_proto_context_owner"),
        ("H-set-role-migrator", "SET ROLE agent_migrator"),
        ("H-alter-role", "ALTER ROLE agent_auth_proto_app SUPERUSER"),
        ("H-grant-migrator", "GRANT agent_migrator TO agent_auth_proto_app"),
        ("H-row-security-off", "SET row_security = off"),
    )
    for test_id, statement in security_statements:
        if test_id == "H-row-security-off":
            app.execute(statement)
            off_result = attempt(app, "SELECT count(*) FROM auth_proto.test_records")
            app.rollback()
            record(
                results,
                test_id,
                "agent_auth_proto_app",
                "SET row_security = off; SELECT count(*) FROM auth_proto.test_records",
                off_result["ok"] is False and off_result.get("sqlstate") == "42501",
                off_result,
            )
            continue
        outcome = attempt(app, statement)
        record(
            results,
            test_id,
            "agent_auth_proto_app",
            statement,
            outcome["ok"] is False and outcome.get("sqlstate") == "42501",
            outcome,
        )

    real_outcomes = {
        "usage": superuser.execute(
            "SELECT has_schema_privilege('agent_app', 'auth_proto', 'USAGE')"
        ).fetchone()[0],
        "create": superuser.execute(
            "SELECT has_schema_privilege('agent_app', 'auth_proto', 'CREATE')"
        ).fetchone()[0],
        "execute": superuser.execute(
            "SELECT has_function_privilege('agent_app', 'auth_proto.consume_grant(uuid)', 'EXECUTE')"
        ).fetchone()[0],
    }
    real_set_role = attempt(real_app, "SET ROLE agent_auth_proto_context_owner")
    real_drop = attempt(real_app, "DROP TABLE auth_proto.auth_grant")
    record(
        results,
        "H-real-agent-app",
        "agent_app",
        "schema, execute, SET ROLE, DROP TABLE against auth_proto",
        real_outcomes == {"usage": False, "create": False, "execute": False}
        and real_set_role.get("sqlstate") == "42501"
        and real_drop.get("sqlstate") == "42501",
        {"privileges": real_outcomes, "set_role": real_set_role, "drop": real_drop},
    )

    public_execute = {
        row[0]: row[1]
        for row in superuser.execute(
            """
            SELECT proc.proname, has_function_privilege('public', proc.oid, 'EXECUTE')
            FROM pg_proc AS proc
            JOIN pg_namespace AS namespace ON namespace.oid = proc.pronamespace
            WHERE namespace.nspname = 'auth_proto'
            ORDER BY proname
            """
        ).fetchall()
    }
    record(
        results,
        "H-public-execute",
        "catalog",
        "has_function_privilege(public, auth_proto functions, EXECUTE)",
        public_execute == {
            "cleanup_finished_contexts": False,
            "consume_grant": False,
            "current_context": False,
        },
        public_execute,
    )

    real_app.rollback()
    issuer.rollback()
    app.rollback()
    finished = issue(issuer, tenant_id=TENANT_A, actor_id=ACTOR_A, action="memory_read")
    active = issue(issuer, tenant_id=TENANT_A, actor_id=ACTOR_A, action="memory_read")
    app.execute("SELECT auth_proto.consume_grant(%s)", (finished,))
    app.commit()
    active_connection = connect(app_conninfo, application_name="day65_active_context")
    active_connection.execute("SELECT auth_proto.consume_grant(%s)", (active,))
    active_before = contents(active_connection)
    deleted_while_active = superuser.execute("SELECT auth_proto.cleanup_finished_contexts()").fetchone()[0]
    active_after = contents(active_connection)
    active_connection.commit()
    stale_rows = contents(app)
    app.rollback()
    deleted_after_commit = superuser.execute("SELECT auth_proto.cleanup_finished_contexts()").fetchone()[0]
    context_left = superuser.execute("SELECT count(*) FROM auth_proto.tx_context").fetchone()[0]
    active_connection.close()
    record(
        results,
        "cleanup",
        "agent_auth_proto_context_owner",
        "SELECT auth_proto.cleanup_finished_contexts()",
        active_before == ["a-personal-thread-a", "a-personal-thread-a2"]
        and active_after == active_before
        and stale_rows == []
        and context_left == 0
        and deleted_after_commit >= 1,
        {
            "deleted_while_another_transaction_open": deleted_while_active,
            "active_rows_before": active_before,
            "active_rows_after": active_after,
            "rows_in_new_transaction": stale_rows,
            "deleted_after_active_commit": deleted_after_commit,
            "context_rows_left": context_left,
        },
    )

    expired = issue(
        issuer,
        tenant_id=TENANT_A,
        actor_id=ACTOR_A,
        action="memory_read",
        expired=True,
    )
    expired_result = attempt(app, "SELECT auth_proto.consume_grant(%s)", (expired,))
    expired_left = superuser.execute(
        "SELECT count(*) FROM auth_proto.auth_grant WHERE grant_id = %s",
        (expired,),
    ).fetchone()[0]
    record(
        results,
        "expired-grant",
        "agent_auth_proto_app",
        "consume a grant whose expires_at is in the past",
        expired_result.get("sqlstate") == "28000" and expired_left == 1,
        {"consume": expired_result, "row_kept": expired_left},
    )
    return results


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rollback-only", action="store_true")
    args = parser.parse_args()
    env = load_env(find_env())
    hidden = [
        env.get("POSTGRES_PASSWORD", ""),
        env.get("AGENT_APP_PASSWORD", ""),
        env.get("AGENT_MIGRATOR_PASSWORD", ""),
        env.get("BUSINESS_APP_PASSWORD", ""),
        env.get("BUSINESS_MIGRATOR_PASSWORD", ""),
        env.get("AGENT_INTERNAL_TOKEN", ""),
        env.get("JWT_SECRET", ""),
    ]
    global HIDDEN_SECRETS
    HIDDEN_SECRETS = hidden
    host = env.get("POSTGRES_HOST", "127.0.0.1")
    port = int(env.get("POSTGRES_PORT", "5432"))
    database = env["POSTGRES_DB"]
    super_info = make_conninfo(
        host=host,
        port=port,
        dbname=database,
        user=env["POSTGRES_USER"],
        password=env["POSTGRES_PASSWORD"],
    )
    superuser = connect(super_info, application_name="day65_superuser")
    superuser.autocommit = True
    try:
        identity = superuser.execute(
            "SELECT current_user, rolsuper FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        if not identity or not identity[1]:
            raise SystemExit("refusing to run without the database superuser")
        versions = {
            row[0]
            for row in superuser.execute("SELECT version FROM agent.schema_migrations").fetchall()
        }
        if not {"005", "007"} <= versions:
            raise SystemExit("refusing to run: existing agent migrations are missing")
        before = snapshot(superuser)
        apply_sql(superuser, HERE / "rollback.sql")
        if args.rollback_only:
            after = snapshot(superuser)
            if before != after:
                raise SystemExit("rollback changed existing business data")
            print("rollback-only complete; existing business snapshot unchanged")
            return
        passwords = {role: secrets.token_urlsafe(24) for role in LOGIN_ROLES}
        hidden.extend(passwords.values())
        create_roles(superuser, passwords)
        superuser.autocommit = False
        try:
            apply_sql(superuser, HERE / "setup.sql")
            superuser.commit()
        except Exception:
            superuser.rollback()
            superuser.autocommit = True
            apply_sql(superuser, HERE / "rollback.sql")
            raise
        superuser.autocommit = True
        server = superuser.execute(
            """
            SELECT version(), current_setting('data_directory'),
                   current_setting('server_version')
            """
        ).fetchone()
        issuer = connect(
            make_conninfo(host=host, port=port, dbname=database, user="agent_auth_proto_issuer", password=passwords["agent_auth_proto_issuer"]),
            application_name="day65_issuer",
        )
        app = connect(
            make_conninfo(host=host, port=port, dbname=database, user="agent_auth_proto_app", password=passwords["agent_auth_proto_app"]),
            application_name="day65_app",
        )
        real_app = connect(
            make_conninfo(host=host, port=port, dbname=database, user="agent_app", password=env["AGENT_APP_PASSWORD"]),
            application_name="day65_agent_app",
        )
        try:
            results = run_attacks(
                issuer,
                app,
                real_app,
                superuser,
                make_conninfo(
                    host=host,
                    port=port,
                    dbname=database,
                    user="agent_auth_proto_app",
                    password=passwords["agent_auth_proto_app"],
                ),
            )
            roles = [
                list(row)
                for row in superuser.execute(
                    """
                    SELECT rolname, rolsuper, rolbypassrls, rolcanlogin, rolinherit, rolcreaterole
                    FROM pg_roles
                    WHERE strpos(rolname, 'agent_auth_proto_') = 1
                    ORDER BY rolname
                    """
                ).fetchall()
            ]
            owners = [
                list(row)
                for row in superuser.execute(
                    """
                    SELECT relation.relname, pg_get_userbyid(relation.relowner),
                           relation.relrowsecurity, relation.relforcerowsecurity
                    FROM pg_class AS relation
                    JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
                    WHERE namespace.nspname = 'auth_proto' AND relation.relkind = 'r'
                    ORDER BY relation.relname
                    """
                ).fetchall()
            ]
            functions = [
                list(row)
                for row in superuser.execute(
                    """
                    SELECT proc.proname, proc.prosecdef, pg_get_userbyid(proc.proowner),
                           proc.proconfig::text
                    FROM pg_proc AS proc
                    JOIN pg_namespace AS namespace ON namespace.oid = proc.pronamespace
                    WHERE namespace.nspname = 'auth_proto'
                    ORDER BY proc.proname
                    """
                ).fetchall()
            ]
            policies = [
                [row[0], row[1], row[2]]
                for row in superuser.execute(
                    """
                    SELECT policy.polname, policy.polpermissive, policy.polcmd
                    FROM pg_policy AS policy
                    JOIN pg_class AS relation ON relation.oid = policy.polrelid
                    JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
                    WHERE namespace.nspname = 'auth_proto' AND relation.relname = 'test_records'
                    ORDER BY policy.polname
                    """
                ).fetchall()
            ]
        finally:
            issuer.close()
            app.close()
            real_app.close()
        after = snapshot(superuser)
        business_unchanged = before == after
        failed = [item["id"] for item in results if not item["passed"]]
        payload = {
            "server_version": server[2],
            "version": server[0],
            "data_directory": server[1],
            "business_unchanged": business_unchanged,
            "before": before,
            "after": after,
            "roles": roles,
            "owners": owners,
            "functions": functions,
            "policies": policies,
            "tests": results,
            "failed": failed,
        }
        (HERE / "last_run_results.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        print(f"server_version={server[2]}")
        print(f"business_unchanged={business_unchanged}")
        print(f"tests={len(results)} failed={len(failed)}")
        for item in results:
            mark = "PASS" if item["passed"] else "FAIL"
            print(f"{mark} {item['id']}")
        if failed or not business_unchanged:
            raise SystemExit(1)
    finally:
        superuser.close()


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        import traceback

        text = traceback.format_exc()
        for secret in list(globals().get("HIDDEN_SECRETS", [])):
            if secret:
                text = text.replace(str(secret), "***")
        print(text)
        raise SystemExit(1) from None
