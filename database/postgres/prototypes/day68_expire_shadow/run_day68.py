"""Day68 expire shadow and Spring authorization datasource probe.

Shadow login passwords stay in process memory and are not written to disk.
"""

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

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
JAVA = Path(r"D:\Program Files\Java\jdk-25.0.4.1+1\bin")
M2 = Path.home() / ".m2" / "repository"
PROBE_SOURCES = [
    ROOT / "backend-java/src/main/java/com/example/enterprise/internal/auth/AuthorizationGrantException.java",
    ROOT / "backend-java/src/main/java/com/example/enterprise/internal/auth/AuthorizationGrantWriter.java",
    ROOT / "backend-java/src/main/java/com/example/enterprise/internal/auth/AuthorizationDataSourceCondition.java",
    ROOT / "backend-java/src/main/java/com/example/enterprise/internal/auth/AuthorizationDataSourceConfig.java",
    ROOT / "backend-java/src/test/java/com/example/enterprise/internal/auth/AuthorizationDataSourceContextProbe.java",
]
JARS = [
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
SYSTEM = "ffffffff-ffff-4fff-8fff-ffffffffff01"
DUE_A = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee21"
DUE_A2 = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee22"
DUE_SHARED = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee23"
FRESH = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee24"
DUE_B = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee25"
RACE = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee26"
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
    length = len(script)
    while index < length:
        if script.startswith("--", index):
            newline = script.find("\n", index)
            index = length if newline < 0 else newline + 1
            continue
        char = script[index]
        if char == "'":
            buf.append(char)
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
        if char == "$":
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
            preview = " ".join(statement.split())[:180]
            raise RuntimeError(f"{path.name} statement {number} failed: {exc.sqlstate} {preview}") from exc


def redact(text: str, hidden: list[str]) -> str:
    cleaned = text
    for secret in hidden:
        if secret:
            cleaned = cleaned.replace(secret, "***")
    return cleaned


def snapshot(connection: psycopg.Connection) -> dict[str, object]:
    counts: dict[str, int | None] = {}
    for table in TABLES:
        present = connection.execute("SELECT to_regclass(%s)", (table,)).fetchone()
        counts[table] = None if present is None or present[0] is None else connection.execute(
            f"SELECT count(*) FROM {table}"
        ).fetchone()[0]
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
        """
        SELECT rolname, rolsuper, rolbypassrls, rolcreaterole
        FROM pg_roles WHERE rolname = ANY(%s) ORDER BY 1
        """,
        (list(PRODUCTION_ROLES),),
    ).fetchall()]
    return {"counts": counts, "policies": policies, "rls": rls, "production_roles": roles}


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def record(results: list[dict[str, object]], test_id: str, passed: bool, detail: object) -> None:
    results.append({"id": test_id, "passed": passed, "detail": detail})


def connect(env: dict[str, str], user: str, password: str) -> psycopg.Connection:
    return psycopg.connect(
        host=env.get("POSTGRES_HOST", "127.0.0.1"),
        port=int(env.get("POSTGRES_PORT", "5432")),
        dbname=env["POSTGRES_DB"],
        user=user,
        password=password,
        connect_timeout=5,
    )


def issue(connection: psycopg.Connection, request_id: str, tenant: str, actor: str, batch: int) -> dict[str, object]:
    try:
        row = connection.execute(
            """
            SELECT grant_id::text, outcome
            FROM expire_rls_shadow.issue_expire_grant(
                %s, %s, %s, %s, %s, pg_catalog.clock_timestamp() + interval '2 minutes'
            )
            """,
            (str(uuid.uuid4()), request_id, tenant, actor, batch),
        ).fetchone()
        connection.commit()
        return {"ok": True, "grant_id": row[0], "outcome": row[1]}
    except psycopg.Error as exc:
        connection.rollback()
        return {"ok": False, "sqlstate": exc.sqlstate}


def error_state(connection: psycopg.Connection, statement: str, params: tuple[object, ...] = ()) -> str | None:
    try:
        with connection.transaction():
            connection.execute(statement, params)
        return None
    except psycopg.Error as exc:
        return exc.sqlstate


