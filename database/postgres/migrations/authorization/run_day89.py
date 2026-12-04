"""Day89: apply and verify authorization 006 on the day83 shadow only.

Refuses port 5432 and database enterprise. Does not run 007 or 009.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import subprocess
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import tuple_row

from app.persistence.authorization_transaction import (
    AuthorizationTransactionFailed,
    FailClosedConnection,
    release_authorization_failure,
)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
CONTAINER = "enterprise-agent-day83-auth-shadow"
DB = "day83_auth_shadow"
PORT = 55540
EXPECTED_SYSTEM = "7713836660027031590"
SQL_FILE = HERE / "006_add_memory_context_policies.sql"
TENANT_A = UUID("00000000-0000-4000-8000-00000000d89a")
TENANT_B = UUID("00000000-0000-4000-8000-00000000d89b")
ACTOR_A = UUID("00000000-0000-4000-8000-00000000a89a")
ACTOR_B = UUID("00000000-0000-4000-8000-00000000a89b")
PROOF = "d" * 43
CONTEXT_POLICIES = {
    ("memory_item", "memory_item_context_select"),
    ("memory_item", "memory_item_context_insert"),
    ("memory_item", "memory_item_context_select_update"),
    ("memory_item", "memory_item_context_select_archive"),
    ("memory_item", "memory_item_context_select_delete"),
    ("memory_item", "memory_item_context_select_expire"),
    ("memory_item", "memory_item_context_update"),
    ("memory_audit", "memory_audit_context"),
}
GUC_POLICIES = {
    ("memory_item", "memory_item_user"),
    ("memory_item", "memory_item_tenant_read"),
    ("memory_item", "memory_item_tenant_insert"),
    ("memory_item", "memory_item_tenant_update"),
    ("memory_audit", "memory_audit_tenant"),
}


def psql(sql: str) -> str:
    completed = subprocess.run(
        ["docker", "exec", "-i", CONTAINER, "psql", "-U", "day83_admin", "-d", DB, "-v", "ON_ERROR_STOP=1", "-tA"],
        input=sql, capture_output=True, text=True,
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip().splitlines()[-1:] or ["shadow admin query failed"]
        raise RuntimeError(detail[0][:240])
    return completed.stdout.strip()


def assert_shadow_target() -> dict[str, object]:
    inspected = json.loads(subprocess.check_output(["docker", "inspect", CONTAINER], text=True))
    bindings = inspected[0]["NetworkSettings"]["Ports"].get("5432/tcp") or []
    host_ports = [item.get("HostPort") for item in bindings]
    if host_ports != ["55540"]:
        raise RuntimeError("shadow port binding is not 127.0.0.1:55540")
    identity = psql(
        "select current_database(), current_user, "
        "(select system_identifier::text from pg_control_system()), "
        "inet_server_addr()::text"
    ).split("|")
    if identity[0] != DB or identity[2] != EXPECTED_SYSTEM:
        raise RuntimeError("shadow identity does not match the day83 database")
    return {"database": identity[0], "user": identity[1], "system_identifier": identity[2], "host_ports": host_ports}


def counts() -> dict[str, int]:
    text = psql("select (select count(*) from agent.memory_item), (select count(*) from agent.memory_audit)")
    memory, audit = text.split("|")
    return {"memory_item": int(memory), "memory_audit": int(audit)}


def policies() -> list[dict[str, object]]:
    text = psql(
        """
        select n.nspname || ' ~~ ' || c.relname || ' ~~ ' || p.polname || ' ~~ ' || p.polcmd::text || ' ~~ ' ||
               p.polpermissive::text || ' ~~ ' ||
               regexp_replace(coalesce(pg_get_expr(p.polqual, p.polrelid), ''), E'\\\\s+', ' ', 'g') || ' ~~ ' ||
               regexp_replace(coalesce(pg_get_expr(p.polwithcheck, p.polrelid), ''), E'\\\\s+', ' ', 'g')
        from pg_policy p
        join pg_class c on c.oid = p.polrelid
        join pg_namespace n on n.oid = c.relnamespace
        where n.nspname = 'agent'
          and c.relname in ('memory_item', 'memory_audit', 'checkpoints', 'checkpoint_blobs', 'checkpoint_writes', 'thread_run')
        order by 1
        """
    )
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        schema, table, name, command, permissive, using_expr, check_expr = line.split(" ~~ ", 6)
        compact_using = "".join(using_expr.split()).upper()
        compact_check = "".join(check_expr.split()).upper()
        rows.append({
            "schema": schema, "table": table, "name": name, "command": command,
            "permissive": permissive == "true",
            "using_has_context_guard": "NOT(EXISTS(" in compact_using and "AUTH.CURRENT_CONTEXT(" in compact_using,
            "check_has_context_guard": "NOT(EXISTS(" in compact_check and "AUTH.CURRENT_CONTEXT(" in compact_check,
        })
    return rows


def production_snapshot() -> dict[str, object]:
    env: dict[str, str] = {}
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.strip().startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        env[key.strip()] = value.strip().strip('"').strip("'")
    connection = psycopg.connect(
        host=env.get("POSTGRES_HOST", "127.0.0.1"), port=int(env.get("POSTGRES_PORT", "5432")),
        dbname=env["POSTGRES_DB"], user=env["POSTGRES_USER"], password=env["POSTGRES_PASSWORD"],
        autocommit=True, connect_timeout=5,
    )
    try:
        if int(connection.info.port) != 5432 or connection.info.dbname != "enterprise":
            raise RuntimeError("production snapshot is not the enterprise database")
        connection.execute("set default_transaction_read_only = on")
        tables = (
            "agent.memory_item", "agent.memory_audit", "agent.checkpoints", "agent.checkpoint_blobs",
            "agent.checkpoint_writes", "agent.thread_run", "agent.schema_migrations",
        )
        counted = {table: connection.execute("select count(*) from " + table).fetchone()[0] for table in tables}
        identity = connection.execute("select system_identifier::text from pg_control_system()").fetchone()[0]
        auth = connection.execute("select to_regnamespace('auth')").fetchone()[0]
        return {"system_identifier": identity, "auth": None if auth is None else str(auth), "counts": counted}
    finally:
        connection.close()


def apply_006() -> None:
    prefix = """
