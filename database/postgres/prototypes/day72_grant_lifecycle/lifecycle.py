"""Day72 lifecycle checks. Runs only against the shadow connection passed in."""

from __future__ import annotations

import threading

from psycopg import sql


def run(
    admin,
    authorizer,
    app,
    passwords,
    admin_password,
    results,
    issue_memory,
    issue_run,
    issue_expire,
    error_state,
    connect_shadow,
    record,
    tenant,
    actor,
    other_actor,
    system,
    memory_row,
    admin_user,
) -> None:
    def role_value(role: str, statement: str, params: tuple[object, ...] = ()):
        admin.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
        try:
            row = admin.execute(statement, params).fetchone()
            return None if row is None else row[0]
        finally:
            admin.execute("RESET ROLE")

    def status(request: str) -> str | None:
        row = admin.execute("SELECT status FROM auth.authorization_request WHERE request_id = %s", (request,)).fetchone()
        return None if row is None else row[0]

    def grants(table: str, request: str) -> int:
        query = sql.SQL("SELECT count(*) FROM auth.{} WHERE request_id = %s").format(sql.Identifier(table))
        return admin.execute(query, (request,)).fetchone()[0]

    stale = issue_memory(authorizer, "day72-stale", tenant, actor, "memory_list_user", "user", False, False)
    admin.execute("UPDATE auth.authorization_grant SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE request_id = 'day72-stale'")
    refused = error_state(app, "SELECT auth.consume_grant(%s)", (stale["grant_id"],))
    refreshed = issue_memory(authorizer, "day72-stale", tenant, actor, "memory_list_user", "user", False, False)
    stale_row = admin.execute(
        "SELECT expires_at > pg_catalog.clock_timestamp(), count(*) FROM auth.authorization_grant WHERE request_id = 'day72-stale' GROUP BY expires_at"
    ).fetchone()
    record(
        results,
        "expired-grant-is-not-consumed",
        refused == "28000" and status("day72-stale") == "issued" and refreshed.get("outcome") == "reused" and refreshed.get("grant_id") == stale.get("grant_id") and stale_row[0] is True and stale_row[1] == 1,
        {"consume": refused, "retry": refreshed.get("outcome"), "grants": stale_row[1]},
    )

    missing = issue_memory(authorizer, "day72-missing", tenant, actor, "memory_list_user", "user", False, False)
    admin.execute("DELETE FROM auth.authorization_grant WHERE request_id = 'day72-missing'")
    restored = issue_memory(authorizer, "day72-missing", tenant, actor, "memory_list_user", "user", False, False)
    record(
        results,
        "missing-grant-restores-same-id",
        restored.get("outcome") == "reused" and restored.get("grant_id") == missing.get("grant_id") and grants("authorization_grant", "day72-missing") == 1 and status("day72-missing") == "issued",
        {"outcome": restored.get("outcome")},
    )

    capped = issue_memory(authorizer, "day72-cap", tenant, actor, "memory_list_user", "user", False, False)
    admin.execute("UPDATE auth.authorization_request SET created_at = pg_catalog.clock_timestamp() - interval '14 minutes' WHERE request_id = 'day72-cap'")
    admin.execute("UPDATE auth.authorization_grant SET expires_at = pg_catalog.clock_timestamp() - interval '30 seconds' WHERE request_id = 'day72-cap'")
    capped_again = issue_memory(authorizer, "day72-cap", tenant, actor, "memory_list_user", "user", False, False)
    bounded = admin.execute(
        """
        SELECT grant_row.expires_at <= request_row.created_at + interval '15 minutes'
           AND grant_row.expires_at > pg_catalog.clock_timestamp()
        FROM auth.authorization_grant AS grant_row
        JOIN auth.authorization_request AS request_row ON request_row.request_id = grant_row.request_id
        WHERE grant_row.request_id = 'day72-cap'
        """
    ).fetchone()[0]
    record(
        results,
        "refresh-cannot-pass-retry-deadline",
        capped_again.get("outcome") == "reused" and capped_again.get("grant_id") == capped.get("grant_id") and grants("authorization_grant", "day72-cap") == 1 and bounded is True,
        {"outcome": capped_again.get("outcome")},
    )

    window = issue_memory(authorizer, "day72-window", tenant, actor, "memory_list_user", "user", False, False)
    admin.execute("UPDATE auth.authorization_request SET created_at = pg_catalog.clock_timestamp() - interval '16 minutes' WHERE request_id = 'day72-window'")
    admin.execute("UPDATE auth.authorization_grant SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE request_id = 'day72-window'")
    ended = issue_memory(authorizer, "day72-window", tenant, actor, "memory_list_user", "user", False, False)
    ended_again = issue_memory(authorizer, "day72-window", tenant, actor, "memory_list_user", "user", False, False)
    ended_consume = error_state(app, "SELECT auth.consume_grant(%s)", (window["grant_id"],))
    ended_conflict = issue_memory(authorizer, "day72-window", tenant, other_actor, "memory_list_user", "user", False, False)
    record(
        results,
        "retry-window-terminates",
        ended.get("outcome") == "terminated" and ended.get("grant_id") == window.get("grant_id") and ended_again.get("outcome") == "terminated" and grants("authorization_grant", "day72-window") == 0 and status("day72-window") == "terminated" and ended_consume == "28000" and ended_conflict.get("sqlstate") == "23505",
        {"first": ended.get("outcome"), "second": ended_again.get("outcome"), "consume": ended_consume, "conflict": ended_conflict.get("sqlstate")},
    )

    run_fresh = issue_run(authorizer, "day72-run-life", tenant, actor, "thread-life")
    admin.execute("UPDATE auth.run_grant SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE request_id = 'day72-run-life'")
    run_again = issue_run(authorizer, "day72-run-life", tenant, actor, "thread-life")
    admin.execute("UPDATE auth.authorization_request SET created_at = pg_catalog.clock_timestamp() - interval '16 minutes' WHERE request_id = 'day72-run-life'")
    run_ended = issue_run(authorizer, "day72-run-life", tenant, actor, "thread-life")
    expire_fresh = issue_expire(authorizer, "day72-expire-life", tenant, system, 4)
    admin.execute("UPDATE auth.expire_grant SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE request_id = 'day72-expire-life'")
    expire_again = issue_expire(authorizer, "day72-expire-life", tenant, system, 4)
    admin.execute("UPDATE auth.authorization_request SET created_at = pg_catalog.clock_timestamp() - interval '16 minutes' WHERE request_id = 'day72-expire-life'")
    expire_ended = issue_expire(authorizer, "day72-expire-life", tenant, system, 4)
    record(
        results,
        "run-expire-refresh-and-terminate",
        run_again.get("outcome") == "reused" and run_again.get("grant_id") == run_fresh.get("grant_id") and grants("run_grant", "day72-run-life") == 0 and run_ended.get("outcome") == "terminated" and expire_again.get("outcome") == "reused" and expire_again.get("grant_id") == expire_fresh.get("grant_id") and expire_ended.get("outcome") == "terminated" and grants("expire_grant", "day72-expire-life") == 0,
        {"run": run_ended.get("outcome"), "expire": expire_ended.get("outcome")},
    )

    live = issue_memory(authorizer, "day72-clean-live", tenant, actor, "memory_list_user", "user", False, False)
    admin.execute("UPDATE auth.authorization_grant SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE request_id = 'day72-clean-live'")
    role_value("agent_auth_grant_owner", "SELECT auth.cleanup_expired_grants()")
    live_retry = issue_memory(authorizer, "day72-clean-live", tenant, actor, "memory_list_user", "user", False, False)
    record(
        results,
        "cleanup-keeps-refreshable-grant",
        live_retry.get("outcome") == "reused" and live_retry.get("grant_id") == live.get("grant_id") and grants("authorization_grant", "day72-clean-live") == 1 and status("day72-clean-live") == "issued",
        {"outcome": live_retry.get("outcome")},
    )

    past = issue_memory(authorizer, "day72-clean-past", tenant, actor, "memory_list_user", "user", False, False)
    admin.execute("UPDATE auth.authorization_request SET created_at = pg_catalog.clock_timestamp() - interval '16 minutes' WHERE request_id = 'day72-clean-past'")
    admin.execute("UPDATE auth.authorization_grant SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE request_id = 'day72-clean-past'")
    role_value("agent_auth_grant_owner", "SELECT auth.cleanup_expired_grants()")
    past_retry = issue_memory(authorizer, "day72-clean-past", tenant, actor, "memory_list_user", "user", False, False)
    record(
        results,
        "cleanup-terminates-without-new-grant",
        past_retry.get("outcome") == "terminated" and past_retry.get("grant_id") == past.get("grant_id") and grants("authorization_grant", "day72-clean-past") == 0 and status("day72-clean-past") == "terminated",
        {"outcome": past_retry.get("outcome")},
    )

    revoked = issue_memory(authorizer, "day72-revoke", tenant, actor, "memory_list_user", "user", False, False)
    revoked_flag = authorizer.execute("SELECT auth.revoke_unconsumed_grant(%s)", (revoked["grant_id"],)).fetchone()[0]
    authorizer.commit()
    revoked_retry = issue_memory(authorizer, "day72-revoke", tenant, actor, "memory_list_user", "user", False, False)
    revoked_consume = error_state(app, "SELECT auth.consume_grant(%s)", (revoked["grant_id"],))
    revoked_again = authorizer.execute("SELECT auth.revoke_unconsumed_grant(%s)", (revoked["grant_id"],)).fetchone()[0]
    authorizer.commit()
    record(
        results,
        "unconsumed-revoke",
        revoked_flag is True and revoked_retry.get("outcome") == "revoked" and revoked_retry.get("grant_id") == revoked.get("grant_id") and grants("authorization_grant", "day72-revoke") == 0 and revoked_consume == "28000" and revoked_again is False,
        {"outcome": revoked_retry.get("outcome"), "consume": revoked_consume},
    )

    consumed = issue_memory(authorizer, "day72-revoke-consumed", tenant, actor, "memory_list_user", "user", False, False)
    with app.transaction():
        app.execute("SELECT auth.consume_grant(%s)", (consumed["grant_id"],))
    app.commit()
    consumed_revoke = authorizer.execute("SELECT auth.revoke_unconsumed_grant(%s)", (consumed["grant_id"],)).fetchone()[0]
    authorizer.commit()
    consumed_retry = issue_memory(authorizer, "day72-revoke-consumed", tenant, actor, "memory_list_user", "user", False, False)
    record(
        results,
        "revoke-does-not-reopen-consumed",
        consumed_revoke is False and consumed_retry.get("outcome") == "consumed" and status("day72-revoke-consumed") == "consumed",
        {"revoke": consumed_revoke, "outcome": consumed_retry.get("outcome")},
    )

    admin.execute(
        """
        INSERT INTO shadow_agent.memory_audit (memory_id, tenant_id, actor_id, action, request_id, content_sha256)
        VALUES (%s, %s, %s, 'expire', 'day72-audit', %s)
        """,
        (memory_row, tenant, system, "ab" * 32),
    )
    before_audit = admin.execute(
        "SELECT id::text, memory_id::text, tenant_id::text, actor_id::text, action, request_id, content_sha256 FROM shadow_agent.memory_audit ORDER BY 1"
    ).fetchall()
    role_value("agent_auth_grant_owner", "SELECT auth.cleanup_expired_grants()")
    role_value("agent_auth_context_owner", "SELECT auth.cleanup_finished_contexts()")
    role_value("agent_auth_run_owner", "SELECT auth.cleanup_finished_runs()")
    role_value("agent_auth_grant_owner", "SELECT auth.cleanup_retired_requests()")
    after_audit = admin.execute(
        "SELECT id::text, memory_id::text, tenant_id::text, actor_id::text, action, request_id, content_sha256 FROM shadow_agent.memory_audit ORDER BY 1"
    ).fetchall()
    record(results, "cleanup-preserves-audit", before_audit == after_audit and len(after_audit) >= 1, {"rows": len(after_audit)})

    opened = issue_memory(authorizer, "day72-open-consume", tenant, actor, "memory_list_user", "user", False, False)
    holder = connect_shadow("agent_app", passwords["agent_app"])
    visible = 0
    hidden = -1
    try:
        holder.execute("SELECT auth.consume_grant(%s)", (opened["grant_id"],))
        role_value("agent_auth_grant_owner", "SELECT auth.cleanup_expired_grants()")
        role_value("agent_auth_context_owner", "SELECT auth.cleanup_finished_contexts()")
        visible = holder.execute("SELECT count(*) FROM auth.current_context()").fetchone()[0]
        hidden = admin.execute("SELECT count(*) FROM auth.transaction_context WHERE grant_id = %s", (opened["grant_id"],)).fetchone()[0]
    finally:
        holder.rollback()
        holder.close()
    opened_retry = issue_memory(authorizer, "day72-open-consume", tenant, actor, "memory_list_user", "user", False, False)
    record(
        results,
        "cleanup-during-open-consume",
        visible == 1 and hidden == 0 and opened_retry.get("outcome") == "reused" and opened_retry.get("grant_id") == opened.get("grant_id") and status("day72-open-consume") == "issued" and grants("authorization_grant", "day72-open-consume") == 1,
        {"visible": visible, "hidden": hidden, "retry": opened_retry.get("outcome")},
    )

    once = issue_memory(authorizer, "day72-once", tenant, actor, "memory_list_user", "user", False, False)
    with app.transaction():
        app.execute("SELECT auth.consume_grant(%s)", (once["grant_id"],))
    app.commit()
    duplicate = error_state(app, "SELECT auth.consume_grant(%s)", (once["grant_id"],))
    once_retry = issue_memory(authorizer, "day72-once", tenant, actor, "memory_list_user", "user", False, False)
    role_value("agent_auth_grant_owner", "SELECT auth.cleanup_expired_grants()")
    record(
        results,
        "consume-commit-stays-consumed",
        duplicate == "28000" and once_retry.get("outcome") == "consumed" and status("day72-once") == "consumed" and grants("authorization_grant", "day72-once") == 0,
        {"duplicate": duplicate, "retry": once_retry.get("outcome")},
    )

    locked = issue_memory(authorizer, "day72-lock-issue", tenant, actor, "memory_list_user", "user", False, False)
    admin.execute("UPDATE auth.authorization_request SET created_at = pg_catalog.clock_timestamp() - interval '16 minutes' WHERE request_id = 'day72-lock-issue'")
    admin.execute("UPDATE auth.authorization_grant SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE request_id = 'day72-lock-issue'")
    locker = connect_shadow(admin_user, admin_password)
    try:
        locker.execute("SELECT request_id FROM auth.authorization_request WHERE request_id = 'day72-lock-issue' FOR UPDATE")
        skipped = role_value("agent_auth_grant_owner", "SELECT auth.cleanup_expired_grants()")
        locked_status = locker.execute("SELECT status FROM auth.authorization_request WHERE request_id = 'day72-lock-issue'").fetchone()[0]
        locked_grants = locker.execute("SELECT count(*) FROM auth.authorization_grant WHERE request_id = 'day72-lock-issue'").fetchone()[0]
    finally:
        locker.rollback()
        locker.close()
    role_value("agent_auth_grant_owner", "SELECT auth.cleanup_expired_grants()")
    locked_retry = issue_memory(authorizer, "day72-lock-issue", tenant, actor, "memory_list_user", "user", False, False)
    record(
        results,
        "cleanup-issue-lock-skips-then-terminates",
        locked_status == "issued" and locked_grants == 1 and locked_retry.get("outcome") == "terminated" and grants("authorization_grant", "day72-lock-issue") == 0 and status("day72-lock-issue") == "terminated",
        {"during": locked_status, "skipped": skipped, "after": locked_retry.get("outcome")},
    )

    raced = issue_memory(authorizer, "day72-race-issue", tenant, actor, "memory_list_user", "user", False, False)
    admin.execute("UPDATE auth.authorization_request SET created_at = pg_catalog.clock_timestamp() - interval '16 minutes' WHERE request_id = 'day72-race-issue'")
    admin.execute("UPDATE auth.authorization_grant SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE request_id = 'day72-race-issue'")
    race_box: dict[str, object] = {}

    def cleanup_race() -> None:
        connection = connect_shadow(admin_user, admin_password, autocommit=True)
        try:
            connection.execute("SET ROLE agent_auth_grant_owner")
            race_box["cleaned"] = connection.execute("SELECT auth.cleanup_expired_grants()").fetchone()[0]
        finally:
            connection.close()

    def issue_race() -> None:
        connection = connect_shadow("agent_authorizer", passwords["agent_authorizer"])
        try:
            race_box["issued"] = issue_memory(connection, "day72-race-issue", tenant, actor, "memory_list_user", "user", False, False)
        finally:
            connection.close()

    threads = [threading.Thread(target=cleanup_race), threading.Thread(target=issue_race)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    race_requests = admin.execute("SELECT count(*) FROM auth.authorization_request WHERE request_id = 'day72-race-issue'").fetchone()[0]
    race_outcome = race_box.get("issued", {}).get("outcome") if isinstance(race_box.get("issued"), dict) else None
    record(
        results,
        "cleanup-issue-race",
        race_outcome == "terminated" and race_requests == 1 and grants("authorization_grant", "day72-race-issue") == 0 and status("day72-race-issue") == "terminated",
        {"outcome": race_outcome, "cleaned": race_box.get("cleaned")},
    )

    late = issue_memory(authorizer, "day72-race-consume", tenant, actor, "memory_list_user", "user", False, False)
    admin.execute("UPDATE auth.authorization_request SET created_at = pg_catalog.clock_timestamp() - interval '16 minutes' WHERE request_id = 'day72-race-consume'")
    consume_box: dict[str, object] = {}

    def cleanup_consume() -> None:
        connection = connect_shadow(admin_user, admin_password, autocommit=True)
        try:
            connection.execute("SET ROLE agent_auth_grant_owner")
            consume_box["cleaned"] = connection.execute("SELECT auth.cleanup_expired_grants()").fetchone()[0]
        finally:
            connection.close()

    def consume_late() -> None:
        connection = connect_shadow("agent_app", passwords["agent_app"])
        try:
            consume_box["state"] = error_state(connection, "SELECT auth.consume_grant(%s)", (late["grant_id"],))
        finally:
            connection.close()

    pair = [threading.Thread(target=cleanup_consume), threading.Thread(target=consume_late)]
    for thread in pair:
        thread.start()
    for thread in pair:
        thread.join(20)
    record(
        results,
        "cleanup-consume-race",
        consume_box.get("state") == "28000" and status("day72-race-consume") == "terminated" and grants("authorization_grant", "day72-race-consume") == 0,
        {"consume": consume_box.get("state"), "status": status("day72-race-consume")},
    )

    waiting = issue_memory(authorizer, "day72-lock-consume", tenant, actor, "memory_list_user", "user", False, False)
    admin.execute("UPDATE auth.authorization_request SET created_at = pg_catalog.clock_timestamp() - interval '16 minutes' WHERE request_id = 'day72-lock-consume'")
    waiter_lock = connect_shadow(admin_user, admin_password)
    waiter = connect_shadow("agent_app", passwords["agent_app"])
    try:
        waiter_lock.execute("SELECT request_id FROM auth.authorization_request WHERE request_id = 'day72-lock-consume' FOR UPDATE")
        waiter.execute("SET lock_timeout = '1s'")
        waited = error_state(waiter, "SELECT auth.consume_grant(%s)", (waiting["grant_id"],))
    finally:
        waiter_lock.rollback()
        waiter_lock.close()
        waiter.close()
    after_wait = error_state(app, "SELECT auth.consume_grant(%s)", (waiting["grant_id"],))
    still_issued = status("day72-lock-consume") == "issued" and grants("authorization_grant", "day72-lock-consume") == 1
    role_value("agent_auth_grant_owner", "SELECT auth.cleanup_expired_grants()")
    record(
        results,
        "cleanup-consume-lock",
        waited == "55P03" and after_wait == "28000" and still_issued and status("day72-lock-consume") == "terminated" and grants("authorization_grant", "day72-lock-consume") == 0,
        {"waited": waited, "after": after_wait},
    )

    shared = issue_memory(authorizer, "day72-global", tenant, actor, "memory_list_user", "user", False, False)
    cross_run = issue_run(authorizer, "day72-global", tenant, actor, "thread-global")
    cross_expire = issue_expire(authorizer, "day72-global", tenant, system, 2)
    record(
        results,
        "request-id-global-across-kinds",
        shared.get("outcome") == "issued" and cross_run.get("sqlstate") == "23505" and cross_expire.get("sqlstate") == "23505" and grants("authorization_grant", "day72-global") == 1,
        {"run": cross_run.get("sqlstate"), "expire": cross_expire.get("sqlstate")},
    )

    definitions = admin.execute(
        """
        SELECT p.proname, p.prosecdef, p.proconfig::text, pg_get_userbyid(p.proowner)
        FROM pg_proc AS p
        JOIN pg_namespace AS n ON n.oid = p.pronamespace
        WHERE n.nspname = 'auth'
        ORDER BY 1
        """
    ).fetchall()
    record(
        results,
        "definer-search-path",
        len(definitions) > 0 and all(row[1] is True and row[2] is not None and "search_path=pg_catalog" in row[2] for row in definitions),
        {"functions": len(definitions)},
    )
    owner_of = {row[0]: row[3] for row in definitions}
    expected_owners = {
        "issue_memory_grant": "agent_auth_grant_owner",
        "issue_run_grant": "agent_auth_grant_owner",
        "issue_expire_grant": "agent_auth_grant_owner",
        "consume_grant": "agent_auth_context_owner",
        "consume_expire_grant": "agent_auth_context_owner",
        "consume_run_grant": "agent_auth_run_owner",
        "attach_run": "agent_auth_run_owner",
        "revoke_run": "agent_auth_run_owner",
        "revoke_unconsumed_grant": "agent_auth_grant_owner",
        "cleanup_expired_grants": "agent_auth_grant_owner",
        "cleanup_finished_contexts": "agent_auth_context_owner",
        "cleanup_finished_runs": "agent_auth_run_owner",
        "cleanup_retired_requests": "agent_auth_grant_owner",
        "current_context": "agent_auth_context_owner",
    }
    record(
        results,
        "owner-separation",
        all(owner_of.get(name) == owner for name, owner in expected_owners.items()),
        {name: owner_of.get(name) for name in expected_owners},
    )
    owner_roles = admin.execute(
        """
        SELECT rolcanlogin, rolsuper, rolbypassrls, rolcreaterole, rolinherit
        FROM pg_roles
        WHERE rolname IN ('agent_auth_owner', 'agent_auth_grant_owner', 'agent_auth_context_owner', 'agent_auth_run_owner')
        ORDER BY rolname
        """
    ).fetchall()
    record(
        results,
        "owners-nologin-separated",
        len(owner_roles) == 4 and all(tuple(row) == (False, False, False, False, False) for row in owner_roles),
        {"rows": [list(row) for row in owner_roles]},
    )
    body = admin.execute("SELECT pg_get_functiondef('auth.cleanup_expired_grants()'::regprocedure)").fetchone()[0]
    record(
        results,
        "cleanup-batches-and-skips-locks",
        "LIMIT 500" in body and "SKIP LOCKED" in body and "terminated" in body,
        {"limited": "LIMIT 500" in body},
    )
