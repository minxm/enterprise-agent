"""Day90: roll back authorization 006 on the day83 shadow only.

The rollback file has no BEGIN/COMMIT. This runner refuses every other target
and executes that file inside one psql transaction. It does not run 007 or 009.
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

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
CONTAINER = "enterprise-agent-day83-auth-shadow"
DB = "day83_auth_shadow"
PORT = 55540
EXPECTED_SYSTEM = "7713836660027031590"
PRODUCTION_SYSTEM = "7706444388902686758"
ROLLBACK_FILE = HERE / "rollback_memory_policies.sql"
SOURCE_FILE = ROOT / "agent-python" / "migrations" / "005_memory.sql"
TENANT_A = UUID("00000000-0000-4000-8000-00000000d90a")
TENANT_B = UUID("00000000-0000-4000-8000-00000000d90b")
ACTOR_A = UUID("00000000-0000-4000-8000-00000000a90a")
ACTOR_B = UUID("00000000-0000-4000-8000-00000000a90b")
PROOF = "e" * 43
CONTEXT_POLICIES = (
    "memory_item_context_select",
    "memory_item_context_insert",
    "memory_item_context_select_update",
    "memory_item_context_select_archive",
    "memory_item_context_select_delete",
    "memory_item_context_select_expire",
    "memory_item_context_update",
    "memory_audit_context",
)
GUC_POLICIES = (
    ("memory_item", "memory_item_user"),
    ("memory_item", "memory_item_tenant_read"),
    ("memory_item", "memory_item_tenant_insert"),
    ("memory_item", "memory_item_tenant_update"),
    ("memory_audit", "memory_audit_tenant"),
)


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
        raise RuntimeError("shadow port binding is not 55540")
    identity = psql(
        "select current_database(), current_user, "
        "(select system_identifier::text from pg_control_system()), "
        "(select rolsuper::text from pg_roles where rolname = current_user)"
    ).split("|")
    if identity[0] != DB or identity[1] != "day83_admin" or identity[2] != EXPECTED_SYSTEM or identity[3] != "true":
        raise RuntimeError("shadow identity does not match the day83 database")
    if identity[2] == PRODUCTION_SYSTEM:
        raise RuntimeError("refusing the production system identifier")
    return {
        "database": identity[0], "user": identity[1], "system_identifier": identity[2],
        "superuser": identity[3] == "true", "host_ports": host_ports,
    }


def policy_block(text: str, name: str, table: str) -> str:
    marker = f"CREATE POLICY {name} ON {table}"
    start = text.index(marker)
    rest = text[start + len(marker):]
    end = len(rest)
    for token in ("\nCREATE POLICY ", "\nCREATE FUNCTION ", "\nALTER TABLE ", "\nREVOKE "):
        found = rest.find(token)
        if found != -1:
            end = min(end, found)
    return (marker + rest[:end]).strip()


def review_sql() -> dict[str, object]:
    rollback = ROLLBACK_FILE.read_text(encoding="utf-8")
    source = SOURCE_FILE.read_text(encoding="utf-8")
    upper = rollback.upper()
    forbidden = [word for word in ("TRUNCATE", "DELETE FROM", "DROP TABLE", "DROP SCHEMA", "FLUSH") if word in upper]
    bodies = {
        f"{table}.{name}": policy_block(rollback, name, f"agent.{table}") == policy_block(source, name, f"agent.{table}")
        for table, name in GUC_POLICIES
    }
    transactional = any(line.strip().upper() in {"BEGIN;", "START TRANSACTION", "START TRANSACTION;"} for line in rollback.splitlines())
    return {
        "refuses_named_databases": "current_database() IN ('enterprise', 'day71_auth_shadow', 'day72_auth_shadow')" in rollback,
        "requires_restore_guc": "restore-guc" in rollback,
        "requires_superuser": "rolsuper" in rollback,
        "file_wraps_one_transaction": transactional,
        "statements_are_transactional_ddl": "CONCURRENTLY" not in upper and "VACUUM" not in upper,
        "context_names_present": all(name in rollback for name in CONTEXT_POLICIES),
        "drops_only_named_function": "DROP FUNCTION IF EXISTS agent.memory_context_write_guard();" in rollback,
        "drops_only_named_trigger": "DROP TRIGGER IF EXISTS memory_context_write_guard ON agent.memory_item;" in rollback,
        "guc_matches_005": bodies,
        "forbidden_statements": forbidden,
        "keeps_maintainer_names": "memory_item_maintainer" not in rollback and "memory_audit_maintainer" not in rollback,
        "mentions_checkpoint": "checkpoint" in rollback.lower(),
    }


def snapshot() -> dict[str, object]:
    policies = []
    text = psql(
        """
        select c.relname || chr(31) || p.polname || chr(31) || p.polcmd::text || chr(31) ||
               p.polpermissive::text || chr(31) ||
               coalesce((select string_agg(r.rolname, ',' order by r.rolname) from pg_roles r where r.oid = any(p.polroles)), '') || chr(31) ||
               regexp_replace(coalesce(pg_get_expr(p.polqual, p.polrelid), ''), E'\\\\s+', ' ', 'g') || chr(31) ||
               regexp_replace(coalesce(pg_get_expr(p.polwithcheck, p.polrelid), ''), E'\\\\s+', ' ', 'g')
        from pg_policy p
        join pg_class c on c.oid = p.polrelid
        join pg_namespace n on n.oid = c.relnamespace
        where n.nspname = 'agent'
          and c.relname in ('memory_item', 'memory_audit', 'checkpoints', 'checkpoint_blobs', 'checkpoint_writes', 'thread_run')
        order by c.relname, p.polname
        """
    )
    for line in text.splitlines():
        if not line.strip():
            continue
        table, name, command, permissive, roles, using_expr, check_expr = line.split("\x1f", 6)
        policies.append({
            "table": table, "name": name, "command": command, "permissive": permissive == "true",
            "roles": roles, "using": using_expr, "check": check_expr,
            "uses_context": "current_context" in using_expr or "current_context" in check_expr,
        })
    memory, audit = psql(
        "select (select count(*) from agent.memory_item), (select count(*) from agent.memory_audit)"
    ).split("|")
    memory_hash, audit_hash = psql(
        """
        select
          (select md5(string_agg(md5(id::text || content || status || version::text), '' order by id)) from agent.memory_item),
          (select md5(string_agg(md5(id::text || action || coalesce(request_id, '')), '' order by id)) from agent.memory_audit)
        """
    ).split("|")
    checkpoints = psql(
        """
        select (select count(*) from agent.checkpoints) || '|' ||
               (select count(*) from agent.checkpoint_blobs) || '|' ||
               (select count(*) from agent.checkpoint_writes)
        """
    )
    blob_count, write_count = checkpoints.split("|")[1:]
    checkpoint_count = checkpoints.split("|")[0]
    rls = psql(
        """
        select c.relname || '=' || c.relrowsecurity::text || '/' || c.relforcerowsecurity::text
        from pg_class c join pg_namespace n on n.oid = c.relnamespace
        where n.nspname = 'agent' and c.relname in ('memory_item', 'memory_audit')
        order by c.relname
        """
    )
    triggers = psql(
        """
        select c.relname || '.' || t.tgname
        from pg_trigger t
        join pg_class c on c.oid = t.tgrelid
        join pg_namespace n on n.oid = c.relnamespace
        where n.nspname = 'agent' and c.relname in ('memory_item', 'memory_audit') and not t.tgisinternal
        order by 1
        """
    )
    functions = psql(
        """
        select n.nspname || '.' || p.proname
        from pg_proc p join pg_namespace n on n.oid = p.pronamespace
        where n.nspname = 'auth' or (n.nspname = 'agent' and p.proname like 'memory_%')
        order by 1
        """
    )
    versions = psql(
        "select coalesce(string_agg(version || ':' || name, ',' order by version), '') from agent.schema_migrations"
    )
    auth_counts = psql(
        """
        select (select count(*) from auth.authorization_request) || '|' ||
               (select count(*) from auth.authorization_grant) || '|' ||
               (select count(*) from auth.transaction_context)
        """
    )
    return {
        "policies": policies,
        "counts": {"memory_item": int(memory), "memory_audit": int(audit)},
        "hashes": {"memory_item": memory_hash, "memory_audit": audit_hash},
        "checkpoints": {
            "checkpoints": int(checkpoint_count),
            "checkpoint_blobs": int(blob_count),
            "checkpoint_writes": int(write_count),
        },
        "rls": rls.splitlines(),
        "triggers": [line for line in triggers.splitlines() if line],
        "functions": [line for line in functions.splitlines() if line],
        "schema_migrations": versions,
        "auth_counts": {
            "authorization_request": int(auth_counts.split("|")[0]),
            "authorization_grant": int(auth_counts.split("|")[1]),
            "transaction_context": int(auth_counts.split("|")[2]),
        },
        "guard": psql("select to_regprocedure('agent.memory_context_write_guard()') is not null"),
        "audit_immutable": psql("select to_regprocedure('agent.memory_audit_immutable()') is not null"),
    }


def production_snapshot() -> dict[str, object]:
    env: dict[str, str] = {}
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.strip().startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        env[key.strip()] = value.strip().strip('"').strip("'")
    if env.get("POSTGRES_DB") != "enterprise" or int(env.get("POSTGRES_PORT", "5432")) != 5432:
        raise RuntimeError("production snapshot target is unexpected")
    connection = psycopg.connect(
        host=env.get("POSTGRES_HOST", "127.0.0.1"), port=5432, dbname="enterprise",
        user=env["POSTGRES_USER"], password=env["POSTGRES_PASSWORD"],
        autocommit=True, connect_timeout=5,
    )
    try:
        if int(connection.info.port) != 5432 or connection.info.dbname != "enterprise":
            raise RuntimeError("production snapshot connected to an unexpected database")
        connection.execute("set default_transaction_read_only = on")
        identity = connection.execute("select system_identifier::text from pg_control_system()").fetchone()[0]
        if identity != PRODUCTION_SYSTEM:
            raise RuntimeError("production snapshot system identifier changed")
        tables = (
            "agent.memory_item", "agent.memory_audit", "agent.checkpoints", "agent.checkpoint_blobs",
            "agent.checkpoint_writes", "agent.thread_run", "agent.schema_migrations",
        )
        counted = {table: connection.execute("select count(*) from " + table).fetchone()[0] for table in tables}
        auth = connection.execute("select to_regnamespace('auth')").fetchone()[0]
        return {"system_identifier": identity, "auth": None if auth is None else str(auth), "counts": counted, "read_only": True}
    finally:
        connection.close()


def apply_rollback() -> dict[str, object]:
    prefix = """