DO $day89_guard$
BEGIN
    IF current_database() IS DISTINCT FROM 'day83_auth_shadow' THEN
        RAISE EXCEPTION 'refusing database %', current_database();
    END IF;
    IF (SELECT system_identifier::text FROM pg_control_system()) IS DISTINCT FROM '7713836660027031590' THEN
        RAISE EXCEPTION 'refusing system identifier';
    END IF;
END
$day89_guard$;
SELECT set_config('auth.migration_confirm', 'formal-authorization-draft', false);
SELECT set_config('auth.memory_policy_basis', 'plan-2.3-dispatch', false);
"""
    sql = prefix + "\n" + SQL_FILE.read_text(encoding="utf-8")
    completed = subprocess.run(
        ["docker", "exec", "-i", CONTAINER, "psql", "-U", "day83_admin", "-d", DB, "-v", "ON_ERROR_STOP=1", "-1"],
        input=sql, capture_output=True, text=True,
    )
    if completed.returncode != 0:
        raise RuntimeError("006 failed on the shadow database")


def rotate_passwords() -> dict[str, str]:
    passwords = {
        "agent_app": secrets.token_urlsafe(18),
        "agent_authorizer": secrets.token_urlsafe(18),
    }
    statements = " ".join(
        f"ALTER ROLE {role} PASSWORD '{password}';" for role, password in passwords.items()
    )
    psql(statements)
    return passwords


def connect(user: str, password: str, *, fail_closed: bool = False) -> psycopg.Connection:
    if PORT == 5432:
        raise RuntimeError("refusing production postgres")
    kwargs = {"row_factory": tuple_row}
    if fail_closed:
        kwargs["connection_class"] = FailClosedConnection
    connection = psycopg.connect(
        host="127.0.0.1", port=PORT, dbname=DB, user=user, password=password,
        autocommit=False, connect_timeout=5, **kwargs,
    )
    if int(connection.info.port) != PORT or connection.info.dbname != DB:
        connection.close()
        raise RuntimeError("connected to an unexpected database")
    return connection


def guc(connection: psycopg.Connection, tenant: UUID, actor: UUID, *, read: str = "off", write: str = "off") -> None:
    connection.execute(
        """
        select set_config('app.tenant_id', %s, true),
               set_config('app.actor_id', %s, true),
               set_config('app.tenant_memory_read', %s, true),
               set_config('app.tenant_memory_write', %s, true)
        """,
        (str(tenant), str(actor), read, write),
    )


def seed() -> dict[str, str]:
    def digest(text: str) -> str:
        return hashlib.sha256(text.encode()).hexdigest()

    statements = []
    ids = {}
    for key, tenant, actor, content in (
        ("a_user", TENANT_A, ACTOR_A, "day89-a-user"),
        ("b_user", TENANT_B, ACTOR_B, "day89-b-user"),
    ):
        memory_id = uuid4()
        ids[key] = str(memory_id)
        statements.append(
            "insert into agent.memory_item (id, tenant_id, user_id, scope, memory_type, content, source, "
            "confidence, status, created_by, content_sha256) values "
            f"('{memory_id}', '{tenant}', '{actor}', 'user', 'preference', '{content}', 'user_explicit', "
            f"1.00, 'active', '{actor}', '{digest(content)}');"
        )
    psql(" ".join(statements))
    return ids


def cleanup() -> None:
    psql(
        "set role agent_migrator; "
        "delete from agent.memory_audit where memory_id in "
        "(select id from agent.memory_item where content like 'day89-%') "
        "or request_id like 'day89-%'; "
        "delete from agent.memory_item where content like 'day89-%'; "
        "reset role; "
        "delete from auth.transaction_context where grant_id in "
        "(select grant_id from auth.authorization_request where request_id like 'day89-%'); "
        "delete from auth.authorization_grant where request_id like 'day89-%'; "
        "delete from auth.authorization_request where request_id like 'day89-%';"
    )


def issue(authorizer: psycopg.Connection, request_id: str, tenant: UUID, actor: UUID, action: str, **extra) -> str:
    grant_id = uuid4()
    authorizer.execute(
        """
        select outcome from auth.issue_memory_grant(
            %s, %s, %s, %s, %s, 'memory', null, %s, %s, %s, null, %s, %s,
            clock_timestamp() + interval '2 minutes', %s
        )
        """,
        (
            grant_id, request_id, tenant, actor, action, extra.get("scope"),
            extra.get("read", False), extra.get("write", False), extra.get("memory_id"),
            extra.get("version"), PROOF,
        ),
    )
    authorizer.commit()
    return str(grant_id)


def legacy(app: psycopg.Connection, seeded: dict[str, str]) -> dict[str, object]:
    guc(app, TENANT_A, ACTOR_A)
    visible = app.execute("select count(*) from agent.memory_item").fetchone()[0]
    other = app.execute(
        "select count(*) from agent.memory_item where tenant_id = %s", (TENANT_B,)
    ).fetchone()[0]
    content = "day89-a-created"
    digest = hashlib.sha256(content.encode()).hexdigest()
    app.execute(
        """
        insert into agent.memory_item (
            tenant_id, user_id, scope, memory_type, content, source, confidence, status, created_by, content_sha256
        ) values (%s, %s, 'user', 'preference', %s, 'user_explicit', 1.00, 'active', %s, %s)
        """,
        (TENANT_A, ACTOR_A, content, ACTOR_A, digest),
    )
    memory_id = app.execute(
        "select id from agent.memory_item where content = %s", (content,)
    ).fetchone()[0]
    app.execute(
        """
        insert into agent.memory_audit (memory_id, tenant_id, actor_id, action, request_id, content_sha256)
        values (%s, %s, %s, 'create', 'day89-legacy', %s)
        """,
        (memory_id, TENANT_A, ACTOR_A, digest),
    )
    app.commit()
    return {"visible_under_a": visible, "visible_b": other, "inserted": str(memory_id), "seed_b": seeded["b_user"]}


def context_blocks_forged_guc(app: psycopg.Connection, authorizer: psycopg.Connection, seeded: dict[str, str]) -> dict[str, object]:
    grant_id = issue(
        authorizer, "day89-list-a", TENANT_A, ACTOR_A, "memory_list_user", scope="user", read=False, write=False,
    )
    guc(app, TENANT_B, ACTOR_B, read="on", write="on")
    app.execute("select auth.consume_grant(%s, %s)", (grant_id, PROOF))
    context = app.execute(
        "select tenant_id::text, action from auth.current_context()"
    ).fetchone()
    seen_a = app.execute(
        "select count(*) from agent.memory_item where tenant_id = %s", (TENANT_A,)
    ).fetchone()[0]
    seen_b = app.execute(
        "select count(*) from agent.memory_item where tenant_id = %s", (TENANT_B,)
    ).fetchone()[0]
    updated = app.execute(
        "update agent.memory_item set content = 'day89-forged' where id = %s", (seeded["b_user"],)
    ).rowcount
    app.rollback()
    b_content = psql(f"select content from agent.memory_item where id = '{seeded['b_user']}'")
    return {
        "context_tenant": context[0], "context_action": context[1],
        "seen_a": seen_a, "seen_b": seen_b, "updated_b": updated, "b_content": b_content,
    }


def cross_writes(app: psycopg.Connection, authorizer: psycopg.Connection, seeded: dict[str, str]) -> dict[str, object]:
    update_grant = issue(
        authorizer, "day89-update-a", TENANT_A, ACTOR_A, "memory_update",
        memory_id=seeded["a_user"], version=1,
    )
    delete_grant = issue(
        authorizer, "day89-delete-a", TENANT_A, ACTOR_A, "memory_delete",
        memory_id=seeded["a_user"], version=1,
    )
    insert_grant = issue(
        authorizer, "day89-insert-a", TENANT_A, ACTOR_A, "memory_create_user",
        scope="user", read=False, write=False,
    )
    results: dict[str, object] = {}
    guc(app, TENANT_B, ACTOR_B, read="on", write="on")
    app.execute("select auth.consume_grant(%s, %s)", (insert_grant, PROOF))
    own = "day89-a-own"
    own_digest = hashlib.sha256(own.encode()).hexdigest()
    results["insert_a"] = app.execute(
        """
        insert into agent.memory_item (
            tenant_id, user_id, scope, memory_type, content, source, confidence, status, created_by, content_sha256
        ) values (%s, %s, 'user', 'preference', %s, 'user_explicit', 1.00, 'active', %s, %s)
        """,
        (TENANT_A, ACTOR_A, own, ACTOR_A, own_digest),
    ).rowcount
    results["insert_a_visible"] = app.execute(
        "select count(*) from agent.memory_item where content = %s", (own,)
    ).fetchone()[0]
    app.execute("savepoint cross_insert_b")
    try:
        app.execute(
            """
            insert into agent.memory_item (
                tenant_id, user_id, scope, memory_type, content, source, confidence, status, created_by, content_sha256
            ) values (%s, %s, 'user', 'preference', 'day89-b-forged', 'user_explicit', 1.00, 'active', %s, %s)
            """,
            (TENANT_B, ACTOR_B, ACTOR_B, hashlib.sha256(b"day89-b-forged").hexdigest()),
        )
        results["insert_b"] = "committed-row"
    except psycopg.Error as exc:
        results["insert_b"] = exc.sqlstate
    app.execute("rollback to savepoint cross_insert_b")
    app.rollback()

    guc(app, TENANT_B, ACTOR_B, write="on")
    app.execute("select auth.consume_grant(%s, %s)", (update_grant, PROOF))
    results["update_b"] = app.execute(
        "update agent.memory_item set content = 'day89-changed', content_sha256 = %s, version = version + 1, updated_by = %s where id = %s",
        (hashlib.sha256(b"day89-changed").hexdigest(), ACTOR_B, seeded["b_user"]),
    ).rowcount
    changed = "day89-a-updated"
    try:
        results["update_a"] = app.execute(
            "update agent.memory_item set content = %s, content_sha256 = %s, version = version + 1, updated_by = %s where id = %s and version = 1",
            (changed, hashlib.sha256(changed.encode()).hexdigest(), ACTOR_A, seeded["a_user"]),
        ).rowcount
    except psycopg.Error as exc:
        results["update_a"] = exc.sqlstate
    app.rollback()

    guc(app, TENANT_B, ACTOR_B, write="on")
    app.execute("select auth.consume_grant(%s, %s)", (delete_grant, PROOF))
    try:
        results["delete_b"] = app.execute(
            "delete from agent.memory_item where id = %s", (seeded["b_user"],)
        ).rowcount
    except psycopg.Error as exc:
        results["delete_b"] = exc.sqlstate
    app.rollback()
    results["b_content"] = psql(f"select content from agent.memory_item where id = '{seeded['b_user']}'")
    return results


def reuse(app: psycopg.Connection, authorizer: psycopg.Connection) -> dict[str, object]:
    grant_id = issue(
        authorizer, "day89-reuse-a", TENANT_A, ACTOR_A, "memory_list_user", scope="user", read=False, write=False,
    )
    guc(app, TENANT_A, ACTOR_A)
    app.execute("select auth.consume_grant(%s, %s)", (grant_id, PROOF))
    during = app.execute("select count(*) from agent.memory_item").fetchone()[0]
    app.rollback()
    leaked_setting = app.execute("select current_setting('app.tenant_id', true)").fetchone()[0]
    leaked_context = app.execute("select count(*) from auth.current_context()").fetchone()[0]
    leaked_rows = app.execute("select count(*) from agent.memory_item").fetchone()[0]
    app.rollback()
    guc(app, TENANT_A, ACTOR_A)
    restored = app.execute("select count(*) from agent.memory_item").fetchone()[0]
    app.rollback()
    return {
        "during": during, "setting_after_rollback": leaked_setting, "context_after_rollback": leaked_context,
        "rows_without_guc": leaked_rows, "legacy_after_reuse": restored,
    }


def sql_savepoint(app: psycopg.Connection) -> dict[str, object]:
    guc(app, TENANT_B, ACTOR_B, read="on", write="on")
    app.execute("savepoint consume_failed")
    state = None
    try:
        app.execute("select auth.consume_grant(%s, %s)", (str(uuid4()), PROOF))
    except psycopg.Error as exc:
        state = exc.sqlstate
    app.execute("rollback to savepoint consume_failed")
    visible_b = app.execute(
        "select count(*) from agent.memory_item where tenant_id = %s", (TENANT_B,)
    ).fetchone()[0]
    app.rollback()
    return {"consume_sqlstate": state, "rows_visible_by_guc_after_savepoint": visible_b}


def fail_closed(password: str) -> dict[str, object]:
    connection = FailClosedConnection.connect(
        host="127.0.0.1", port=PORT, dbname=DB, user="agent_app", password=password,
        autocommit=False, connect_timeout=5, row_factory=tuple_row,
    )
    if int(connection.info.port) != PORT or connection.info.dbname != DB:
        connection.close()
        raise RuntimeError("connected to an unexpected database")
    try:
        guc(connection, TENANT_B, ACTOR_B, read="on", write="on")
        connection.execute("savepoint consume_failed")
        state = None
        try:
            connection.execute("select auth.consume_grant(%s, %s)", (str(uuid4()), PROOF))
        except psycopg.Error as exc:
            state = exc.sqlstate
        savepoint_blocked = False
        try:
            connection.execute("rollback to savepoint consume_failed")
        except AuthorizationTransactionFailed as exc:
            savepoint_blocked = exc.sqlstate == "28000"
        blocked_sql = False
        try:
            connection.execute("select count(*) from agent.memory_item")
        except AuthorizationTransactionFailed as exc:
            blocked_sql = exc.sqlstate == "28000"
        blocked_commit = False
        try:
            connection.commit()
        except AuthorizationTransactionFailed:
            blocked_commit = True
        connection.rollback()
        still_blocked = False
        try:
            connection.execute("select 1")
        except AuthorizationTransactionFailed:
            still_blocked = True
        release_authorization_failure(connection)
        guc(connection, TENANT_A, ACTOR_A)
        restored = connection.execute("select count(*) from agent.memory_item").fetchone()[0]
        connection.rollback()
        return {
            "consume_sqlstate": state, "savepoint_rollback_blocked": savepoint_blocked,
            "blocked_sql": blocked_sql, "blocked_commit": blocked_commit,
            "blocked_after_full_rollback": still_blocked, "legacy_after_release": restored,
        }
    finally:
        connection.close()


def main() -> int:
    report: dict[str, object] = {}
    try:
        report["shadow"] = assert_shadow_target()
        report["production_before"] = production_snapshot()
        cleanup()
        report["counts_before"] = counts()
        report["guard_before"] = psql("select to_regprocedure('agent.memory_context_write_guard()') is not null")
        if report["guard_before"] != "t":
            report["policies_before"] = policies()
            apply_006()
        else:
            report["policies_before"] = "already-applied-in-this-session"
        report["counts_after_006"] = counts()
        report["policies_after"] = policies()
        report["guard_after"] = psql("select to_regprocedure('agent.memory_context_write_guard()') is not null")
        report["restrictive_present"] = psql(
            "select count(*) from pg_policy p join pg_class c on c.oid=p.polrelid "
            "join pg_namespace n on n.oid=c.relnamespace "
            "where n.nspname='agent' and p.polname like '%restrictive%'"
        )
        report["rls_forced"] = psql(
            "select c.relname || '=' || c.relrowsecurity::text || '/' || c.relforcerowsecurity::text "
            "from pg_class c join pg_namespace n on n.oid=c.relnamespace "
            "where n.nspname='agent' and c.relname in ('memory_item', 'memory_audit') order by 1"
        )
        passwords = rotate_passwords()
        seeded = seed()
        app = connect("agent_app", passwords["agent_app"])
        authorizer = connect("agent_authorizer", passwords["agent_authorizer"])
        try:
            report["role"] = app.execute(
                "select current_user, rolsuper, rolbypassrls from pg_roles where rolname = current_user"
            ).fetchone()
            app.rollback()
            report["legacy"] = legacy(app, seeded)
            report["forged"] = context_blocks_forged_guc(app, authorizer, seeded)
            report["cross"] = cross_writes(app, authorizer, seeded)
            report["reuse"] = reuse(app, authorizer)
            report["sql_savepoint"] = sql_savepoint(app)
        finally:
            app.close()
            authorizer.close()
        report["fail_closed"] = fail_closed(passwords["agent_app"])
        report["counts_before_cleanup"] = counts()
        report["context_rows"] = psql(
            "select count(*) from auth.transaction_context where grant_id in "
            "(select grant_id from auth.authorization_request where request_id like 'day89-%')"
        )
    except Exception as exc:
        report["error"] = type(exc).__name__ + ": " + str(exc)[:240]
    finally:
        try:
            cleanup()
        except Exception as exc:
            report["cleanup_error"] = type(exc).__name__
        try:
            report["counts_after_cleanup"] = counts()
        except Exception:
            pass
        try:
            report["production_after"] = production_snapshot()
        except Exception as exc:
            report["production_after_error"] = type(exc).__name__
    report["production_unchanged"] = report.get("production_before") == report.get("production_after")
    checks = evaluate(report)
    report["checks"] = checks
    report["passed"] = all(checks.values()) and "error" not in report
    (HERE / "day89_results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps({"passed": report["passed"], "error": report.get("error"), "checks": checks, "counts_before": report.get("counts_before"), "counts_after_006": report.get("counts_after_006"), "counts_after_cleanup": report.get("counts_after_cleanup"), "forged": report.get("forged"), "cross": report.get("cross"), "reuse": report.get("reuse"), "sql_savepoint": report.get("sql_savepoint"), "fail_closed": report.get("fail_closed"), "legacy": report.get("legacy"), "production_unchanged": report.get("production_unchanged")}, ensure_ascii=False))
    return 0 if report["passed"] else 1


def evaluate(report: dict[str, object]) -> dict[str, bool]:
    after = report.get("policies_after") or []
    guc = [row for row in after if (row["table"], row["name"]) in GUC_POLICIES]
    context = [row for row in after if (row["table"], row["name"]) in CONTEXT_POLICIES]
    after_names = {(row["table"], row["name"]) for row in after if row["table"] in {"memory_item", "memory_audit"}}
    legacy = report.get("legacy") or {}
    forged = report.get("forged") or {}
    cross = report.get("cross") or {}
    reuse = report.get("reuse") or {}
    closed = report.get("fail_closed") or {}
    return {
        "guc_guards": len(guc) == 5 and all(
            (row["using_has_context_guard"] or row["name"] == "memory_item_tenant_insert")
            and (row["check_has_context_guard"] or row["name"] == "memory_item_tenant_read")
            for row in guc
        ),
        "context_policies": len(context) == 8 and all(
            not row["using_has_context_guard"] and not row["check_has_context_guard"] for row in context
        ),
        "no_restrictive": report.get("restrictive_present") == "0",
        "checkpoint_policies_have_no_context_guard": all(
            not row["using_has_context_guard"] and not row["check_has_context_guard"]
            for row in after if row["table"] not in {"memory_item", "memory_audit"}
        ),
        "memory_policy_set": after_names == {
            ("memory_item", "memory_item_user"),
            ("memory_item", "memory_item_tenant_read"),
            ("memory_item", "memory_item_tenant_insert"),
            ("memory_item", "memory_item_tenant_update"),
            ("memory_item", "memory_item_maintainer"),
            ("memory_audit", "memory_audit_tenant"),
            ("memory_audit", "memory_audit_maintainer"),
        } | CONTEXT_POLICIES,
        "counts_stable_across_006": report.get("counts_before") == report.get("counts_after_006"),
        "legacy_reads_and_writes": legacy.get("visible_under_a") == 1 and legacy.get("visible_b") == 0 and bool(legacy.get("inserted")),
        "forged_guc_cannot_widen": forged.get("context_tenant") == str(TENANT_A) and forged.get("seen_a", 0) >= 1 and forged.get("seen_b") == 0 and forged.get("updated_b") == 0 and forged.get("b_content") == "day89-b-user",
        "cross_writes_rejected": cross.get("insert_a") == 1 and cross.get("insert_b") == "42501" and cross.get("update_b") == 0 and cross.get("update_a") == 1 and cross.get("delete_b") in (0, "42501") and cross.get("b_content") == "day89-b-user",
        "reuse_has_no_leak": reuse.get("setting_after_rollback") in (None, "") and reuse.get("context_after_rollback") == 0 and reuse.get("rows_without_guc") == 0 and reuse.get("legacy_after_reuse", 0) >= 1,
        "fail_closed": closed.get("consume_sqlstate") == "28000" and closed.get("savepoint_rollback_blocked") is True and closed.get("blocked_sql") is True and closed.get("blocked_commit") is True and closed.get("blocked_after_full_rollback") is True and closed.get("legacy_after_release", 0) >= 1,
        "cleanup_restored_counts": report.get("counts_after_cleanup") == report.get("counts_before"),
        "production_unchanged": report.get("production_unchanged") is True,
    }


if __name__ == "__main__":
    raise SystemExit(main())