def seed(connection: psycopg.Connection) -> None:
    rows = [
        (DUE_A, TENANT_A, ACTOR_A, "user", "due-a", True),
        (DUE_A2, TENANT_A, ACTOR_A2, "user", "due-a2", True),
        (DUE_SHARED, TENANT_A, None, "tenant", "due-shared", True),
        (FRESH, TENANT_A, ACTOR_A, "user", "fresh-a", False),
        (DUE_B, TENANT_B, ACTOR_A, "user", "due-b", True),
    ]
    for row_id, tenant, user, scope, content, due in rows:
        expires = (
            "pg_catalog.clock_timestamp() - interval '2 minutes'"
            if due else "pg_catalog.clock_timestamp() + interval '1 day'"
        )
        connection.execute(
            f"""
            INSERT INTO expire_rls_shadow.memory_item (
                id, tenant_id, user_id, scope, memory_type, content, source,
                confidence, status, created_by, version, metadata, content_sha256, expires_at
            ) VALUES (
                %s, %s, %s, %s, 'preference', %s, 'user_explicit',
                1.00, 'active', %s, 1, '{{}}'::jsonb, %s, {expires}
            )
            """,
            (row_id, tenant, user, scope, content, user or ACTOR_A, digest(content)),
        )


def expire_sql(limit: int) -> str:
    return f"""
        WITH due AS (
            SELECT id FROM expire_rls_shadow.memory_item
            WHERE status = 'active' AND expires_at IS NOT NULL AND expires_at <= pg_catalog.clock_timestamp()
            ORDER BY id
            LIMIT {limit}
            FOR UPDATE
        )
        UPDATE expire_rls_shadow.memory_item AS item
        SET status = 'expired', version = item.version + 1, updated_at = pg_catalog.clock_timestamp(), updated_by = %s
        FROM due
        WHERE item.id = due.id
        RETURNING item.id::text, item.content, item.content_sha256
    """


def audit(connection: psycopg.Connection, rows: list[tuple[object, ...]], request_id: str) -> None:
    for memory_id, _content, content_sha in rows:
        connection.execute(
            """
            INSERT INTO expire_rls_shadow.memory_audit (
                memory_id, tenant_id, actor_id, action, request_id, content_sha256
            ) VALUES (%s, %s, %s, 'expire', %s, %s)
            """,
            (memory_id, TENANT_A, SYSTEM, request_id, content_sha),
        )


