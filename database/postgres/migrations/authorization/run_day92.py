"""Day92 shadow check for Knowledge QA recall grants.

This connects only after the day83 shadow identity matches. It does not apply
006, authorization 007, 009, or the rollback. Context-policy isolation stays
unverified because those policies are not on this database.
"""

from __future__ import annotations

import json
import secrets
import subprocess
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg_pool import ConnectionPool

from app.persistence.authorization_transaction import (
    AuthorizationTransactionFailed,
    FailClosedConnection,
    release_authorization_failure,
)

ROOT = Path(__file__).resolve().parents[4]
CONTAINER = "enterprise-agent-day83-auth-shadow"
DB = "day83_auth_shadow"
EXPECTED_SYSTEM = "7713836660027031590"
PRODUCTION_SYSTEM = "7706444388902686758"
PORT = 55540


def psql(sql: str) -> str:
    completed = subprocess.run(
        ["docker", "exec", "-i", CONTAINER, "psql", "-U", "day83_admin", "-d", DB, "-v", "ON_ERROR_STOP=1", "-tA"],
        input=sql,
        capture_output=True,
        text=True,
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
    return {"database": identity[0], "system_identifier": identity[2], "host_port": host_ports[0]}


def rotate_passwords() -> dict[str, str]:
    passwords = {"agent_app": secrets.token_urlsafe(18), "agent_authorizer": secrets.token_urlsafe(18)}
    statements = " ".join(
        f"ALTER ROLE {role} PASSWORD '{password}';" for role, password in passwords.items()
    )
    psql(statements)
    return passwords


def connect(user: str, password: str, *, connection_class: type | None = None) -> psycopg.Connection:
    kwargs = {
        "host": "127.0.0.1",
        "port": PORT,
        "dbname": DB,
        "user": user,
        "password": password,
        "autocommit": False,
        "connect_timeout": 5,
    }
    if connection_class is None:
        return psycopg.connect(**kwargs)
    return connection_class.connect(**kwargs)


def issue(authorizer: psycopg.Connection, request_id: str, tenant, actor, action: str, scope: str | None, read: bool) -> tuple[str, str]:
    proof = secrets.token_urlsafe(32)
    row = authorizer.execute(
        """
        select grant_id::text, outcome
        from auth.issue_memory_grant(
            %s, %s, %s, %s, %s, 'memory', null, %s, %s, false, null, null, null,
            clock_timestamp() + interval '2 minutes', %s
        )
        """,
        (uuid4(), request_id, tenant, actor, action, scope, read, proof),
    ).fetchone()
    authorizer.commit()
    return str(row[0]), proof


def counts() -> dict[str, int]:
    memory, audit, requests, grants, contexts = psql(
        "select (select count(*) from agent.memory_item), "
        "(select count(*) from agent.memory_audit), "
        "(select count(*) from auth.authorization_request), "
        "(select count(*) from auth.authorization_grant), "
        "(select count(*) from auth.transaction_context)"
    ).split("|")
    return {
        "memory_item": int(memory),
        "memory_audit": int(audit),
        "authorization_request": int(requests),
        "authorization_grant": int(grants),
        "transaction_context": int(contexts),
    }


def cleanup(grant_ids: list[str]) -> None:
    if grant_ids:
        quoted = ", ".join("'" + grant_id + "'" for grant_id in grant_ids)
        psql(f"DELETE FROM auth.transaction_context WHERE grant_id IN ({quoted})")
    psql("DELETE FROM auth.authorization_grant WHERE request_id LIKE 'day92-%'")
    psql("DELETE FROM auth.authorization_request WHERE request_id LIKE 'day92-%'")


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
        host=env.get("POSTGRES_HOST", "127.0.0.1"),
        port=5432,
        dbname="enterprise",
        user=env["POSTGRES_USER"],
        password=env["POSTGRES_PASSWORD"],
        autocommit=True,
        connect_timeout=5,
    )
    try:
        if int(connection.info.port) != 5432 or connection.info.dbname != "enterprise":
            raise RuntimeError("production snapshot connected to an unexpected database")
        connection.execute("set default_transaction_read_only = on")
        identity = connection.execute("select system_identifier::text from pg_control_system()").fetchone()[0]
        if identity != PRODUCTION_SYSTEM:
            raise RuntimeError("production snapshot system identifier changed")
        tables = (
            "agent.memory_item",
            "agent.memory_audit",
            "agent.checkpoints",
            "agent.checkpoint_blobs",
            "agent.checkpoint_writes",
            "agent.thread_run",
            "agent.schema_migrations",
        )
        counted = {table: int(connection.execute("select count(*) from " + table).fetchone()[0]) for table in tables}
        auth = connection.execute("select to_regnamespace('auth')").fetchone()[0]
        return {
            "system_identifier": identity,
            "auth": None if auth is None else str(auth),
            "counts": counted,
            "read_only": True,
        }
    finally:
        connection.close()


