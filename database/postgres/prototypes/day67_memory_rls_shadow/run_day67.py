"""Day67 JDBC probe and memory RLS replay.

Resets only the Day66 shadow login passwords in memory, then starts a real
Java process. Passwords are not written to disk or to the result file.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
JAVA = Path(r"D:\Program Files\Java\jdk-25.0.4.1+1\bin")
JDBC = Path(r"C:\Users\kongmo\.m2\repository\org\postgresql\postgresql\42.7.11\postgresql-42.7.11.jar")
PROBE_SOURCES = [
    ROOT / "backend-java/src/main/java/com/example/enterprise/internal/auth/AuthorizationGrantWriter.java",
    ROOT / "backend-java/src/test/java/com/example/enterprise/internal/auth/AuthorizationGrantJdbcProbe.java",
]
TENANT_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"
TENANT_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2"
ACTOR_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11"
ACTOR_A2 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa12"
ACTOR_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbb21"
ROW_A = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee01"
ROW_OTHER = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee03"
ROW_SHARED = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee04"
ROW_DELETE = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee05"
ROW_ARCHIVE = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee06"
PERSONAL = ["synthetic-a", "synthetic-a-v2", "synthetic-archive", "synthetic-delete"]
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
COLUMNS = """
    id, tenant_id, user_id, scope, memory_type, content, source,
    source_conversation_id, confidence, status, created_at, updated_at,
    expires_at, deleted_at, created_by, updated_by, version, content_sha256
