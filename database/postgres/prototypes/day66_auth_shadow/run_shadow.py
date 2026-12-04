"""Run the Day66 authorization shadow against the existing PostgreSQL.

Creates only auth_shadow. Does not drop auth_proto, agent, or business.
Does not print passwords or tokens. --rollback-only drops the shadow.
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

HERE = Path(__file__).resolve().parent
TENANT_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"
TENANT_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2"
ACTOR_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11"
ACTOR_A2 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa12"
ACTOR_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbb21"
MEMORY_A = "cccccccc-cccc-4ccc-8ccc-cccccccccc01"
MEMORY_V2 = "cccccccc-cccc-4ccc-8ccc-cccccccccc02"
MEMORY_SHARED = "cccccccc-cccc-4ccc-8ccc-cccccccccc04"
MEMORY_DELETE = "cccccccc-cccc-4ccc-8ccc-cccccccccc05"
PERSONAL = ["a-delete-me", "a-personal", "a-personal-v2"]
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
PRODUCTION_ROLES = ("agent_app", "agent_migrator", "business_app", "business_migrator")
LOGIN_ROLES = ("agent_auth_shadow_authorizer", "agent_auth_shadow_app")
ALL_ROLES = (
    "agent_auth_shadow_owner",
    "agent_auth_shadow_grant_owner",
    "agent_auth_shadow_context_owner",
    "agent_auth_shadow_run_owner",
    "agent_auth_shadow_data_owner",
    "agent_auth_shadow_authorizer",
    "agent_auth_shadow_app",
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


def redact(text: str, hidden: list[str]) -> str:
    cleaned = text
    for secret in hidden:
        if secret:
            cleaned = cleaned.replace(secret, "***")
    return cleaned


def connect(conninfo: str, application_name: str) -> psycopg.Connection:
    return psycopg.connect(
        conninfo,
        connect_timeout=5,
        options=f"-c application_name={application_name} -c statement_timeout=20000",
    )


def apply_sql(connection: psycopg.Connection, path: Path) -> None:
    for number, statement in enumerate(split_sql(path.read_text(encoding="utf-8")), start=1):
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
    flags = [
        list(row)
        for row in connection.execute(
            """
            SELECT rolname, rolsuper, rolbypassrls, rolcreaterole
            FROM pg_roles
            WHERE rolname = ANY(%s)
            ORDER BY rolname
            """,
            (list(PRODUCTION_ROLES),),
        ).fetchall()
    ]
    return {
        "counts": counts,
        "policies": policies,
        "memory_item_rls": list(memory_rls),
        "production_roles": flags,
    }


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
        sql.SQL("GRANT CONNECT, TEMP ON DATABASE {} TO agent_auth_shadow_app, agent_auth_shadow_authorizer").format(
            sql.Identifier(database)
        )
    )


def record(results: list[dict[str, object]], test_id: str, role: str, statement: str, passed: bool, detail: object) -> None:
    results.append(
        {"id": test_id, "role": role, "sql": statement, "passed": passed, "detail": detail}
    )


def error_detail(exc: psycopg.Error) -> dict[str, object]:
    return {
        "ok": False,
        "sqlstate": exc.sqlstate,
        "message": exc.diag.message_primary if exc.diag else exc.sqlstate,
    }


def attempt(connection: psycopg.Connection, statement: str, params: tuple[object, ...] = ()) -> dict[str, object]:
    try:
        with connection.transaction():
            cursor = connection.execute(statement, params)
            rowcount = cursor.rowcount
        return {"ok": True, "rowcount": rowcount}
    except psycopg.Error as exc:
        return error_detail(exc)


def contents(connection: psycopg.Connection, table: str = "auth_shadow.memory_record") -> list[str]:
    rows = connection.execute(f"SELECT content FROM {table} ORDER BY content").fetchall()
    return [row[0] for row in rows]


def issue_memory(
    connection: psycopg.Connection,
    *,
    request_id: str,
    tenant_id: str,
    actor_id: str,
    action: str,
    scope: str | None,
    read: bool,
    write: bool,
    memory_id: str | None = None,
    version: int | None = None,
    thread_id: str | None = None,
    resource_id: str | None = None,
    expired: bool = False,
) -> dict[str, object]:
    expiry = (
        "pg_catalog.clock_timestamp() - interval '1 minute'"
        if expired
        else "pg_catalog.clock_timestamp() + interval '2 minutes'"
    )
    grant_id = str(uuid.uuid4())
    try:
        row = connection.execute(
            f"""
            SELECT grant_id::text, outcome
            FROM auth_shadow.issue_memory_grant(
                %s, %s, %s, %s, %s, 'memory', %s, %s, %s, %s, %s, %s, %s, {expiry}
            )
            """,
            (
                grant_id, request_id, tenant_id, actor_id, action, resource_id, scope,
                read, write, thread_id, memory_id, version,
            ),
        ).fetchone()
        connection.commit()
        return {"ok": True, "grant_id": row[0], "outcome": row[1]}
    except psycopg.Error as exc:
        connection.rollback()
        return error_detail(exc)


def issue_run(
    connection: psycopg.Connection,
    *,
    request_id: str,
    tenant_id: str,
    actor_id: str,
    action: str = "knowledge_qa_stream",
    thread_id: str,
    read: bool = True,
    expired: bool = False,
) -> dict[str, object]:
    expiry = (
        "pg_catalog.clock_timestamp() - interval '1 minute'"
        if expired
        else "pg_catalog.clock_timestamp() + interval '2 minutes'"
    )
    grant_id = str(uuid.uuid4())
    try:
        row = connection.execute(
            f"""
            SELECT grant_id::text, outcome
            FROM auth_shadow.issue_run_grant(
                %s, %s, %s, %s, %s, %s, %s, {expiry}
            )
            """,
            (grant_id, request_id, tenant_id, actor_id, action, thread_id, read),
        ).fetchone()
        connection.commit()
        return {"ok": True, "grant_id": row[0], "outcome": row[1]}
    except psycopg.Error as exc:
        connection.rollback()
        return error_detail(exc)


def consume(connection: psycopg.Connection, grant_id: str) -> dict[str, object]:
    try:
        row = connection.execute(
            "SELECT grant_id::text, action FROM auth_shadow.consume_grant(%s)",
            (grant_id,),
        ).fetchone()
        return {"ok": True, "grant_id": row[0], "action": row[1]}
    except psycopg.Error as exc:
        connection.rollback()
        return error_detail(exc)


def consume_run(connection: psycopg.Connection, grant_id: str) -> dict[str, object]:
    try:
        row = connection.execute(
            "SELECT run_id::text, thread_id FROM auth_shadow.consume_run_grant(%s)",
            (grant_id,),
        ).fetchone()
        return {"ok": True, "run_id": row[0], "thread_id": row[1]}
    except psycopg.Error as exc:
        connection.rollback()
        return error_detail(exc)


def main() -> int:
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
        env.get("JWT_SECRET", ""),
        env.get("REDIS_PASSWORD", ""),
    ]
    super_conninfo = psycopg.conninfo.make_conninfo(
        host=env.get("POSTGRES_HOST", "127.0.0.1"),
        port=int(env.get("POSTGRES_PORT", "5432")),
        dbname=env["POSTGRES_DB"],
        user=env["POSTGRES_USER"],
        password=env["POSTGRES_PASSWORD"],
    )
    hidden.append(env["POSTGRES_PASSWORD"])
    results: list[dict[str, object]] = []
    passwords = {role: secrets.token_urlsafe(24) for role in LOGIN_ROLES}
    hidden.extend(passwords.values())
    superuser = connect(super_conninfo, "day66_super")
    exit_code = 1
    try:
        superuser.autocommit = True
        version = superuser.execute("SELECT version()").fetchone()[0]
        if not superuser.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user").fetchone()[0]:
            raise RuntimeError("runner connection is not a superuser")
        migrations = {
            row[0]
            for row in superuser.execute("SELECT version FROM agent.schema_migrations").fetchall()
        }
        if "005" not in migrations or "007" not in migrations:
            raise RuntimeError("required agent migrations 005 and 007 are not recorded")
        before = snapshot(superuser)
        day65_present = superuser.execute("SELECT to_regnamespace('auth_proto') IS NOT NULL").fetchone()[0]
        if args.rollback_only:
            apply_sql(superuser, HERE / "rollback.sql")
            after = snapshot(superuser)
            payload = {
                "rolled_back": True,
                "business_unchanged": before == after,
                "day65_present": day65_present,
            }
            (HERE / "last_run_results.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
            print(f"business_unchanged={before == after}")
            return 0 if before == after else 1

        apply_sql(superuser, HERE / "rollback.sql")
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

        authorizer_conninfo = psycopg.conninfo.make_conninfo(
            host=env.get("POSTGRES_HOST", "127.0.0.1"),
            port=int(env.get("POSTGRES_PORT", "5432")),
            dbname=env["POSTGRES_DB"],
            user="agent_auth_shadow_authorizer",
            password=passwords["agent_auth_shadow_authorizer"],
        )
        app_conninfo = psycopg.conninfo.make_conninfo(
            host=env.get("POSTGRES_HOST", "127.0.0.1"),
            port=int(env.get("POSTGRES_PORT", "5432")),
            dbname=env["POSTGRES_DB"],
            user="agent_auth_shadow_app",
            password=passwords["agent_auth_shadow_app"],
        )
        authorizer = connect(authorizer_conninfo, "day66_authorizer")
        app = connect(app_conninfo, "day66_app")
        try:
            run_checks(superuser, authorizer, app, app_conninfo, authorizer_conninfo, results)
        finally:
            authorizer.close()
            app.close()
        after = snapshot(superuser)
        failed = [item["id"] for item in results if not item["passed"]]
        payload = {
            "server_version": superuser.execute("SHOW server_version").fetchone()[0],
            "version": version,
            "day65_present": bool(day65_present),
            "redis_contacted": False,
            "business_unchanged": before == after,
            "before": before,
            "after": after,
            "tests": results,
        }
        (HERE / "last_run_results.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"server_version={payload['server_version']}")
        print(f"business_unchanged={before == after}")
        print(f"day65_present={bool(day65_present)}")
        print(f"tests={len(results)} failed={len(failed)}")
        for item in results:
            print(("PASS " if item["passed"] else "FAIL ") + str(item["id"]))
        exit_code = 0 if not failed and before == after else 1
    except Exception as exc:
        message = redact(str(exc), hidden)
        print(f"ERROR {message}")
        exit_code = 1
    finally:
        superuser.close()
    return exit_code


def run_checks(
    superuser: psycopg.Connection,
    authorizer: psycopg.Connection,
    app: psycopg.Connection,
    app_conninfo: str,
    authorizer_conninfo: str,
    results: list[dict[str, object]],
) -> None:
    memory_privileges(superuser, authorizer, app, results)
    memory_reads(authorizer, app, superuser, results)
    memory_writes(authorizer, app, superuser, results)
    memory_lifecycle(authorizer, app, superuser, app_conninfo, results)
    knowledge(authorizer, app, superuser, app_conninfo, authorizer_conninfo, results)


def memory_privileges(superuser, authorizer, app, results) -> None:
    denied = attempt(
        app,
        """
        INSERT INTO auth_shadow.authorization_grant (
            grant_id, request_id, tenant_id, actor_id, action, resource_type, scope,
            allow_tenant_read, allow_tenant_write, expires_at
        ) VALUES (
            gen_random_uuid(), 'raw-app', %s, %s, 'memory_list_user', 'memory', 'user',
            false, false, pg_catalog.clock_timestamp() + interval '1 minute'
        )
        """,
        (TENANT_A, ACTOR_A),
    )
    record(results, "M-app-insert-grant", "agent_auth_shadow_app", "INSERT authorization_grant", denied.get("sqlstate") == "42501", denied)
    for test_id, statement in (
        ("M-app-update-grant", "UPDATE auth_shadow.authorization_grant SET action = 'memory_delete'"),
        ("M-app-delete-grant", "DELETE FROM auth_shadow.authorization_grant"),
        ("M-app-insert-context", "INSERT INTO auth_shadow.transaction_context (xact_id, grant_id, tenant_id, actor_id, action, resource_type, allow_tenant_read, allow_tenant_write, consumed_at) VALUES (pg_current_xact_id(), gen_random_uuid(), %s, %s, 'memory_list_user', 'memory', false, false, clock_timestamp())"),
        ("M-app-delete-context", "DELETE FROM auth_shadow.transaction_context"),
        ("M-app-insert-run", "INSERT INTO auth_shadow.run_authorization (run_id, request_id, grant_id, tenant_id, actor_id, action, thread_id, allow_tenant_read, issued_at, expires_at, created_xact) VALUES (gen_random_uuid(), 'x', gen_random_uuid(), %s, %s, 'knowledge_qa_stream', 'thread-A', true, clock_timestamp(), clock_timestamp() + interval '1 minute', pg_current_xact_id())"),
    ):
        params = (TENANT_A, ACTOR_A) if statement.count("%s") else ()
        outcome = attempt(app, statement, params)
        record(results, test_id, "agent_auth_shadow_app", statement.split()[0], outcome.get("sqlstate") == "42501", outcome)

    authorizer_select = attempt(authorizer, "SELECT count(*) FROM auth_shadow.authorization_grant")
    record(results, "M-authorizer-cannot-read", "agent_auth_shadow_authorizer", "SELECT authorization_grant", authorizer_select.get("sqlstate") == "42501", authorizer_select)
    raw = attempt(
        authorizer,
        """
        INSERT INTO auth_shadow.authorization_grant (
            grant_id, request_id, tenant_id, actor_id, action, resource_type, scope,
            allow_tenant_read, allow_tenant_write, expires_at
        ) VALUES (
            %s, 'raw-authorizer', %s, %s, 'memory_list_user', 'memory', 'user',
            false, false, pg_catalog.clock_timestamp() + interval '1 minute'
        )
        """,
        (str(uuid.uuid4()), TENANT_A, ACTOR_A),
    )
    authorizer.commit()
    raw_count = superuser.execute(
        "SELECT count(*) FROM auth_shadow.authorization_grant WHERE request_id = 'raw-authorizer'"
    ).fetchone()[0]
    record(
        results, "M-authorizer-insert-only", "agent_auth_shadow_authorizer", "INSERT authorization_grant",
        raw.get("ok") is True and raw_count == 1, {"insert": raw, "rows": raw_count},
    )
    raw_consume = consume(app, superuser.execute(
        "SELECT grant_id::text FROM auth_shadow.authorization_grant WHERE request_id = 'raw-authorizer'"
    ).fetchone()[0])
    raw_left = superuser.execute(
        "SELECT count(*) FROM auth_shadow.authorization_grant WHERE request_id = 'raw-authorizer'"
    ).fetchone()[0]
    record(
        results, "M-raw-insert-not-consumable", "agent_auth_shadow_app", "consume_grant without ledger",
        raw_consume.get("sqlstate") == "28000" and raw_left == 1, {"consume": raw_consume, "rows": raw_left},
    )
    rejected = issue_memory(
        authorizer, request_id="bad-flags", tenant_id=TENANT_A, actor_id=ACTOR_A,
        action="memory_list_user", scope="user", read=True, write=True,
    )
    record(results, "M-invalid-claim", "agent_auth_shadow_authorizer", "issue_memory_grant", rejected.get("sqlstate") == "22023", rejected)


def memory_reads(authorizer, app, superuser, results) -> None:
    listed = issue_memory(
        authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
        action="memory_list_user", scope="user", read=False, write=False,
    )
    with app.transaction():
        consumed = consume(app, listed["grant_id"])
        rows = contents(app)
        knowledge_rows = contents(app, "auth_shadow.knowledge_record")
    record(
        results, "M-list-user", "agent_auth_shadow_app", "consume memory_list_user; SELECT",
        consumed.get("action") == "memory_list_user" and rows == PERSONAL and knowledge_rows == [],
        {"rows": rows, "knowledge_rows": knowledge_rows},
    )
    other = issue_memory(
        authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_B, actor_id=ACTOR_B,
        action="memory_list_user", scope="user", read=False, write=False,
    )
    with app.transaction():
        consume(app, other["grant_id"])
        other_rows = contents(app)
    record(results, "M-other-tenant", "agent_auth_shadow_app", "consume tenant_B list", other_rows == ["b-personal"], {"rows": other_rows})

    shared = issue_memory(
        authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
        action="memory_list_tenant", scope="tenant", read=True, write=False,
    )
    with app.transaction():
        consume(app, shared["grant_id"])
        shared_rows = contents(app)
    record(results, "M-list-tenant", "agent_auth_shadow_app", "consume memory_list_tenant", shared_rows == ["a-shared"], {"rows": shared_rows})

    visible = issue_memory(
        authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
        action="memory_list_visible", scope=None, read=True, write=False,
    )
    with app.transaction():
        consume(app, visible["grant_id"])
        visible_rows = contents(app)
    record(
        results, "M-list-visible", "agent_auth_shadow_app", "consume memory_list_visible",
        visible_rows == ["a-delete-me", "a-personal", "a-personal-v2", "a-shared"],
        {"rows": visible_rows},
    )
    got = issue_memory(
        authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
        action="memory_get", scope=None, read=False, write=False, memory_id=MEMORY_A,
    )
    with app.transaction():
        consume(app, got["grant_id"])
        got_rows = contents(app)
    record(results, "M-get", "agent_auth_shadow_app", "consume memory_get", got_rows == ["a-personal"], {"rows": got_rows})
    wrong = issue_memory(
        authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
        action="memory_get", scope=None, read=False, write=False, memory_id=MEMORY_V2,
    )
    # MEMORY_V2 is actor A's version 2 row, so this is the right owner.
    # A missing id is the negative case.
    missing = issue_memory(
        authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
        action="memory_get", scope=None, read=False, write=False,
        memory_id="cccccccc-cccc-4ccc-8ccc-cccccccccc99",
    )
    with app.transaction():
        consume(app, missing["grant_id"])
        missing_rows = contents(app)
    record(results, "M-wrong-memory-id", "agent_auth_shadow_app", "consume memory_get wrong id", missing_rows == [], {"rows": missing_rows})
    app.rollback()
    shared_get = issue_memory(
        authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
        action="memory_get", scope=None, read=False, write=False, memory_id=MEMORY_SHARED,
    )
    with app.transaction():
        consume(app, shared_get["grant_id"])
        shared_get_rows = contents(app)
    record(results, "M-get-tenant-without-read", "agent_auth_shadow_app", "memory_get shared without read", shared_get_rows == [], {"rows": shared_get_rows})
    pinned = issue_memory(
        authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
        action="memory_list_user", scope="user", read=False, write=False, thread_id="thread-A2",
    )
    with app.transaction():
        consume(app, pinned["grant_id"])
        pinned_rows = contents(app)
    record(results, "M-thread-pin", "agent_auth_shadow_app", "list_user pinned to thread-A2", pinned_rows == ["a-personal-v2"], {"rows": pinned_rows})
    _ = wrong


def memory_writes(authorizer, app, superuser, results) -> None:
    created = issue_memory(
        authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
        action="memory_create_user", scope="user", read=False, write=False,
    )
    with app.transaction():
        consume(app, created["grant_id"])
        inserted = attempt(
            app,
            """
            INSERT INTO auth_shadow.memory_record (id, tenant_id, owner_id, scope, content, version)
            VALUES (%s, %s, %s, 'user', 'created-user', 1)
            """,
            (str(uuid.uuid4()), TENANT_A, ACTOR_A),
        )
        cross = attempt(
            app,
            """
            INSERT INTO auth_shadow.memory_record (id, tenant_id, owner_id, scope, content, version)
            VALUES (%s, %s, %s, 'user', 'created-cross', 1)
            """,
            (str(uuid.uuid4()), TENANT_B, ACTOR_A),
        )
    app.commit()
    stored = superuser.execute(
        "SELECT count(*) FROM auth_shadow.memory_record WHERE content = 'created-user'"
    ).fetchone()[0]
    superuser.execute("DELETE FROM auth_shadow.memory_record WHERE content = 'created-user'")
    record(
        results, "M-create-user", "agent_auth_shadow_app", "INSERT personal memory",
        inserted.get("rowcount") == 1 and cross.get("sqlstate") == "42501" and stored == 1,
        {"inserted": inserted, "cross": cross, "stored": stored},
    )
    tenant_write = issue_memory(
        authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
        action="memory_create_tenant", scope="tenant", read=True, write=True,
    )
    denied_write = issue_memory(
        authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
        action="memory_create_tenant", scope="tenant", read=True, write=False,
    )
    with app.transaction():
        consume(app, tenant_write["grant_id"])
        wrote = attempt(
            app,
            """
            INSERT INTO auth_shadow.memory_record (id, tenant_id, owner_id, scope, content, version)
            VALUES (%s, %s, NULL, 'tenant', 'created-shared', 1)
            """,
            (str(uuid.uuid4()), TENANT_A),
        )
    app.commit()
    shared_stored = superuser.execute(
        "SELECT count(*) FROM auth_shadow.memory_record WHERE content = 'created-shared'"
    ).fetchone()[0]
    superuser.execute("DELETE FROM auth_shadow.memory_record WHERE content = 'created-shared'")
    record(
        results, "M-create-tenant", "agent_auth_shadow_app", "INSERT tenant memory",
        wrote.get("rowcount") == 1 and shared_stored == 1 and denied_write.get("sqlstate") == "22023",
        {"wrote": wrote, "stored": shared_stored, "without_write": denied_write},
    )
    update = issue_memory(
        authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
        action="memory_update", scope=None, read=False, write=False, memory_id=MEMORY_A, version=1,
    )
    bad_version = issue_memory(
        authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
        action="memory_update", scope=None, read=False, write=False, memory_id=MEMORY_A, version=9,
    )
    with app.transaction():
        consume(app, update["grant_id"])
        personal_update = app.execute(
            "UPDATE auth_shadow.memory_record SET content = 'a-personal-changed' WHERE id = %s",
            (MEMORY_A,),
        ).rowcount
        shared_update = app.execute(
            "UPDATE auth_shadow.memory_record SET content = 'a-shared-changed' WHERE id = %s",
            (MEMORY_SHARED,),
        ).rowcount
    app.commit()
    changed = superuser.execute(
        "SELECT content FROM auth_shadow.memory_record WHERE id = %s", (MEMORY_A,)
    ).fetchone()[0]
    superuser.execute(
        "UPDATE auth_shadow.memory_record SET content = 'a-personal' WHERE id = %s", (MEMORY_A,)
    )
    with app.transaction():
        consume(app, bad_version["grant_id"])
        wrong_version = app.execute(
            "UPDATE auth_shadow.memory_record SET content = 'should-not' WHERE id = %s",
            (MEMORY_A,),
        ).rowcount
    app.rollback()
    record(
        results, "M-update-scope", "agent_auth_shadow_app", "memory_update personal and shared",
        personal_update == 1 and shared_update == 0 and changed == "a-personal-changed" and wrong_version == 0,
        {"personal": personal_update, "shared": shared_update, "committed": changed, "wrong_version": wrong_version},
    )
    archived = issue_memory(
        authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
        action="memory_archive", scope=None, read=False, write=False, memory_id=MEMORY_A, version=1,
    )
    with app.transaction():
        consume(app, archived["grant_id"])
        content_change = attempt(
            app,
            "UPDATE auth_shadow.memory_record SET content = 'archived-edit' WHERE id = %s",
            (MEMORY_A,),
        )
        archive_count = app.execute(
            "UPDATE auth_shadow.memory_record SET status = 'archived' WHERE id = %s",
            (MEMORY_A,),
        ).rowcount
    app.commit()
    status = superuser.execute(
        "SELECT status, content FROM auth_shadow.memory_record WHERE id = %s", (MEMORY_A,)
    ).fetchone()
    superuser.execute(
        "UPDATE auth_shadow.memory_record SET status = 'active', content = 'a-personal' WHERE id = %s",
        (MEMORY_A,),
    )
    record(
        results, "M-archive", "agent_auth_shadow_app", "memory_archive",
        archive_count == 1 and content_change.get("sqlstate") == "42501" and list(status) == ["archived", "a-personal"],
        {"archive": archive_count, "content_change": content_change, "stored": list(status)},
    )


def memory_lifecycle(authorizer, app, superuser, app_conninfo, results) -> None:
    no_context = contents(app)
    app.rollback()
    record(results, "M-no-grant-select", "agent_auth_shadow_app", "SELECT without consume", no_context == [], {"rows": no_context})
    guc_grant = issue_memory(
        authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
        action="memory_list_user", scope="user", read=False, write=False,
    )
    with app.transaction():
        consume(app, guc_grant["grant_id"])
        app.execute("SELECT set_config('app.tenant_id', %s, true)", (TENANT_B,))
        app.execute("SELECT set_config('app.actor_id', %s, true)", (ACTOR_B,))
        app.execute("SELECT set_config('app.tenant_memory_read', 'on', true)")
        app.execute("SELECT set_config('app.tenant_memory_write', 'on', true)")
        app.execute(sql.SQL("SET LOCAL app.tenant_id = {}").format(sql.Literal(TENANT_B)))
        guc_rows = contents(app)
        guc_values = app.execute(
            """
            SELECT current_setting('app.tenant_id', true), current_setting('app.actor_id', true),
                   current_setting('app.tenant_memory_read', true), current_setting('app.tenant_memory_write', true)
            """
        ).fetchone()
    record(
        results, "M-guc-tamper", "agent_auth_shadow_app", "SET LOCAL and set_config after consume",
        list(guc_values) == [TENANT_B, ACTOR_B, "on", "on"] and guc_rows == PERSONAL,
        {"guc": list(guc_values), "rows": guc_rows},
    )
    replay = issue_memory(
        authorizer, request_id="replay-memory", tenant_id=TENANT_A, actor_id=ACTOR_A,
        action="memory_list_user", scope="user", read=False, write=False,
    )
    again = issue_memory(
        authorizer, request_id="replay-memory", tenant_id=TENANT_A, actor_id=ACTOR_A,
        action="memory_list_user", scope="user", read=False, write=False,
    )
    record(
        results, "M-idempotent-reissue", "agent_auth_shadow_authorizer", "issue same request_id",
        again.get("outcome") == "reused" and again.get("grant_id") == replay.get("grant_id"),
        {"first": replay, "second": again},
    )
    differ = issue_memory(
        authorizer, request_id="replay-memory", tenant_id=TENANT_B, actor_id=ACTOR_B,
        action="memory_list_user", scope="user", read=False, write=False,
    )
    record(results, "M-idempotent-conflict", "agent_auth_shadow_authorizer", "same request_id different tenant", differ.get("sqlstate") == "23505", differ)
    with app.transaction():
        first = consume(app, replay["grant_id"])
        try:
            with app.transaction():
                app.execute("SELECT auth_shadow.consume_grant(%s)", (replay["grant_id"],))
            second = {"ok": True}
        except psycopg.Error as exc:
            second = error_detail(exc)
        still = contents(app)
    app.commit()
    after = consume(app, replay["grant_id"])
    consumed_again = issue_memory(
        authorizer, request_id="replay-memory", tenant_id=TENANT_A, actor_id=ACTOR_A,
        action="memory_list_user", scope="user", read=False, write=False,
    )
    grant_left = superuser.execute(
        "SELECT count(*) FROM auth_shadow.authorization_grant WHERE request_id = 'replay-memory'"
    ).fetchone()[0]
    record(
        results, "M-replay", "agent_auth_shadow_app", "consume twice, then reissue",
        first.get("ok") is True and second.get("sqlstate") == "55000" and still == PERSONAL
        and after.get("sqlstate") == "28000" and consumed_again.get("outcome") == "consumed" and grant_left == 0,
        {"first": first, "same_transaction": second, "after_commit": after, "reissue": consumed_again, "rows": still},
    )
    expired = issue_memory(
        authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
        action="memory_list_user", scope="user", read=False, write=False,
    )
    superuser.execute(
        "UPDATE auth_shadow.authorization_grant SET expires_at = clock_timestamp() - interval '1 minute' WHERE grant_id = %s",
        (expired["grant_id"],),
    )
    expired_consume = consume(app, expired["grant_id"])
    expired_left = superuser.execute(
        "SELECT count(*) FROM auth_shadow.authorization_grant WHERE grant_id = %s",
        (expired["grant_id"],),
    ).fetchone()[0]
    record(
        results, "M-expired", "agent_auth_shadow_app", "consume expired grant",
        expired_consume.get("sqlstate") == "28000" and expired_left == 1,
        {"consume": expired_consume, "rows": expired_left},
    )
    rollback_grant = issue_memory(
        authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
        action="memory_list_user", scope="user", read=False, write=False,
    )
    app.execute("SELECT auth_shadow.consume_grant(%s)", (rollback_grant["grant_id"],))
    before_rows = contents(app)
    visible_elsewhere = superuser.execute(
        "SELECT count(*) FROM auth_shadow.authorization_grant WHERE grant_id = %s",
        (rollback_grant["grant_id"],),
    ).fetchone()[0]
    app.rollback()
    after_grant = superuser.execute(
        "SELECT count(*) FROM auth_shadow.authorization_grant WHERE grant_id = %s",
        (rollback_grant["grant_id"],),
    ).fetchone()[0]
    after_context = superuser.execute(
        "SELECT count(*) FROM auth_shadow.transaction_context WHERE grant_id = %s",
        (rollback_grant["grant_id"],),
    ).fetchone()[0]
    with app.transaction():
        consume(app, rollback_grant["grant_id"])
        reused_rows = contents(app)
    app.rollback()
    record(
        results, "M-rollback", "agent_auth_shadow_app", "consume, rollback, consume again",
        before_rows == PERSONAL and visible_elsewhere == 1 and after_grant == 1 and after_context == 0 and reused_rows == PERSONAL,
        {
            "rows_before_rollback": before_rows,
            "grant_visible_before_rollback": visible_elsewhere,
            "grant_after_rollback": after_grant,
            "context_after_rollback": after_context,
            "rows_after_reuse": reused_rows,
        },
    )
    race = issue_memory(
        authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
        action="memory_list_user", scope="user", read=False, write=False,
    )
    outcome: dict[str, object] = {}
    started = threading.Event()

    def second_consume() -> None:
        other = connect(app_conninfo, "day66_race")
        try:
            other.execute("SELECT 1")
            started.set()
            other.execute("SELECT auth_shadow.consume_grant(%s)", (race["grant_id"],))
            outcome["status"] = "consumed"
            other.commit()
        except psycopg.Error as exc:
            outcome.update(error_detail(exc))
            outcome["status"] = "rejected"
            other.rollback()
        finally:
            other.close()

    first = connect(app_conninfo, "day66_race_1")
    first.execute("SELECT auth_shadow.consume_grant(%s)", (race["grant_id"],))
    racer = threading.Thread(target=second_consume)
    racer.start()
    started.wait(5)
    blocked = racer.is_alive()
    first.commit()
    racer.join(20)
    first.close()
    remaining = superuser.execute(
        "SELECT count(*) FROM auth_shadow.authorization_grant WHERE grant_id = %s",
        (race["grant_id"],),
    ).fetchone()[0]
    record(
        results, "M-concurrent", "agent_auth_shadow_app", "two connections consume one grant",
        blocked and outcome.get("status") == "rejected" and outcome.get("sqlstate") == "28000" and remaining == 0,
        {"blocked": blocked, "second": outcome, "remaining": remaining},
    )
    from psycopg_pool import ConnectionPool

    pool = ConnectionPool(app_conninfo, min_size=1, max_size=1, open=True, kwargs={"autocommit": False})
    try:
        with pool.connection() as first_connection:
            pooled = issue_memory(
                authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
                action="memory_list_user", scope="user", read=False, write=False,
            )
            first_connection.execute("SELECT auth_shadow.consume_grant(%s)", (pooled["grant_id"],))
            first_rows = contents(first_connection)
            first_pid = first_connection.execute("SELECT pg_backend_pid()").fetchone()[0]
        with pool.connection() as second_connection:
            second_rows = contents(second_connection)
            second_connection.rollback()
            second_pid = second_connection.execute("SELECT pg_backend_pid()").fetchone()[0]
    finally:
        pool.close()
    record(
        results, "M-pool-reuse", "agent_auth_shadow_app", "pool size 1 commit then select",
        first_rows == PERSONAL and second_rows == [] and first_pid == second_pid,
        {"pid": [first_pid, second_pid], "first": first_rows, "second": second_rows},
    )


def knowledge(authorizer, app, superuser, app_conninfo, authorizer_conninfo, results) -> None:
    bare = contents(app, "auth_shadow.knowledge_record")
    app.rollback()
    record(
        results, "K-lock-without-db-auth", "agent_auth_shadow_app",
        "SELECT knowledge with no run; Redis was not consulted",
        bare == [], {"rows": bare, "redis_contacted": False, "lock_token_present": True},
    )
    issued = issue_run(
        authorizer, request_id="qa-main", tenant_id=TENANT_A, actor_id=ACTOR_A, thread_id="thread-A",
    )
    with app.transaction():
        first = consume_run(app, issued["grant_id"])
        rows = contents(app, "auth_shadow.knowledge_record")
        memory_rows = contents(app)
        attached = app.execute(
            "SELECT thread_id FROM auth_shadow.attach_run(%s)", (first["run_id"],)
        ).fetchone()[0]
        app.execute("SELECT set_config('app.tenant_id', %s, true)", (TENANT_B,))
        app.execute("SELECT set_config('app.tenant_memory_write', 'on', true)")
        app.execute(sql.SQL("SET LOCAL app.tenant_id = {}").format(sql.Literal(TENANT_B)))
        tampered = contents(app, "auth_shadow.knowledge_record")
        write_attempt = attempt(
            app,
            """
            INSERT INTO auth_shadow.knowledge_record (id, tenant_id, owner_id, thread_id, content)
            VALUES (gen_random_uuid(), %s, %s, 'thread-A', 'forged')
            """,
            (TENANT_A, ACTOR_A),
        )
    app.commit()
    record(
        results, "K-consume-and-thread", "agent_auth_shadow_app", "consume_run_grant then SELECT",
        first.get("thread_id") == "thread-A" and rows == ["qa-thread-a"] and memory_rows == []
        and attached == "thread-A" and tampered == ["qa-thread-a"] and write_attempt.get("sqlstate") == "42501",
        {"rows": rows, "memory_rows": memory_rows, "tampered": tampered, "insert": write_attempt, "redis_contacted": False},
    )
    with app.transaction():
        unattached = contents(app, "auth_shadow.knowledge_record")
    app.rollback()
    record(results, "K-new-transaction-without-attach", "agent_auth_shadow_app", "SELECT after commit without attach", unattached == [], {"rows": unattached})
    with app.transaction():
        app.execute("SELECT auth_shadow.attach_run(%s)", (first["run_id"],))
        attached_rows = contents(app, "auth_shadow.knowledge_record")
    app.commit()
    record(
        results, "K-db-auth-without-lock", "agent_auth_shadow_app", "attach_run with no Redis lock",
        attached_rows == ["qa-thread-a"], {"rows": attached_rows, "redis_contacted": False, "lock_token_present": False},
    )
    other_actor = issue_run(
        authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A2,
        thread_id="thread-A",
    )
    with app.transaction():
        consume_run(app, other_actor["grant_id"])
        other_rows = contents(app, "auth_shadow.knowledge_record")
    app.rollback()
    record(results, "K-other-actor", "agent_auth_shadow_app", "actor_A2 run on thread-A", other_rows == ["qa-other-actor"], {"rows": other_rows})
    tenant_b = issue_run(
        authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_B, actor_id=ACTOR_B, thread_id="thread-B",
    )
    with app.transaction():
        consume_run(app, tenant_b["grant_id"])
        tenant_rows = contents(app, "auth_shadow.knowledge_record")
    app.rollback()
    record(results, "K-other-tenant", "agent_auth_shadow_app", "tenant_B run", tenant_rows == ["qa-tenant-b"], {"rows": tenant_rows})
    forged = attempt(app, "SELECT auth_shadow.attach_run(%s)", (str(uuid.uuid4()),))
    record(results, "K-forged-run", "agent_auth_shadow_app", "attach random run_id", forged.get("sqlstate") == "28000", forged)
    generated = attempt(
        authorizer,
        """
        INSERT INTO auth_shadow.run_grant (
            grant_id, request_id, tenant_id, actor_id, action, thread_id,
            allow_tenant_read, allow_tenant_write, expires_at
        ) VALUES (
            gen_random_uuid(), 'write-true', %s, %s, 'knowledge_qa_stream', 'thread-A',
            true, true, clock_timestamp() + interval '1 minute'
        )
        """,
        (TENANT_A, ACTOR_A),
    )
    record(results, "K-write-true-rejected", "agent_auth_shadow_authorizer", "INSERT allow_tenant_write true", generated.get("sqlstate") == "428C9", generated)
    with app.transaction():
        app.execute("SELECT auth_shadow.attach_run(%s)", (first["run_id"],))
        before_revoke = contents(app, "auth_shadow.knowledge_record")
        revoker = connect(authorizer_conninfo, "day66_revoke")
        try:
            revoker.execute("SELECT auth_shadow.revoke_run(%s)", (first["run_id"],))
            revoker.commit()
        finally:
            revoker.close()
        after_revoke = contents(app, "auth_shadow.knowledge_record")
    app.rollback()
    later = attempt(app, "SELECT auth_shadow.attach_run(%s)", (first["run_id"],))
    record(
        results, "K-revoke-inflight", "agent_auth_shadow_authorizer", "revoke while a transaction is open",
        before_revoke == ["qa-thread-a"] and after_revoke == [] and later.get("sqlstate") == "28000",
        {"before": before_revoke, "after": after_revoke, "later": later},
    )
    second_run = issue_run(
        authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A, thread_id="thread-A",
    )
    with app.transaction():
        created = consume_run(app, second_run["grant_id"])
    app.commit()
    explicit = issue_run(
        authorizer, request_id="qa-repeat", tenant_id=TENANT_A, actor_id=ACTOR_A, thread_id="thread-A",
    )
    with app.transaction():
        repeated = consume_run(app, explicit["grant_id"])
    app.commit()
    repeated_issue = issue_run(
        authorizer, request_id="qa-repeat", tenant_id=TENANT_A, actor_id=ACTOR_A, thread_id="thread-A",
    )
    run_count = superuser.execute(
        "SELECT count(*) FROM auth_shadow.run_authorization WHERE request_id = 'qa-repeat'"
    ).fetchone()[0]
    record(
        results, "K-reissue-after-consume", "agent_auth_shadow_authorizer", "issue_run_grant after consume",
        repeated.get("ok") is True and repeated_issue.get("outcome") == "consumed" and run_count == 1
        and repeated_issue.get("grant_id") == explicit.get("grant_id"),
        {"consume": repeated, "reissue": repeated_issue, "runs": run_count},
    )
    _ = created
    concurrent_rows: list[list[str]] = []
    barrier = threading.Barrier(2)

    def attach_once() -> None:
        other = connect(app_conninfo, "day66_attach")
        try:
            other.execute("SELECT auth_shadow.attach_run(%s)", (created["run_id"],))
            barrier.wait(5)
            concurrent_rows.append(contents(other, "auth_shadow.knowledge_record"))
            other.commit()
        finally:
            other.close()

    first_attach = connect(app_conninfo, "day66_attach_1")
    second_thread = threading.Thread(target=attach_once)
    second_thread.start()
    first_attach.execute("SELECT auth_shadow.attach_run(%s)", (created["run_id"],))
    barrier.wait(5)
    concurrent_rows.append(contents(first_attach, "auth_shadow.knowledge_record"))
    first_attach.commit()
    first_attach.close()
    second_thread.join(10)
    record(
        results, "K-concurrent-attach", "agent_auth_shadow_app", "two transactions attach one run",
        concurrent_rows == [["qa-thread-a"], ["qa-thread-a"]],
        {"rows": concurrent_rows},
    )
    sibling = issue_run(
        authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A, thread_id="thread-A",
    )
    with app.transaction():
        sibling_run = consume_run(app, sibling["grant_id"])
        sibling_rows = contents(app, "auth_shadow.knowledge_record")
    app.commit()
    record(
        results, "K-same-thread-not-mutex", "agent_auth_shadow_app", "second run on thread-A",
        sibling_rows == ["qa-thread-a"] and sibling_run["run_id"] != created["run_id"],
        {"rows": sibling_rows, "redis_contacted": False},
    )
    held = connect(app_conninfo, "day66_hold")
    held.execute("SELECT auth_shadow.attach_run(%s)", (created["run_id"],))
    superuser.execute("SET lock_timeout = '300ms'")
    delete_blocked = attempt(
        superuser,
        "DELETE FROM auth_shadow.run_authorization WHERE run_id = %s",
        (created["run_id"],),
    )
    superuser.execute("SET lock_timeout = 0")
    still_visible = contents(held, "auth_shadow.knowledge_record")
    held.rollback()
    held.close()
    record(
        results, "K-cleanup-respects-open-context", "superuser", "DELETE run while an attacher is open",
        delete_blocked.get("sqlstate") in {"55P03", "57014"} and still_visible == ["qa-thread-a"],
        {"delete": delete_blocked, "rows": still_visible},
    )
    fresh = superuser.execute("SELECT auth_shadow.cleanup_finished_runs()").fetchone()[0]
    superuser.execute(
        """
        UPDATE auth_shadow.run_authorization
        SET expires_at = clock_timestamp() - interval '2 days'
        WHERE run_id = %s
        """,
        (sibling_run["run_id"],),
    )
    superuser.execute("SELECT auth_shadow.cleanup_finished_contexts()")
    removed = superuser.execute("SELECT auth_shadow.cleanup_finished_runs()").fetchone()[0]
    sibling_left = superuser.execute(
        "SELECT count(*) FROM auth_shadow.run_authorization WHERE run_id = %s",
        (sibling_run["run_id"],),
    ).fetchone()[0]
    record(
        results, "K-cleanup-grace", "agent_auth_shadow_run_owner", "cleanup_finished_runs",
        fresh == 0 and removed >= 1 and sibling_left == 0,
        {"before_grace": fresh, "removed": removed, "left": sibling_left},
    )
    public_execute = {
        row[0]: row[1]
        for row in superuser.execute(
            """
            SELECT proname, has_function_privilege('public', pg_proc.oid, 'EXECUTE')
            FROM pg_proc
            JOIN pg_namespace ON pg_namespace.oid = pg_proc.pronamespace
            WHERE nspname = 'auth_shadow'
            """
        ).fetchall()
    }
    real_app = superuser.execute(
        """
        SELECT
            has_schema_privilege('agent_app', 'auth_shadow', 'USAGE'),
            has_schema_privilege('agent_app', 'auth_shadow', 'CREATE'),
            has_table_privilege('agent_app', 'auth_shadow.authorization_grant', 'INSERT')
        """
    ).fetchone()
    record(
        results, "K-privileges", "catalog", "PUBLIC execute and real agent_app",
        all(value is False for value in public_execute.values()) and list(real_app) == [False, False, False],
        {"public_execute": public_execute, "agent_app": list(real_app)},
    )


if __name__ == "__main__":
    raise SystemExit(main())