def main() -> None:
    identity = assert_shadow_target()
    before = counts()
    production_before = production_snapshot()
    passwords = rotate_passwords()
    grant_ids: list[str] = []
    checks: dict[str, object] = {
        "migrations_executed": [],
        "context_policy_rls": "未验证",
        "guard_present": psql("select to_regprocedure('agent.memory_context_write_guard()') is not null") == "t",
    }
    tenant = uuid4()
    actor = uuid4()
    other_actor = uuid4()
    try:
        authorizer = connect("agent_authorizer", passwords["agent_authorizer"])
        app = connect("agent_app", passwords["agent_app"], connection_class=FailClosedConnection)
        if app.info.dbname != DB or int(app.info.port) != PORT:
            raise RuntimeError("app connection left the shadow")
        grant_id, proof = issue(authorizer, "day92-same-transaction", tenant, actor, "memory_list_user", "user", False)
        grant_ids.append(grant_id)
        consumed = app.execute("select grant_id::text, action from auth.consume_grant(%s, %s)", (grant_id, proof)).fetchone()
        context = app.execute(
            "select tenant_id::text, actor_id::text, action, allow_tenant_write from auth.current_context()"
        ).fetchone()
        recalled = app.execute("select count(*) from agent.memory_item").fetchone()
        checks["same_transaction"] = (
            consumed[0] == grant_id
            and consumed[1] == "memory_list_user"
            and context[0] == str(tenant)
            and context[1] == str(actor)
            and context[2] == "memory_list_user"
            and context[3] is False
            and recalled is not None
        )
        app.rollback()

        missing = FailClosedConnection.connect(
            host="127.0.0.1", port=PORT, dbname=DB, user="agent_app",
            password=passwords["agent_app"], autocommit=False, connect_timeout=5,
        )
        missing.execute("SAVEPOINT day92")
        try:
            missing.execute("select auth.consume_grant(%s, %s)", (uuid4(), secrets.token_urlsafe(32)))
            checks["missing_grant_sqlstate"] = "no-error"
        except psycopg.Error as exc:
            checks["missing_grant_sqlstate"] = exc.sqlstate
        blocked = []
        for statement in ("ROLLBACK TO SAVEPOINT day92", "select 1"):
            try:
                missing.execute(statement)
                blocked.append(False)
            except AuthorizationTransactionFailed:
                blocked.append(True)
        try:
            missing.commit()
            blocked.append(False)
        except AuthorizationTransactionFailed:
            blocked.append(True)
        checks["fail_closed_after_savepoint"] = blocked == [True, True, True]
        missing.close()

        replay_id, replay_proof = issue(authorizer, "day92-replay", tenant, actor, "memory_list_user", "user", False)
        grant_ids.append(replay_id)
        replay = connect("agent_app", passwords["agent_app"])
        replay.execute("select auth.consume_grant(%s, %s)", (replay_id, replay_proof))
        replay.commit()
        try:
            replay.execute("select auth.consume_grant(%s, %s)", (replay_id, replay_proof))
            checks["replay_sqlstate"] = "no-error"
            replay.rollback()
        except psycopg.Error as exc:
            checks["replay_sqlstate"] = exc.sqlstate
            replay.rollback()
        replay.close()

        expire_id, expire_proof = issue(authorizer, "day92-expire", tenant, actor, "memory_list_user", "user", False)
        grant_ids.append(expire_id)
        psql(
            "UPDATE auth.authorization_grant SET expires_at = clock_timestamp() - interval '1 second' "
            "WHERE request_id = 'day92-expire'"
        )
        expired = connect("agent_app", passwords["agent_app"])
        try:
            expired.execute("select auth.consume_grant(%s, %s)", (expire_id, expire_proof))
            checks["expired_sqlstate"] = "no-error"
            expired.rollback()
        except psycopg.Error as exc:
            checks["expired_sqlstate"] = exc.sqlstate
            expired.rollback()
        expired.close()

        write_id, write_proof = issue(authorizer, "day92-write", tenant, actor, "memory_create_user", "user", False)
        grant_ids.append(write_id)
        writing = connect("agent_app", passwords["agent_app"])
        writing.execute("select auth.consume_grant(%s, %s)", (write_id, write_proof))
        write_row = writing.execute(
            "select action, allow_tenant_write from auth.current_context()"
        ).fetchone()
        checks["write_grant_action"] = write_row[0]
        checks["write_grant_tenant_write"] = bool(write_row[1])
        writing.rollback()
        writing.close()

        cross_id, cross_proof = issue(authorizer, "day92-cross", tenant, other_actor, "memory_list_visible", None, True)
        grant_ids.append(cross_id)
        cross = connect("agent_app", passwords["agent_app"])
        cross.execute("select auth.consume_grant(%s, %s)", (cross_id, cross_proof))
        cross_row = cross.execute("select tenant_id::text, actor_id::text from auth.current_context()").fetchone()
        checks["cross_identity_context_matches_grant"] = cross_row == (str(tenant), str(other_actor))
        checks["cross_identity_is_not_the_other_actor"] = cross_row[1] != str(actor)
        cross.rollback()
        cross.close()

        pool = ConnectionPool(
            conninfo="",
            kwargs={
                "host": "127.0.0.1",
                "port": PORT,
                "dbname": DB,
                "user": "agent_app",
                "password": passwords["agent_app"],
                "connect_timeout": 5,
            },
            connection_class=FailClosedConnection,
            reset=release_authorization_failure,
            min_size=1,
            max_size=1,
            timeout=5,
            open=True,
        )
        try:
            denied = False
            try:
                with pool.connection() as pooled:
                    pooled.execute("select auth.consume_grant(%s, %s)", (uuid4(), secrets.token_urlsafe(32)))
            except psycopg.Error as exc:
                denied = exc.sqlstate == "28000"
            with pool.connection() as pooled:
                reused = pooled.execute("select 1").fetchone()[0]
            checks["pool_reuse_after_denial"] = denied and reused == 1
        finally:
            pool.close()

        authorizer.close()
        app.close()
    finally:
        cleanup(grant_ids)
    after = counts()
    production_after = production_snapshot()
    checks["memory_unchanged"] = before["memory_item"] == after["memory_item"] and before["memory_audit"] == after["memory_audit"]
    checks["auth_restored"] = (
        before["authorization_request"] == after["authorization_request"]
        and before["authorization_grant"] == after["authorization_grant"]
        and before["transaction_context"] == after["transaction_context"]
    )
    checks["production_unchanged"] = production_before == production_after
    result = {
        "identity": identity,
        "before": before,
        "after": after,
        "production_before": production_before,
        "production_after": production_after,
        "checks": checks,
    }
    (Path(__file__).with_name("day92_results.json")).write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    required = [
        checks["same_transaction"] is True,
        checks["missing_grant_sqlstate"] == "28000",
        checks["fail_closed_after_savepoint"] is True,
        checks["replay_sqlstate"] == "28000",
        checks["expired_sqlstate"] == "28000",
        checks["write_grant_action"] == "memory_create_user",
        checks["cross_identity_context_matches_grant"] is True,
        checks["pool_reuse_after_denial"] is True,
        checks["memory_unchanged"] is True,
        checks["auth_restored"] is True,
        checks["production_unchanged"] is True,
        checks["guard_present"] is False,
        checks["migrations_executed"] == [],
    ]
    if not all(required):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
