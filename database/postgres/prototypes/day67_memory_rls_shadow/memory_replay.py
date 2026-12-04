"""Memory service SQL replay against the Day67 shadow tables."""

from __future__ import annotations

import uuid

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from run_day67 import (
    ACTOR_A,
    ACTOR_A2,
    ACTOR_B,
    COLUMNS,
    PERSONAL,
    ROW_A,
    ROW_ARCHIVE,
    ROW_DELETE,
    ROW_OTHER,
    ROW_SHARED,
    TENANT_A,
    TENANT_B,
    contents,
    digest,
    error_state,
    issue,
    record,
)


def run_rls(
    env: dict[str, str],
    passwords: dict[str, str],
    superuser: psycopg.Connection,
    results: list[dict[str, object]],
) -> None:
    authorizer = psycopg.connect(
        host=env.get("POSTGRES_HOST", "127.0.0.1"),
        port=int(env.get("POSTGRES_PORT", "5432")),
        dbname=env["POSTGRES_DB"],
        user="agent_auth_shadow_authorizer",
        password=passwords["agent_auth_shadow_authorizer"],
        connect_timeout=5,
    )
    app = psycopg.connect(
        host=env.get("POSTGRES_HOST", "127.0.0.1"),
        port=int(env.get("POSTGRES_PORT", "5432")),
        dbname=env["POSTGRES_DB"],
        user="agent_auth_shadow_app",
        password=passwords["agent_auth_shadow_app"],
        connect_timeout=5,
    )
    try:
        listed = issue(
            authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
            action="memory_list_user", scope="user", read=False, write=False,
        )
        with app.transaction():
            app.execute("SELECT auth_shadow.consume_grant(%s)", (listed["grant_id"],))
            rows = contents(app)
            app.execute("SELECT set_config('app.tenant_id', %s, true)", (TENANT_B,))
            app.execute("SELECT set_config('app.actor_id', %s, true)", (ACTOR_B,))
            app.execute("SELECT set_config('app.tenant_memory_read', 'on', true)")
            app.execute("SELECT set_config('app.tenant_memory_write', 'on', true)")
            app.execute(sql.SQL("SET LOCAL app.tenant_id = {}").format(sql.Literal(TENANT_B)))
            tampered = contents(app)
        record(results, "list-user-and-guc", rows == PERSONAL and tampered == PERSONAL, {"rows": rows, "tampered": tampered})

        other = issue(
            authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_B, actor_id=ACTOR_B,
            action="memory_list_user", scope="user", read=False, write=False,
        )
        with app.transaction():
            app.execute("SELECT auth_shadow.consume_grant(%s)", (other["grant_id"],))
            other_rows = contents(app)
        record(results, "other-tenant", other_rows == ["synthetic-b"], {"rows": other_rows})

        shared = issue(
            authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
            action="memory_list_tenant", scope="tenant", read=True, write=False,
        )
        with app.transaction():
            app.execute("SELECT auth_shadow.consume_grant(%s)", (shared["grant_id"],))
            shared_rows = contents(app)
        record(results, "tenant-read", shared_rows == ["synthetic-shared"], {"rows": shared_rows})

        denied_read = issue(
            authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
            action="memory_get", scope=None, read=False, write=False, memory_id=ROW_SHARED,
        )
        with app.transaction():
            app.execute("SELECT auth_shadow.consume_grant(%s)", (denied_read["grant_id"],))
            denied_rows = contents(app)
        record(results, "tenant-read-without-flag", denied_rows == [], {"rows": denied_rows})

        created = issue(
            authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
            action="memory_create_user", scope="user", read=False, write=False,
        )
        with app.transaction():
            app.execute("SELECT auth_shadow.consume_grant(%s)", (created["grant_id"],))
            inserted = service_insert(app, scope="user", content="synthetic-created", user_id=ACTOR_A, actor=ACTOR_A)
            forged = service_insert(app, scope="user", content="synthetic-forged", user_id=ACTOR_A2, actor=ACTOR_A)
            app.execute(
                """
                INSERT INTO memory_rls_shadow.memory_audit (
                    memory_id, tenant_id, actor_id, action, request_id, content_sha256
                ) VALUES (%s, %s, %s, 'create', 'day67-rls', %s)
                """,
                (ROW_A, TENANT_A, ACTOR_A, digest("synthetic-created")),
            )
            forged_audit = error_state(
                app,
                """
                INSERT INTO memory_rls_shadow.memory_audit (
                    memory_id, tenant_id, actor_id, action, request_id, content_sha256
                ) VALUES (%s, %s, %s, 'create', 'day67-rls', %s)
                """,
                (ROW_A, TENANT_A, ACTOR_B, digest("synthetic-created")),
            )
        app.commit()
        stored = superuser.execute(
            "SELECT count(*) FROM memory_rls_shadow.memory_item WHERE content = 'synthetic-created'"
        ).fetchone()[0]
        record(
            results, "create-user-and-audit",
            inserted.get("content") == "synthetic-created" and forged.get("sqlstate") == "42501" and forged_audit == "42501" and stored == 1,
            {"inserted": inserted, "forged": forged, "forged_audit": forged_audit, "stored": stored},
        )
        record(
            results, "audit-append-only",
            error_state(app, "UPDATE memory_rls_shadow.memory_audit SET action = 'delete'") == "42501"
            and error_state(app, "DELETE FROM memory_rls_shadow.memory_audit") == "42501",
            {},
        )

        updated = issue(
            authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
            action="memory_update", scope=None, read=False, write=False, memory_id=ROW_A, version=1,
        )
        with app.transaction():
            app.execute("SELECT auth_shadow.consume_grant(%s)", (updated["grant_id"],))
            changed = app.execute(
                f"""
                update memory_rls_shadow.memory_item
                set content = 'synthetic-a-changed', content_sha256 = %s, expires_at = NULL,
                    version = version + 1, updated_at = now(), updated_by = %s
                where id = %s and version = %s and status in ('active', 'archived')
                returning {COLUMNS}
                """,
                (digest("synthetic-a-changed"), ACTOR_A, ROW_A, 1),
            ).fetchone()
            wrong_version = app.execute(
                """
                update memory_rls_shadow.memory_item
                set content = 'nope', content_sha256 = %s, version = version + 1,
                    updated_at = now(), updated_by = %s
                where id = %s and version = 9 and status in ('active', 'archived')
                """,
                (digest("nope"), ACTOR_A, ROW_A),
            ).rowcount
            other_user = app.execute(
                """
                update memory_rls_shadow.memory_item
                set content = 'nope', content_sha256 = %s, version = version + 1,
                    updated_at = now(), updated_by = %s
                where id = %s and version = 1
                """,
                (digest("nope"), ACTOR_A, ROW_OTHER),
            ).rowcount
        app.commit()
        superuser.execute("ALTER TABLE memory_rls_shadow.memory_item DISABLE TRIGGER memory_change_guard")
        superuser.execute(
            """
            UPDATE memory_rls_shadow.memory_item
            SET content = 'synthetic-a', content_sha256 = %s, version = 1, updated_by = NULL
            WHERE id = %s
            """,
            (digest("synthetic-a"), ROW_A),
        )
        superuser.execute("ALTER TABLE memory_rls_shadow.memory_item ENABLE TRIGGER memory_change_guard")
        record(
            results, "update-owner-version-and-tenant-bound",
            changed is not None and changed[5] == "synthetic-a-changed" and changed[16] == 2
            and wrong_version == 0 and other_user == 0,
            {"version": None if changed is None else changed[16], "wrong_version": wrong_version, "other_user": other_user},
        )

        archived = issue(
            authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
            action="memory_archive", scope=None, read=False, write=False, memory_id=ROW_ARCHIVE, version=1,
        )
        with app.transaction():
            app.execute("SELECT auth_shadow.consume_grant(%s)", (archived["grant_id"],))
            content_change = error_state(
                app,
                """
                update memory_rls_shadow.memory_item
                set content = 'archived-edit', status = 'archived', version = version + 1,
                    updated_at = now(), updated_by = %s
                where id = %s and version = 1 and status = 'active'
                """,
                (ACTOR_A, ROW_ARCHIVE),
            )
            archive_row = app.execute(
                f"""
                update memory_rls_shadow.memory_item
                set status = 'archived', version = version + 1, updated_at = now(), updated_by = %s
                where id = %s and version = 1 and status = 'active'
                returning {COLUMNS}
                """,
                (ACTOR_A, ROW_ARCHIVE),
            ).fetchone()
        app.commit()
        record(
            results, "archive-status-only",
            content_change == "42501" and archive_row is not None and archive_row[5] == "synthetic-archive" and archive_row[9] == "archived",
            {"content_change": content_change, "status": None if archive_row is None else archive_row[9]},
        )

        deleted = issue(
            authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
            action="memory_delete", scope=None, read=False, write=False, memory_id=ROW_DELETE, version=1,
        )
        with app.transaction():
            app.execute("SELECT auth_shadow.consume_grant(%s)", (deleted["grant_id"],))
            delete_row = app.execute(
                f"""
                update memory_rls_shadow.memory_item
                set status = 'deleted', deleted_at = now(), content = '', metadata = '{{}}'::jsonb,
                    version = version + 1, updated_at = now(), updated_by = %s
                where id = %s and version = 1 and status <> 'deleted'
                returning {COLUMNS}
                """,
                (ACTOR_A, ROW_DELETE),
            ).fetchone()
            other_delete = app.execute(
                """
                update memory_rls_shadow.memory_item
                set status = 'deleted', deleted_at = now(), content = '', metadata = '{}'::jsonb,
                    version = version + 1, updated_at = now(), updated_by = %s
                where id = %s
                """,
                (ACTOR_A, ROW_A),
            ).rowcount
            sql_delete = error_state(app, "DELETE FROM memory_rls_shadow.memory_item WHERE id = %s", (ROW_A,))
        app.commit()
        record(
            results, "delete-authorized-row-only",
            delete_row is not None and delete_row[5] == "" and delete_row[9] == "deleted" and other_delete == 0 and sql_delete == "42501",
            {"other": other_delete, "sql_delete": sql_delete},
        )

        record(
            results, "forge-grant-and-context",
            error_state(app, "INSERT INTO auth_shadow.authorization_grant (grant_id) VALUES (gen_random_uuid())") == "42501"
            and error_state(app, "INSERT INTO auth_shadow.transaction_context (xact_id) VALUES (pg_current_xact_id())") == "42501"
            and error_state(app, "SELECT auth_shadow.consume_grant(%s)", (str(uuid.uuid4()),)) == "28000",
            {},
        )

        later = ["synthetic-a", "synthetic-a-v2", "synthetic-archive", "synthetic-created"]
        replay = issue(
            authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
            action="memory_list_user", scope="user", read=False, write=False,
        )
        app.execute("SELECT auth_shadow.consume_grant(%s)", (replay["grant_id"],))
        before_rows = contents(app)
        app.rollback()
        with app.transaction():
            app.execute("SELECT auth_shadow.consume_grant(%s)", (replay["grant_id"],))
            again = contents(app)
        app.commit()
        with app.transaction():
            empty = contents(app)
        app.rollback()
        record(
            results, "rollback-and-no-context-reuse",
            before_rows == later and again == later and empty == [],
            {"before_rollback": before_rows, "after_reuse": again, "next_transaction": empty},
        )

        pooled = issue(
            authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
            action="memory_list_user", scope="user", read=False, write=False,
        )
        pool = ConnectionPool(
            psycopg.conninfo.make_conninfo(
                host=env.get("POSTGRES_HOST", "127.0.0.1"),
                port=int(env.get("POSTGRES_PORT", "5432")),
                dbname=env["POSTGRES_DB"],
                user="agent_auth_shadow_app",
                password=passwords["agent_auth_shadow_app"],
            ),
            min_size=1, max_size=1, open=True, kwargs={"autocommit": False},
        )
        try:
            with pool.connection() as first:
                first.execute("SELECT auth_shadow.consume_grant(%s)", (pooled["grant_id"],))
                first_rows = contents(first)
                first_pid = first.execute("SELECT pg_backend_pid()").fetchone()[0]
            with pool.connection() as second:
                second_rows = contents(second)
                second.rollback()
                second_pid = second.execute("SELECT pg_backend_pid()").fetchone()[0]
        finally:
            pool.close()
        record(results, "pool-reuse", first_rows == later and second_rows == [] and first_pid == second_pid, {
            "pid": [first_pid, second_pid], "second": second_rows,
        })

        no_write = issue(
            authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
            action="memory_create_tenant", scope="tenant", read=True, write=False,
        )
        with_write = issue(
            authorizer, request_id=str(uuid.uuid4()), tenant_id=TENANT_A, actor_id=ACTOR_A,
            action="memory_create_tenant", scope="tenant", read=True, write=True,
        )
        with app.transaction():
            app.execute("SELECT auth_shadow.consume_grant(%s)", (with_write["grant_id"],))
            tenant_insert = service_insert(app, scope="tenant", content="synthetic-tenant-new", user_id=None, actor=ACTOR_A)
        app.commit()
        record(
            results, "tenant-write",
            no_write.get("sqlstate") == "22023" and tenant_insert.get("content") == "synthetic-tenant-new",
            {"without_write": no_write.get("sqlstate"), "inserted": tenant_insert.get("content")},
        )
    finally:
        authorizer.close()
        app.close()


def service_insert(connection: psycopg.Connection, *, scope: str, content: str, user_id: str | None, actor: str) -> dict[str, object]:
    try:
        with connection.transaction():
            row = connection.execute(
            f"""
            insert into memory_rls_shadow.memory_item (
                tenant_id, user_id, scope, memory_type, content, source,
                source_conversation_id, confidence, status, created_by,
                version, metadata, content_sha256, expires_at
            ) values (
                %s, %s, %s, 'preference', %s, 'user_explicit',
                NULL, 1.00, 'active', %s, 1, %s, %s, NULL
            )
            returning {COLUMNS}
            """,
            (TENANT_A, user_id, scope, content, actor, Jsonb({}), digest(content)),
        ).fetchone()
        return {"ok": True, "content": row[5], "status": row[9], "version": row[16]}
    except psycopg.Error as exc:
        return {"ok": False, "sqlstate": exc.sqlstate, "message": exc.diag.message_primary}