DO $day90_guard$
BEGIN
    IF current_database() IS DISTINCT FROM 'day83_auth_shadow' THEN
        RAISE EXCEPTION 'refusing database %', current_database();
    END IF;
    IF (SELECT system_identifier::text FROM pg_control_system()) IS DISTINCT FROM '7713836660027031590' THEN
        RAISE EXCEPTION 'refusing system identifier';
    END IF;
END
$day90_guard$;
SELECT set_config('auth.migration_confirm', 'restore-guc', false);
"""
    sql = prefix + "\n" + ROLLBACK_FILE.read_text(encoding="utf-8")
    completed = subprocess.run(
        ["docker", "exec", "-i", CONTAINER, "psql", "-U", "day83_admin", "-d", DB, "-v", "ON_ERROR_STOP=1", "-1"],
        input=sql, capture_output=True, text=True,
    )
    return {
        "exit_code": completed.returncode,
        "stdout": completed.stdout[-4000:],
        "stderr": completed.stderr[-1000:],
    }


def rotate_passwords() -> dict[str, str]:
    passwords = {"agent_app": secrets.token_urlsafe(18), "agent_authorizer": secrets.token_urlsafe(18)}
    psql(" ".join(f"ALTER ROLE {role} PASSWORD '{password}';" for role, password in passwords.items()))
    return passwords


def connect(user: str, password: str) -> psycopg.Connection:
    if PORT == 5432:
        raise RuntimeError("refusing production postgres")
    connection = psycopg.connect(
        host="127.0.0.1", port=PORT, dbname=DB, user=user, password=password,
        autocommit=False, connect_timeout=5, row_factory=tuple_row,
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
    statements = []
    ids: dict[str, str] = {}
    for key, tenant, actor, content in (
        ("a_user", TENANT_A, ACTOR_A, "day90-a-user"),
        ("b_user", TENANT_B, ACTOR_B, "day90-b-user"),
    ):
        memory_id = uuid4()
        ids[key] = str(memory_id)
        digest = hashlib.sha256(content.encode()).hexdigest()
        statements.append(
            "insert into agent.memory_item (id, tenant_id, user_id, scope, memory_type, content, source, "
            "confidence, status, created_by, content_sha256) values "
            f"('{memory_id}', '{tenant}', '{actor}', 'user', 'preference', '{content}', 'user_explicit', "
            f"1.00, 'active', '{actor}', '{digest}');"
        )
    psql(" ".join(statements))
    return ids


def cleanup() -> None:
    psql(
        "set role agent_migrator; "
        "delete from agent.memory_audit where memory_id in "
        "(select id from agent.memory_item where content like 'day90-%') "
        "or request_id like 'day90-%'; "
        "delete from agent.memory_item where content like 'day90-%'; "
        "reset role; "
        "delete from auth.transaction_context where grant_id in "
        "(select grant_id from auth.authorization_request where request_id like 'day90-%'); "
        "delete from auth.authorization_grant where request_id like 'day90-%'; "
        "delete from auth.authorization_request where request_id like 'day90-%';"
    )


def issue(authorizer: psycopg.Connection, request_id: str) -> str:
    grant_id = uuid4()
    authorizer.execute(
        """
        select outcome from auth.issue_memory_grant(
            %s, %s, %s, %s, 'memory_list_user', 'memory', null, 'user', false, false, null, null, null,
            clock_timestamp() + interval '2 minutes', %s
        )
        """,
        (grant_id, request_id, TENANT_A, ACTOR_A, PROOF),
    )
    authorizer.commit()
    return str(grant_id)


def legacy_tests(app: psycopg.Connection, seeded: dict[str, str]) -> dict[str, object]:
    guc(app, TENANT_A, ACTOR_A)
    visible_a = app.execute("select count(*) from agent.memory_item where tenant_id = %s", (TENANT_A,)).fetchone()[0]
    visible_b = app.execute("select count(*) from agent.memory_item where tenant_id = %s", (TENANT_B,)).fetchone()[0]
    content = "day90-a-created"
    digest = hashlib.sha256(content.encode()).hexdigest()
    app.execute(
        """
        insert into agent.memory_item (
            tenant_id, user_id, scope, memory_type, content, source, confidence, status, created_by, content_sha256
        ) values (%s, %s, 'user', 'preference', %s, 'user_explicit', 1.00, 'active', %s, %s)
        """,
        (TENANT_A, ACTOR_A, content, ACTOR_A, digest),
    )
    memory_id = app.execute("select id from agent.memory_item where content = %s", (content,)).fetchone()[0]
    app.execute(
        """
        insert into agent.memory_audit (memory_id, tenant_id, actor_id, action, request_id, content_sha256)
        values (%s, %s, %s, 'create', 'day90-legacy', %s)
        """,
        (memory_id, TENANT_A, ACTOR_A, digest),
    )
    app.commit()
    guc(app, TENANT_B, ACTOR_B, read="on", write="on")
    b_by_own_guc = app.execute("select count(*) from agent.memory_item where tenant_id = %s", (TENANT_B,)).fetchone()[0]
    a_by_b_guc = app.execute("select count(*) from agent.memory_item where tenant_id = %s", (TENANT_A,)).fetchone()[0]
    app.rollback()
    b_content = psql(f"select content from agent.memory_item where id = '{seeded['b_user']}'")
    return {
        "visible_a": visible_a, "visible_b": visible_b, "inserted": str(memory_id),
        "b_visible_under_b_guc": b_by_own_guc, "a_visible_under_b_guc": a_by_b_guc, "b_content": b_content,
    }


def context_after_rollback(app: psycopg.Connection, authorizer: psycopg.Connection) -> dict[str, object]:
    grant_id = issue(authorizer, "day90-context")
    app.execute("select auth.consume_grant(%s, %s)", (grant_id, PROOF))
    context_rows = app.execute("select count(*) from auth.current_context()").fetchone()[0]
    rows_without_guc = app.execute("select count(*) from agent.memory_item").fetchone()[0]
    app.rollback()
    grant_id = issue(authorizer, "day90-context-guc")
    guc(app, TENANT_B, ACTOR_B, read="on", write="on")
    app.execute("select auth.consume_grant(%s, %s)", (grant_id, PROOF))
    context_tenant = app.execute("select tenant_id::text from auth.current_context()").fetchone()[0]
    seen_b = app.execute("select count(*) from agent.memory_item where tenant_id = %s", (TENANT_B,)).fetchone()[0]
    app.rollback()
    return {
        "context_rows_without_guc": context_rows,
        "rows_without_guc": rows_without_guc,
        "context_tenant_with_forged_guc": context_tenant,
        "b_rows_with_context_and_b_guc": seen_b,
    }


def preserved(before: dict[str, object], after: dict[str, object]) -> dict[str, object]:
    def names(snapshot_rows: list[dict[str, object]], table: str) -> list[str]:
        return sorted(row["name"] for row in snapshot_rows if row["table"] == table)

    after_policies = after["policies"]
    guc = [row for row in after_policies if (row["table"], row["name"]) in GUC_POLICIES]
    return {
        "context_policies_absent": not any(row["name"] in CONTEXT_POLICIES for row in after_policies),
        "guard_absent": after["guard"] == "f",
        "trigger_absent": "memory_item.memory_context_write_guard" not in after["triggers"],
        "guc_count": len(guc),
        "guc_without_context": all(not row["uses_context"] for row in guc),
        "guc_public": all(row["roles"] == "" and row["permissive"] for row in guc),
        "maintainer_present": {"memory_item_maintainer", "memory_audit_maintainer"} <= {row["name"] for row in after_policies},
        "audit_immutable": after["audit_immutable"] == "t",
        "audit_trigger": "memory_audit.memory_audit_no_change" in after["triggers"],
        "rls": after["rls"],
        "auth_functions_kept": [name for name in before["functions"] if name.startswith("auth.")] == [name for name in after["functions"] if name.startswith("auth.")],
        "checkpoint_policies_kept": names(before["policies"], "checkpoints") == names(after_policies, "checkpoints")
        and names(before["policies"], "checkpoint_blobs") == names(after_policies, "checkpoint_blobs")
        and names(before["policies"], "checkpoint_writes") == names(after_policies, "checkpoint_writes"),
        "checkpoint_counts_kept": before["checkpoints"] == after["checkpoints"],
        "schema_migrations_kept": before["schema_migrations"] == after["schema_migrations"],
        "hashes_kept": before["hashes"] == after["hashes"],
        "counts_kept": before["counts"] == after["counts"],
    }


def main() -> int:
    report: dict[str, object] = {"review": review_sql()}
    try:
        review = report["review"]
        if review["forbidden_statements"] or not all(review["guc_matches_005"].values()) or review["mentions_checkpoint"]:
            raise RuntimeError("rollback SQL does not match the reviewed 006 rollback")
        if not review["statements_are_transactional_ddl"] or review["file_wraps_one_transaction"]:
            raise RuntimeError("rollback SQL transaction shape changed")
        report["shadow"] = assert_shadow_target()
        report["production_before"] = production_snapshot()
        report["before"] = snapshot()
        if report["before"]["guard"] != "t":
            raise RuntimeError("006 guard is absent; refusing to replay the rollback")
        report["execution"] = apply_rollback()
        report["after"] = snapshot()
        if report["execution"]["exit_code"] != 0:
            raise RuntimeError("rollback exited nonzero; no retry")
        report["preserved"] = preserved(report["before"], report["after"])
        passwords = rotate_passwords()
        seeded = seed()
        app = connect("agent_app", passwords["agent_app"])
        authorizer = connect("agent_authorizer", passwords["agent_authorizer"])
        try:
            report["role"] = app.execute(
                "select current_user, rolsuper, rolbypassrls from pg_roles where rolname = current_user"
            ).fetchone()
            app.rollback()
            report["legacy"] = legacy_tests(app, seeded)
            report["context"] = context_after_rollback(app, authorizer)
        finally:
            app.close()
            authorizer.close()
    except Exception as exc:
        report["error"] = type(exc).__name__ + ": " + str(exc)[:400]
        if "after" not in report:
            try:
                report["after_error"] = snapshot()
            except Exception as inner:
                report["after_error"] = type(inner).__name__
    finally:
        try:
            cleanup()
        except Exception as exc:
            report["cleanup_error"] = type(exc).__name__ + ": " + str(exc)[:200]
        try:
            report["counts_after_cleanup"] = psql(
                "select (select count(*) from agent.memory_item), (select count(*) from agent.memory_audit)"
            )
        except Exception:
            pass
        try:
            report["production_after"] = production_snapshot()
        except Exception as exc:
            report["production_after_error"] = type(exc).__name__
    before = report.get("before") or {}
    after = report.get("after") or {}
    legacy = report.get("legacy") or {}
    context = report.get("context") or {}
    preserved_result = report.get("preserved") or {}
    checks = {
        "sql_reviewed": report["review"]["guc_matches_005"] and not report["review"]["forbidden_statements"],
        "atomic_exit": (report.get("execution") or {}).get("exit_code") == 0,
        "context_removed": preserved_result.get("context_policies_absent") is True and preserved_result.get("guard_absent") is True and preserved_result.get("trigger_absent") is True,
        "guc_restored": preserved_result.get("guc_count") == 5 and preserved_result.get("guc_without_context") is True and preserved_result.get("guc_public") is True,
        "rls_forced": after.get("rls") == ["memory_audit=true/true", "memory_item=true/true"],
        "kept_objects": preserved_result.get("maintainer_present") is True and preserved_result.get("audit_immutable") is True and preserved_result.get("audit_trigger") is True and preserved_result.get("auth_functions_kept") is True and preserved_result.get("checkpoint_policies_kept") is True and preserved_result.get("checkpoint_counts_kept") is True and preserved_result.get("schema_migrations_kept") is True,
        "legacy_read_write": legacy.get("visible_a") == 1 and legacy.get("visible_b") == 0 and bool(legacy.get("inserted")) and legacy.get("b_content") == "day90-b-user",
        "legacy_guc_identity": legacy.get("b_visible_under_b_guc") == 1 and legacy.get("a_visible_under_b_guc") == 0,
        "context_grants_nothing": context.get("context_rows_without_guc") == 1 and context.get("rows_without_guc") == 0 and context.get("context_tenant_with_forged_guc") == str(TENANT_A) and context.get("b_rows_with_context_and_b_guc") == 1,
        "data_kept": preserved_result.get("hashes_kept") is True and preserved_result.get("counts_kept") is True,
        "cleanup_restored": report.get("counts_after_cleanup") == f"{before.get('counts', {}).get('memory_item')}|{before.get('counts', {}).get('memory_audit')}",
        "production_unchanged": report.get("production_before") == report.get("production_after"),
    }
    report["checks"] = checks
    report["passed"] = all(checks.values()) and "error" not in report
    public = {
        "passed": report["passed"],
        "error": report.get("error"),
        "checks": checks,
        "shadow": report.get("shadow"),
        "execution_exit": (report.get("execution") or {}).get("exit_code"),
        "before_counts": before.get("counts"),
        "after_counts": after.get("counts"),
        "before_hashes": before.get("hashes"),
        "after_hashes": after.get("hashes"),
        "rls": after.get("rls"),
        "triggers_after": after.get("triggers"),
        "guard_after": after.get("guard"),
        "legacy": legacy,
        "context": context,
        "counts_after_cleanup": report.get("counts_after_cleanup"),
        "production_unchanged": checks["production_unchanged"],
        "preserved": preserved_result,
    }
    (HERE / "day90_results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(public, ensure_ascii=False))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