"""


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


def redact(text: str, hidden: list[str]) -> str:
    cleaned = text
    for secret in hidden:
        if secret:
            cleaned = cleaned.replace(secret, "***")
    return cleaned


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
    rls = [
        list(row)
        for row in connection.execute(
            """
            SELECT relation.relname, relation.relrowsecurity, relation.relforcerowsecurity
            FROM pg_class AS relation
            JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
            WHERE namespace.nspname = 'agent'
              AND relation.relname IN ('memory_item', 'memory_audit', 'checkpoints', 'knowledge_document')
            ORDER BY 1
            """
        ).fetchall()
    ]
    roles = [
        list(row)
        for row in connection.execute(
            """
            SELECT rolname, rolsuper, rolbypassrls, rolcreaterole
            FROM pg_roles WHERE rolname = ANY(%s) ORDER BY 1
            """,
            (list(PRODUCTION_ROLES),),
        ).fetchall()
    ]
    return {"counts": counts, "policies": policies, "rls": rls, "production_roles": roles}


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def record(results: list[dict[str, object]], test_id: str, passed: bool, detail: object) -> None:
    results.append({"id": test_id, "passed": passed, "detail": detail})


def seed(connection: psycopg.Connection) -> None:
    rows = [
        (ROW_A, TENANT_A, ACTOR_A, "user", "synthetic-a", 1),
        ("eeeeeeee-eeee-4eee-8eee-eeeeeeeeee02", TENANT_A, ACTOR_A, "user", "synthetic-a-v2", 2),
        (ROW_OTHER, TENANT_A, ACTOR_A2, "user", "synthetic-other", 1),
        (ROW_SHARED, TENANT_A, None, "tenant", "synthetic-shared", 1),
        (ROW_DELETE, TENANT_A, ACTOR_A, "user", "synthetic-delete", 1),
        (ROW_ARCHIVE, TENANT_A, ACTOR_A, "user", "synthetic-archive", 1),
        ("eeeeeeee-eeee-4eee-8eee-eeeeeeeeee07", TENANT_B, ACTOR_B, "user", "synthetic-b", 1),
    ]
    for row_id, tenant, user, scope, content, version in rows:
        connection.execute(
            """
            INSERT INTO memory_rls_shadow.memory_item (
                id, tenant_id, user_id, scope, memory_type, content, source,
                confidence, status, created_by, version, metadata, content_sha256
            ) VALUES (
                %s, %s, %s, %s, 'preference', %s, 'user_explicit',
                1.00, 'active', %s, %s, %s, %s
            )
            """,
            (row_id, tenant, user, scope, content, user or ACTOR_A, version, Jsonb({}), digest(content)),
        )


def issue(connection: psycopg.Connection, **fields: object) -> dict[str, object]:
    try:
        row = connection.execute(
            """
            SELECT grant_id::text, outcome
            FROM auth_shadow.issue_memory_grant(
                %s, %s, %s, %s, %s, 'memory', NULL, %s, %s, %s, NULL, %s, %s,
                pg_catalog.clock_timestamp() + interval '2 minutes'
            )
            """,
            (
                str(uuid.uuid4()),
                fields["request_id"],
                fields["tenant_id"],
                fields["actor_id"],
                fields["action"],
                fields.get("scope"),
                fields["read"],
                fields["write"],
                fields.get("memory_id"),
                fields.get("version"),
            ),
        ).fetchone()
        connection.commit()
        return {"ok": True, "grant_id": row[0], "outcome": row[1]}
    except psycopg.Error as exc:
        connection.rollback()
        return {"ok": False, "sqlstate": exc.sqlstate, "message": exc.diag.message_primary}


def contents(connection: psycopg.Connection) -> list[str]:
    return sorted(
        row[0]
        for row in connection.execute(
            "SELECT content FROM memory_rls_shadow.memory_item WHERE status <> 'deleted'"
        ).fetchall()
    )


def error_state(connection: psycopg.Connection, statement: str, params: tuple[object, ...] = ()) -> str | None:
    try:
        with connection.transaction():
            connection.execute(statement, params)
        return None
    except psycopg.Error as exc:
        return exc.sqlstate


def main() -> int:
    env = load_env(find_env())
    hidden = [env.get(name, "") for name in (
        "POSTGRES_PASSWORD", "AGENT_APP_PASSWORD", "AGENT_MIGRATOR_PASSWORD",
        "BUSINESS_APP_PASSWORD", "BUSINESS_MIGRATOR_PASSWORD", "JWT_SECRET", "REDIS_PASSWORD",
    )]
    superuser = psycopg.connect(
        host=env.get("POSTGRES_HOST", "127.0.0.1"),
        port=int(env.get("POSTGRES_PORT", "5432")),
        dbname=env["POSTGRES_DB"],
        user=env["POSTGRES_USER"],
        password=env["POSTGRES_PASSWORD"],
        connect_timeout=5,
        autocommit=True,
    )
    passwords = {
        "agent_auth_shadow_authorizer": secrets.token_urlsafe(24),
        "agent_auth_shadow_app": secrets.token_urlsafe(24),
    }
    hidden.extend(passwords.values())
    results: list[dict[str, object]] = []
    jdbc: dict[str, object] = {"executed": False}
    exit_code = 1
    try:
        before = snapshot(superuser)
        schemas = superuser.execute(
            """
            SELECT to_regnamespace('auth_shadow') IS NOT NULL,
                   to_regnamespace('auth_proto') IS NOT NULL,
                   to_regnamespace('auth') IS NOT NULL
            """
        ).fetchone()
        if not schemas[0]:
            raise RuntimeError("auth_shadow is not installed")
        if schemas[2]:
            raise RuntimeError("formal auth schema exists; Day67 must not continue")
        apply_sql(superuser, HERE / "rollback.sql")
        superuser.execute(
            """
            CREATE ROLE agent_auth_shadow_memory_owner NOLOGIN
            NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS
            """
        )
        apply_sql(superuser, HERE / "setup.sql")
        for role, password in passwords.items():
            superuser.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(role), sql.Literal(password))
            )
        record(results, "structure-matches-production", compare_structure(superuser), {"copied_with": "LIKE INCLUDING ALL"})
        seed(superuser)
        superuser.execute(
            """
            DELETE FROM auth_shadow.transaction_context
            WHERE grant_id IN (
                SELECT grant_id FROM auth_shadow.authorization_request WHERE request_id LIKE 'day67-%'
            )
            OR run_id IN (
                SELECT run_id FROM auth_shadow.run_authorization WHERE request_id LIKE 'day67-%'
            );
            DELETE FROM auth_shadow.run_authorization WHERE request_id LIKE 'day67-%';
            DELETE FROM auth_shadow.authorization_grant WHERE request_id LIKE 'day67-%';
            DELETE FROM auth_shadow.run_grant WHERE request_id LIKE 'day67-%';
            DELETE FROM auth_shadow.authorization_request WHERE request_id LIKE 'day67-%';
            """
        )
        jdbc = run_java(env, passwords, hidden, superuser)
        if jdbc.get("exit_code") == 0:
            from memory_replay import run_rls
            run_rls(env, passwords, superuser, results)
            verify_java_run(superuser, results)
        after = snapshot(superuser)
        failed = [item["id"] for item in results if not item["passed"]]
        jdbc_cases = jdbc.get("cases", [])
        jdbc_failed = [item["id"] for item in jdbc_cases if isinstance(item, dict) and not item.get("passed")]
        payload = {
            "server_version": superuser.execute("SHOW server_version").fetchone()[0],
            "jdbc_driver": "org.postgresql:postgresql:42.7.11",
            "jdk": "25.0.4.1",
            "maven_executable": None,
            "container": "enterprise-agent-postgres-1",
            "volume": "enterprise-agent_postgres-data",
            "formal_auth_schema": False,
            "day65_present": bool(schemas[1]),
            "redis_contacted": False,
            "database_outage_injected": False,
            "business_unchanged": before == after,
            "before": before,
            "after": after,
            "jdbc": jdbc,
            "postgres_tests": results,
        }
        (HERE / "last_run_results.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"server_version={payload['server_version']}")
        print(f"jdbc_exit={jdbc.get('exit_code')} jdbc_failed={len(jdbc_failed)}")
        print(f"postgres_tests={len(results)} failed={len(failed)} business_unchanged={before == after}")
        for item in results:
            print(("PASS " if item["passed"] else "FAIL ") + str(item["id"]))
        exit_code = 0 if jdbc.get("exit_code") == 0 and not failed and not jdbc_failed and before == after else 1
    except Exception as exc:
        print("ERROR " + redact(str(exc), hidden))
        (HERE / "last_run_results.json").write_text(
            json.dumps({"error": redact(str(exc), hidden), "jdbc": jdbc, "postgres_tests": results}, indent=2),
            encoding="utf-8",
        )
        exit_code = 1
    finally:
        superuser.close()
    return exit_code


def compare_structure(connection: psycopg.Connection) -> bool:
    for table in ("memory_item", "memory_audit"):
        if columns(connection, "agent", table) != columns(connection, "memory_rls_shadow", table):
            return False
        if checks(connection, "agent", table) != checks(connection, "memory_rls_shadow", table):
            return False
    return True


def columns(connection: psycopg.Connection, schema: str, table: str) -> list[tuple[object, ...]]:
    return connection.execute(
        """
        SELECT column_name, udt_name, is_nullable, column_default,
               numeric_precision, numeric_scale, character_maximum_length
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s
        ORDER BY ordinal_position
        """,
        (schema, table),
    ).fetchall()


def checks(connection: psycopg.Connection, schema: str, table: str) -> list[str]:
    return [
        row[0]
        for row in connection.execute(
            """
            SELECT pg_get_constraintdef(constraint_row.oid)
            FROM pg_constraint AS constraint_row
            JOIN pg_class AS relation ON relation.oid = constraint_row.conrelid
            JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
            WHERE namespace.nspname = %s AND relation.relname = %s
            ORDER BY 1
            """,
            (schema, table),
        ).fetchall()
    ]


def run_java(
    env: dict[str, str],
    passwords: dict[str, str],
    hidden: list[str],
    superuser: psycopg.Connection,
) -> dict[str, object]:
    if not (JAVA / "javac.exe").is_file() or not JDBC.is_file():
        return {"executed": False, "reason": "jdk or project jdbc jar missing", "cases": []}
    output = HERE / "jdbc-classes"
    output.mkdir(exist_ok=True)
    compiled = subprocess.run(
        [
            str(JAVA / "javac.exe"), "--release", "25", "-encoding", "UTF-8",
            "-cp", str(JDBC), "-d", str(output), *[str(path) for path in PROBE_SOURCES],
        ],
        capture_output=True, text=True, check=False,
    )
    if compiled.returncode != 0:
        return {
            "executed": False,
            "exit_code": compiled.returncode,
            "reason": "javac failed",
            "compiler": redact(compiled.stdout + compiled.stderr, hidden)[:800],
            "cases": [],
        }
    pid_file = Path(tempfile.gettempdir()) / f"day67-jdbc-{uuid.uuid4().hex}.pid"
    process_env = os.environ.copy()
    process_env.update({
        "PGHOST": env.get("POSTGRES_HOST", "127.0.0.1"),
        "PGPORT": env.get("POSTGRES_PORT", "5432"),
        "PGDATABASE": env["POSTGRES_DB"],
        "DAY67_AUTHORIZER_USER": "agent_auth_shadow_authorizer",
        "DAY67_APP_USER": "agent_auth_shadow_app",
        "DAY67_AUTHORIZER_PASSWORD": passwords["agent_auth_shadow_authorizer"],
        "DAY67_APP_PASSWORD": passwords["agent_auth_shadow_app"],
        "DAY67_PID_FILE": str(pid_file),
    })
    process = subprocess.Popen(
        [
            str(JAVA / "java.exe"), "-cp", str(output) + os.pathsep + str(JDBC),
            "com.example.enterprise.internal.auth.AuthorizationGrantJdbcProbe",
        ],
        env=process_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    deadline = time.time() + 40
    interrupted = False
    while time.time() < deadline and process.poll() is None:
        if pid_file.is_file():
            pid_text = pid_file.read_text(encoding="utf-8").strip()
            if pid_text.isdigit():
                row = superuser.execute(
                    "SELECT usename FROM pg_stat_activity WHERE pid = %s",
                    (int(pid_text),),
                ).fetchone()
                if row and row[0] == "agent_auth_shadow_authorizer":
                    superuser.execute("SELECT pg_terminate_backend(%s)", (int(pid_text),))
                    interrupted = True
                    break
        time.sleep(0.1)
    try:
        stdout, stderr = process.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        process.kill()
        stdout, stderr = process.communicate()
    pid_file.unlink(missing_ok=True)
    shutil.rmtree(output, ignore_errors=True)
    parsed: dict[str, object] = {"cases": []}
    start = stdout.find("{")
    if start >= 0:
        try:
            parsed = json.loads(stdout[start:])
        except json.JSONDecodeError:
            parsed = {"cases": [], "parse_error": True}
    return {
        "executed": True,
        "exit_code": process.returncode,
        "session_interrupt_requested": interrupted,
        "stderr": redact(stderr, hidden)[:500],
        "cases": parsed.get("cases", []),
    }


def verify_java_run(superuser: psycopg.Connection, results: list[dict[str, object]]) -> None:
    row = superuser.execute(
        """
        SELECT allow_tenant_write, count(*)
        FROM auth_shadow.run_authorization
        WHERE request_id = 'day67-run'
        GROUP BY allow_tenant_write
        """
    ).fetchone()
    record(
        results, "java-run-write-flag",
        row is not None and row[0] is False and row[1] == 1,
        {"allow_tenant_write": None if row is None else row[0], "runs": None if row is None else row[1]},
    )


if __name__ == "__main__":
    raise SystemExit(main())