def run_expire(env: dict[str, str], passwords: dict[str, str], superuser: psycopg.Connection, results: list[dict[str, object]]) -> None:
    authorizer = connect(env, "agent_auth_shadow_authorizer", passwords["agent_auth_shadow_authorizer"])
    app = connect(env, "agent_auth_shadow_app", passwords["agent_auth_shadow_app"])
    try:
        rejected = issue(authorizer, "day68-user-actor", TENANT_A, ACTOR_A, 10)
        record(results, "user-actor-rejected", rejected.get("sqlstate") == "22023", rejected)
        created = issue(authorizer, "day68-expire", TENANT_A, SYSTEM, 2)
        reused = issue(authorizer, "day68-expire", TENANT_A, SYSTEM, 2)
        conflict = issue(authorizer, "day68-expire", TENANT_A, SYSTEM, 3)
        record(
            results, "issue-reuse-and-conflict",
            created.get("outcome") == "issued" and reused.get("outcome") == "reused"
            and created.get("grant_id") == reused.get("grant_id") and conflict.get("sqlstate") == "23505",
            {"created": created.get("outcome"), "reused": reused.get("outcome"), "conflict": conflict.get("sqlstate")},
        )
        app.execute("SELECT expire_rls_shadow.consume_expire_grant(%s)", (created["grant_id"],))
        app.rollback()
        restored = issue(authorizer, "day68-expire", TENANT_A, SYSTEM, 2)
        record(results, "rollback-restores-grant", restored.get("outcome") == "reused", restored)
        record(
            results, "privilege-boundary",
            error_state(app, "SELECT expire_rls_shadow.issue_expire_grant(gen_random_uuid(), 'day68-app', %s, %s, 1, pg_catalog.clock_timestamp() + interval '1 minute')", (TENANT_A, SYSTEM)) == "42501"
            and error_state(authorizer, "SELECT count(*) FROM expire_rls_shadow.authorization_grant") == "42501"
            and error_state(authorizer, "SELECT expire_rls_shadow.consume_expire_grant(gen_random_uuid())") == "42501"
            and error_state(authorizer, "INSERT INTO expire_rls_shadow.authorization_grant (grant_id, request_id, tenant_id, actor_id, batch_limit, expires_at) VALUES (gen_random_uuid(), 'day68-raw', %s, %s, 1, pg_catalog.clock_timestamp() + interval '1 minute')", (TENANT_A, SYSTEM)) == "42501",
            {},
        )
        write_flag = superuser.execute(
            "SELECT bool_and(allow_tenant_write = false) FROM expire_rls_shadow.authorization_grant"
        ).fetchone()[0]
        record(results, "write-flag-generated-false", write_flag is True, {"allow_tenant_write": False})

        limited = issue(authorizer, "day68-batch", TENANT_A, SYSTEM, 2)
        with app.transaction():
            app.execute("SELECT expire_rls_shadow.consume_expire_grant(%s)", (limited["grant_id"],))
            first = app.execute(expire_sql(2), (SYSTEM,)).fetchall()
            audit(app, first, "day68-batch")
            overflow = error_state(app, expire_sql(2), (SYSTEM,))
        app.commit()
        record(
            results, "batch-limit",
            [row[1] for row in first] == ["due-a", "due-a2"] and overflow == "42501",
            {"rows": [row[1] for row in first], "overflow": overflow},
        )

        rest = issue(authorizer, "day68-rest", TENANT_A, SYSTEM, 100)
        with app.transaction():
            app.execute("SELECT expire_rls_shadow.consume_expire_grant(%s)", (rest["grant_id"],))
            app.execute("SELECT set_config('app.tenant_id', %s, true)", (TENANT_B,))
            app.execute("SELECT set_config('app.actor_id', %s, true)", (ACTOR_A,))
            app.execute("SELECT set_config('app.tenant_memory_read', 'on', true)")
            app.execute("SELECT set_config('app.tenant_memory_write', 'on', true)")
            changed = app.execute(expire_sql(100), (SYSTEM,)).fetchall()
            audit(app, changed, "day68-rest")
            forged = error_state(
                app,
                """
                INSERT INTO expire_rls_shadow.memory_audit (
                    memory_id, tenant_id, actor_id, action, request_id, content_sha256
                ) VALUES (%s, %s, %s, 'expire', 'day68-forged', %s)
                """,
                (DUE_SHARED, TENANT_A, ACTOR_A, digest("due-shared")),
            )
            content_change = error_state(
                app,
                """
                UPDATE expire_rls_shadow.memory_item
                SET content = 'edited', status = 'expired', version = version + 1, updated_by = %s
                WHERE id = %s
                """,
                (SYSTEM, FRESH),
            )
        app.commit()
        statuses = dict(superuser.execute(
            "SELECT content, status FROM expire_rls_shadow.memory_item ORDER BY content"
        ).fetchall())
        record(
            results, "expire-due-tenant-and-guc",
            [row[1] for row in changed] == ["due-shared"]
            and statuses["due-shared"] == "expired"
            and statuses["fresh-a"] == "active"
            and statuses["due-b"] == "active"
            and statuses["due-a"] == "expired"
            and forged == "42501"
            and content_change == "42501",
            {"changed": [row[1] for row in changed], "statuses": statuses, "forged_audit": forged, "content_change": content_change},
        )
        actors = superuser.execute(
            "SELECT count(*) FILTER (WHERE actor_id = %s), count(*) FILTER (WHERE actor_id <> %s) FROM expire_rls_shadow.memory_audit",
            (SYSTEM, SYSTEM),
        ).fetchone()
        record(results, "audit-system-actor", actors[0] == 3 and actors[1] == 0, {"system": actors[0], "other": actors[1]})
        record(
            results, "audit-append-only",
            error_state(app, "UPDATE expire_rls_shadow.memory_audit SET action = 'delete'") == "42501"
            and error_state(app, "DELETE FROM expire_rls_shadow.memory_audit") == "42501",
            {},
        )
        again = issue(authorizer, "day68-repeat", TENANT_A, SYSTEM, 100)
        with app.transaction():
            app.execute("SELECT expire_rls_shadow.consume_expire_grant(%s)", (again["grant_id"],))
            repeated = app.execute(expire_sql(100), (SYSTEM,)).fetchall()
        app.commit()
        record(results, "repeat-is-idempotent", repeated == [], {"rows": len(repeated)})
        consumed = issue(authorizer, "day68-batch", TENANT_A, SYSTEM, 2)
        record(results, "reissue-after-consume", consumed.get("outcome") == "consumed" and consumed.get("grant_id") == limited.get("grant_id"), consumed)
        superuser.execute(
            """
            INSERT INTO expire_rls_shadow.memory_item (
                id, tenant_id, user_id, scope, memory_type, content, source,
                confidence, status, created_by, version, metadata, content_sha256, expires_at
            ) VALUES (
                %s, %s, %s, 'user', 'preference', 'due-race', 'user_explicit',
                1.00, 'active', %s, 1, '{}'::jsonb, %s, pg_catalog.clock_timestamp() - interval '2 minutes'
            )
            """,
            (RACE, TENANT_A, ACTOR_A, ACTOR_A, digest("due-race")),
        )

        left = issue(authorizer, "day68-race-a", TENANT_A, SYSTEM, 100)
        right = issue(authorizer, "day68-race-b", TENANT_A, SYSTEM, 100)
        boxes: list[dict[str, object]] = [{}, {}]
        threads = [
            threading.Thread(target=race_expire, args=(env, passwords["agent_auth_shadow_app"], left["grant_id"], boxes, 0)),
            threading.Thread(target=race_expire, args=(env, passwords["agent_auth_shadow_app"], right["grant_id"], boxes, 1)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        race_status = superuser.execute(
            "SELECT status FROM expire_rls_shadow.memory_item WHERE id = %s", (RACE,)
        ).fetchone()[0]
        race_audits = superuser.execute(
            "SELECT count(*) FROM expire_rls_shadow.memory_audit WHERE memory_id = %s", (RACE,)
        ).fetchone()[0]
        other_tenant = superuser.execute(
            "SELECT status FROM expire_rls_shadow.memory_item WHERE id = %s", (DUE_B,)
        ).fetchone()[0]
        record(
            results, "concurrent-expire",
            race_status == "expired" and race_audits == 1 and other_tenant == "active"
            and sum(int(box.get("rows", 0)) for box in boxes) == 1,
            {"workers": boxes, "audits": race_audits, "other_tenant": other_tenant},
        )
        with app.transaction():
            unauthorized = app.execute(
                """
                UPDATE expire_rls_shadow.memory_item
                SET status = 'expired', version = version + 1, updated_by = %s
                WHERE id = %s
                """,
                (SYSTEM, FRESH),
            ).rowcount
        app.rollback()
        fresh_status = superuser.execute(
            "SELECT status FROM expire_rls_shadow.memory_item WHERE id = %s", (FRESH,)
        ).fetchone()[0]
        forged_context = error_state(
            app,
            "INSERT INTO expire_rls_shadow.transaction_context (xact_id) VALUES (pg_catalog.pg_current_xact_id())",
        )
        record(
            results, "unauthenticated-update-fails",
            unauthorized == 0 and fresh_status == "active" and forged_context == "42501",
            {"updated": unauthorized, "fresh": fresh_status, "forged_context": forged_context},
        )
    finally:
        authorizer.close()
        app.close()


def race_expire(env: dict[str, str], password: str, grant_id: str, boxes: list[dict[str, object]], index: int) -> None:
    connection = connect(env, "agent_auth_shadow_app", password)
    try:
        connection.execute("SET lock_timeout = '3s'")
        connection.execute("SELECT expire_rls_shadow.consume_expire_grant(%s)", (grant_id,))
        rows = connection.execute(
            """
            UPDATE expire_rls_shadow.memory_item
            SET status = 'expired', version = version + 1, updated_at = pg_catalog.clock_timestamp(), updated_by = %s
            WHERE id = %s AND status = 'active' AND expires_at <= pg_catalog.clock_timestamp()
            RETURNING id::text, content, content_sha256
            """,
            (SYSTEM, RACE),
        ).fetchall()
        audit(connection, rows, "day68-race")
        connection.commit()
        boxes[index] = {"ok": True, "rows": len(rows)}
    except psycopg.Error as exc:
        connection.rollback()
        boxes[index] = {"ok": False, "sqlstate": exc.sqlstate, "rows": 0}
    finally:
        connection.close()


def run_spring(env: dict[str, str], password: str, hidden: list[str]) -> dict[str, object]:
    missing = [name for name in JARS if not (M2 / name).is_file()]
    if missing or not (JAVA / "javac.exe").is_file():
        return {"executed": False, "reason": "maven and spring test classpath are incomplete", "missing": missing[:8]}
    output = Path(tempfile.mkdtemp(prefix="day68-spring-"))
    classpath = os.pathsep.join(str(M2 / name) for name in JARS)
    compiled = subprocess.run(
        [str(JAVA / "javac.exe"), "--release", "25", "-encoding", "UTF-8", "-cp", classpath, "-d", str(output), *[str(path) for path in PROBE_SOURCES]],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )
    if compiled.returncode != 0:
        return {"executed": False, "reason": "javac failed", "compiler": redact(compiled.stdout + compiled.stderr, hidden)[:800]}
    process_env = os.environ.copy()
    process_env.update({
        "ENTERPRISE_AUTH_DB_URL": (
            f"jdbc:postgresql://{env.get('POSTGRES_HOST', '127.0.0.1')}:"
            f"{env.get('POSTGRES_PORT', '5432')}/{env['POSTGRES_DB']}"
        ),
        "ENTERPRISE_AUTH_DB_PASSWORD": password,
    })
    process = subprocess.run(
        [str(JAVA / "java.exe"), "-cp", str(output) + os.pathsep + classpath, "com.example.enterprise.internal.auth.AuthorizationDataSourceContextProbe"],
        env=process_env, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=90,
    )
    parsed: dict[str, object] = {"cases": []}
    start = process.stdout.find("{")
    if start >= 0:
        try:
            parsed = json.loads(process.stdout[start:])
        except json.JSONDecodeError:
            parsed = {"cases": [], "parse_error": True}
    return {
        "executed": True,
        "launcher": "ApplicationContextRunner",
        "maven_test": False,
        "exit_code": process.returncode,
        "stderr": redact(process.stderr, hidden)[:800],
        "cases": parsed.get("cases", []),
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
        host=env.get("POSTGRES_HOST", "127.0.0.1"),
        port=int(env.get("POSTGRES_PORT", "5432")),
        dbname=env["POSTGRES_DB"],
        user=env["POSTGRES_USER"],
        password=env["POSTGRES_PASSWORD"],
        connect_timeout=5,
        autocommit=True,
    )
    results: list[dict[str, object]] = []
    spring: dict[str, object] = {"executed": False}
    exit_code = 1
    try:
        before = snapshot(superuser)
        schemas = superuser.execute(
            """
            SELECT to_regnamespace('auth_shadow') IS NOT NULL,
                   to_regnamespace('auth_proto') IS NOT NULL,
                   to_regnamespace('memory_rls_shadow') IS NOT NULL,
                   to_regnamespace('auth') IS NOT NULL
            """
        ).fetchone()
        if not schemas[0]:
            raise RuntimeError("auth_shadow is not installed")
        if schemas[3]:
            raise RuntimeError("formal auth schema exists; Day68 must not continue")
        apply_sql(superuser, HERE / "rollback.sql")
        superuser.execute(
            """
            CREATE ROLE agent_auth_shadow_expire_owner NOLOGIN
            NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS
            """
        )
        for role, password in passwords.items():
            superuser.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(role), sql.Literal(password)))
        apply_sql(superuser, HERE / "setup.sql")
        seed(superuser)
        run_expire(env, passwords, superuser, results)
        spring = run_spring(env, passwords["agent_auth_shadow_authorizer"], hidden)
        superuser.execute(
            """
            DELETE FROM auth_shadow.transaction_context
            WHERE grant_id IN (SELECT grant_id FROM auth_shadow.authorization_request WHERE request_id LIKE 'day68-spring-%')
               OR run_id IN (SELECT run_id FROM auth_shadow.run_authorization WHERE request_id LIKE 'day68-spring-%');
            DELETE FROM auth_shadow.run_authorization WHERE request_id LIKE 'day68-spring-%';
            DELETE FROM auth_shadow.authorization_grant WHERE request_id LIKE 'day68-spring-%';
            DELETE FROM auth_shadow.run_grant WHERE request_id LIKE 'day68-spring-%';
            DELETE FROM auth_shadow.authorization_request WHERE request_id LIKE 'day68-spring-%';
            """
        )
        after = snapshot(superuser)
        failed = [item["id"] for item in results if not item["passed"]]
        spring_cases = spring.get("cases", [])
        spring_failed = [item["id"] for item in spring_cases if isinstance(item, dict) and not item.get("passed")]
        payload = {
            "server_version": superuser.execute("SHOW server_version").fetchone()[0],
            "spring_boot": "3.5.16",
            "jdbc_driver": "org.postgresql:postgresql:42.7.11",
            "jdk": "25.0.4.1",
            "maven_executable": None,
            "formal_auth_schema": False,
            "day65_present": bool(schemas[1]),
            "day67_memory_shadow_present": bool(schemas[2]),
            "redis_contacted": False,
            "business_unchanged": before == after,
            "before": before,
            "after": after,
            "postgres_tests": results,
            "spring": spring,
        }
        (HERE / "last_run_results.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"server_version={payload['server_version']}")
        print(f"postgres_tests={len(results)} failed={len(failed)} business_unchanged={before == after}")
        print(f"spring_executed={spring.get('executed')} spring_exit={spring.get('exit_code')} spring_failed={len(spring_failed)}")
        for item in results:
            print(("PASS " if item["passed"] else "FAIL ") + str(item["id"]))
        exit_code = 0 if not failed and spring.get("exit_code") == 0 and not spring_failed and before == after else 1
    except Exception as exc:
        print("ERROR " + redact(str(exc), hidden))
        (HERE / "last_run_results.json").write_text(
            json.dumps({"error": redact(str(exc), hidden), "postgres_tests": results, "spring": spring}, indent=2),
            encoding="utf-8",
        )
        exit_code = 1
    finally:
        superuser.close()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
