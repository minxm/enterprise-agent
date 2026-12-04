"""Day74 independent shadow drill. Refuses production port 5432 for every write."""

from __future__ import annotations

import json
import secrets
import socket
import subprocess
import threading
import time
import uuid
from pathlib import Path

import psycopg

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
MIGRATIONS = ROOT / "agent-python" / "migrations"
CONTAINER = "enterprise-agent-day74-auth-shadow"
VOLUME = "day74_auth_shadow_data"
PORT = 55490
DB = "day74_auth_shadow"
ADMIN = "day74_admin"
IMAGE = "pgvector/pgvector:0.8.7-pg16"
PRODUCTION_PORT = 5432
PRODUCTION_VOLUME = "enterprise-agent_postgres-data"
PRODUCTION_CONTAINER = "enterprise-agent-postgres-1"
TA = "11111111-1111-4111-8111-111111111111"
TB = "22222222-2222-4222-8222-222222222222"
UA1 = "33333333-3333-4333-8333-333333333331"
UA2 = "33333333-3333-4333-8333-333333333332"
TADM = "33333333-3333-4333-8333-333333333333"
UB1 = "44444444-4444-4444-8444-444444444441"
TBADM = "44444444-4444-4444-8444-444444444442"
A1 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"
A2 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2"
A3 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa3"
A4 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa4"
B1 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1"
B2 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2"
SYSTEM = "ffffffff-ffff-4fff-8fff-ffffffffff01"
SHA = "ab" * 32
LABEL = {A1: "memory-A1", A2: "memory-A2", A3: "memory-A3", A4: "memory-A4", B1: "memory-B1", B2: "memory-B2"}
PRODUCTION_TABLES = (
    "agent.memory_item", "agent.memory_audit", "agent.checkpoints", "agent.checkpoint_blobs",
    "agent.checkpoint_writes", "agent.thread_run", "agent.knowledge_document", "agent.knowledge_chunk",
    "agent.schema_migrations", "business.contract", "business.flyway_schema_history",
)
FORMAL = (
    "agent_auth_owner", "agent_auth_grant_owner", "agent_auth_context_owner",
    "agent_auth_run_owner", "agent_authorizer",
)


class ProbeRollback(Exception):
    pass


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
                    if index + 1 < len(script) and script[index + 1] == "'":
                        buf.append(script[index + 1])
                        index += 2
                        continue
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
                if closing < 0:
                    raise RuntimeError(f"unclosed dollar quote {tag}")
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


def production_snapshot(env: dict[str, str]) -> dict[str, object]:
    connection = psycopg.connect(
        host=env.get("POSTGRES_HOST", "127.0.0.1"), port=int(env.get("POSTGRES_PORT", "5432")),
        dbname=env["POSTGRES_DB"], user=env["POSTGRES_USER"], password=env["POSTGRES_PASSWORD"],
        connect_timeout=5, autocommit=True,
    )
    if int(connection.info.port) != PRODUCTION_PORT or connection.info.dbname != "enterprise":
        connection.close()
        raise RuntimeError("production snapshot target is not enterprise on port 5432")
    connection.execute("SET default_transaction_read_only = on")
    try:
        counts = {}
        for table in PRODUCTION_TABLES:
            present = connection.execute("SELECT to_regclass(%s)", (table,)).fetchone()
            counts[table] = None if present is None or present[0] is None else connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        policies = connection.execute(
            """
            SELECT count(*) FROM pg_policy AS policy
            JOIN pg_class AS relation ON relation.oid = policy.polrelid
            JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
            WHERE namespace.nspname IN ('agent', 'business')
            """
        ).fetchone()[0]
        roles = [row[0] for row in connection.execute(
            "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s) OR rolname = 'agent_authorizer' ORDER BY 1",
            (list(FORMAL),),
        ).fetchall()]
        auth = connection.execute("SELECT to_regnamespace('auth')").fetchone()[0]
        identity = connection.execute("SELECT system_identifier::text FROM pg_control_system()").fetchone()[0]
        return {"system_identifier": identity, "database": "enterprise", "port": 5432, "counts": counts, "policy_count": policies, "formal_roles": roles, "auth": auth}
    finally:
        connection.close()


def choose_port() -> int:
    for port in (55490, 55491, 55492):
        probe = socket.socket()
        probe.settimeout(0.5)
        busy = probe.connect_ex(("127.0.0.1", port)) == 0
        probe.close()
        if not busy:
            return port
    raise RuntimeError("ports 55490-55492 are all in use")


def ensure_shadow(port: int, password: str) -> None:
    if port == PRODUCTION_PORT or DB in {"enterprise", "day71_auth_shadow", "day72_auth_shadow", "day73_auth_migration"}:
        raise RuntimeError("refusing a protected database name")
    existing = subprocess.run(["docker", "ps", "-a", "--filter", f"name=^{CONTAINER}$", "--format", "{{.Names}}"], capture_output=True, text=True, check=True)
    if CONTAINER in existing.stdout.split():
        inspect = subprocess.run(["docker", "inspect", CONTAINER], capture_output=True, text=True, check=True)
        if PRODUCTION_VOLUME in inspect.stdout or PRODUCTION_CONTAINER in inspect.stdout:
            raise RuntimeError("day74 container inspect mentions production")
        subprocess.run(["docker", "rm", "-f", CONTAINER], check=True, capture_output=True)
    volumes = subprocess.run(["docker", "volume", "ls", "--format", "{{.Name}}"], capture_output=True, text=True, check=True).stdout.split()
    if PRODUCTION_VOLUME not in volumes or "day71_auth_shadow_data" not in volumes or "day72_auth_shadow_data" not in volumes:
        raise RuntimeError("an existing shadow or production volume is missing; refusing to continue")
    if VOLUME in volumes:
        subprocess.run(["docker", "volume", "rm", VOLUME], check=True, capture_output=True)
    subprocess.run([
        "docker", "run", "-d", "--name", CONTAINER, "-p", f"127.0.0.1:{port}:5432",
        "-e", f"POSTGRES_USER={ADMIN}", "-e", f"POSTGRES_PASSWORD={password}", "-e", f"POSTGRES_DB={DB}",
        "-v", f"{VOLUME}:/var/lib/postgresql/data", IMAGE,
    ], check=True, capture_output=True)
    inspect = subprocess.run(["docker", "inspect", CONTAINER], capture_output=True, text=True, check=True)
    if VOLUME not in inspect.stdout or PRODUCTION_VOLUME in inspect.stdout:
        raise RuntimeError("day74 volume check failed")


def connect(password: str, *, user: str = ADMIN, autocommit: bool = False, port: int = PORT) -> psycopg.Connection:
    if port == PRODUCTION_PORT:
        raise RuntimeError("refusing production port")
    return psycopg.connect(host="127.0.0.1", port=port, dbname=DB, user=user, password=password, connect_timeout=5, autocommit=autocommit)


def wait_ready(port: int, password: str) -> None:
    for _ in range(60):
        try:
            connection = connect(password, autocommit=True, port=port)
            connection.close()
            return
        except psycopg.Error:
            time.sleep(1)
    raise RuntimeError("day74 database did not become ready")


def psql(port: int, admin_password: str, script: str, variables: dict[str, str] | None = None) -> str:
    local = HERE / "_day74_driver.sql"
    local.write_text(script, encoding="utf-8")
    try:
        subprocess.run(["docker", "exec", CONTAINER, "mkdir", "-p", "/draft"], check=True, capture_output=True)
        subprocess.run(["docker", "cp", str(HERE) + "/.", f"{CONTAINER}:/draft"], check=True, capture_output=True)
        arguments = ["docker", "exec", "-e", f"PGPASSWORD={admin_password}", CONTAINER, "psql", "-U", ADMIN, "-d", DB, "-v", "ON_ERROR_STOP=1"]
        for key, value in (variables or {}).items():
            arguments.extend(["-v", f"{key}={value}"])
        arguments.extend(["-f", "/draft/_day74_driver.sql"])
        completed = subprocess.run(arguments, capture_output=True, text=True)
        message = (completed.stderr or completed.stdout).replace(admin_password, "***")
        for secret in (variables or {}).values():
            message = message.replace(secret, "***")
        if completed.returncode != 0:
            raise RuntimeError(message[-1500:])
        return message[-500:]
    finally:
        local.unlink(missing_ok=True)


def confirm(setting: str, name: str) -> str:
    return f"\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', '{setting}', false);\n\\ir /draft/{name}\n"


def apply_file(connection: psycopg.Connection, path: Path) -> None:
    for number, statement in enumerate(split_sql(path.read_text(encoding="utf-8")), start=1):
        try:
            connection.execute(statement)
        except psycopg.Error as exc:
            raise RuntimeError(f"{path.name} statement {number} failed: {exc.sqlstate} {' '.join(statement.split())[:180]}") from exc


def install_structure(admin: psycopg.Connection, passwords: dict[str, str]) -> None:
    admin.execute("CREATE SCHEMA agent")
    admin.execute("CREATE SCHEMA business")
    admin.execute("CREATE TABLE business.contract (id integer PRIMARY KEY)")
    admin.execute("INSERT INTO business.contract VALUES (1)")
    admin.execute("CREATE SCHEMA auth_proto")
    admin.execute("CREATE TABLE auth_proto.marker (id integer PRIMARY KEY)")
    admin.execute("INSERT INTO auth_proto.marker VALUES (1)")
    admin.execute("CREATE ROLE agent_auth_proto_keep NOLOGIN")
    for role, password in passwords.items():
        admin.execute(psycopg.sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS").format(psycopg.sql.Identifier(role), psycopg.sql.Literal(password)))
        admin.execute(psycopg.sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(psycopg.sql.Identifier(DB), psycopg.sql.Identifier(role)))
    for name in ("004_langgraph_checkpoint.sql", "005_memory.sql", "006_thread_run.sql", "001_knowledge.sql", "007_checkpoint_rls.sql"):
        apply_file(admin, MIGRATIONS / name)
    admin.execute("GRANT USAGE ON SCHEMA agent TO agent_app, agent_migrator")
    admin.execute("GRANT USAGE ON SCHEMA business TO business_app")
    admin.execute("GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA agent TO agent_migrator")
    admin.execute("ALTER SCHEMA agent OWNER TO agent_migrator")


def seed_memory(admin: psycopg.Connection) -> None:
    rows = [
        (A1, TA, UA1, "user", "synthetic-personal-a1", None),
        (A2, TA, UA1, "user", "synthetic-personal-a2", None),
        (A3, TA, UA2, "user", "synthetic-personal-a3", None),
        (A4, TA, None, "tenant", "synthetic-shared-a4", None),
        (B1, TB, UB1, "user", "synthetic-personal-b1", None),
        (B2, TB, None, "tenant", "synthetic-shared-b2", None),
    ]
    for memory_id, tenant, user, scope, content, expires in rows:
        admin.execute(
            """
            INSERT INTO agent.memory_item (
                id, tenant_id, user_id, scope, memory_type, content, source, confidence,
                status, created_by, version, metadata, content_sha256, expires_at
            ) VALUES (%s, %s, %s, %s, 'preference', %s, 'user_explicit', 1.00, 'active', %s, 1, '{}'::jsonb, %s, %s)
            """,
            (memory_id, tenant, user, scope, content, user or TADM, SHA, expires),
        )
    admin.execute(
        """
        INSERT INTO agent.memory_audit (memory_id, tenant_id, actor_id, action, request_id, content_sha256)
        VALUES (%s, %s, %s, 'create', 'synthetic-seed', %s)
        """,
        (A1, TA, UA1, SHA),
    )


def labels(rows: list[tuple[object, ...]]) -> list[str]:
    return sorted(LABEL.get(str(row[0]), str(row[0])) for row in rows)


def sqlstate(connection: psycopg.Connection, statement: str, params: tuple[object, ...] = ()) -> str | None:
    try:
        with connection.transaction():
            connection.execute(statement, params)
        return None
    except psycopg.Error as exc:
        return exc.sqlstate


def issue_memory(connection: psycopg.Connection, request: str, tenant: str, actor: str, action: str, scope: str | None, read: bool, write: bool, memory: str | None = None, version: int | None = None) -> dict[str, object]:
    try:
        row = connection.execute(
            """
            SELECT grant_id::text, outcome FROM auth.issue_memory_grant(
                gen_random_uuid(), %s, %s, %s, %s, 'memory', NULL, %s, %s, %s, NULL, %s, %s,
                pg_catalog.clock_timestamp() + interval '2 minutes')
            """,
            (request, tenant, actor, action, scope, read, write, memory, version),
        ).fetchone()
        return {"ok": True, "grant_id": row[0], "outcome": row[1]}
    except psycopg.Error as exc:
        return {"ok": False, "sqlstate": exc.sqlstate}


def issue_run(connection: psycopg.Connection, request: str, tenant: str, actor: str, thread: str) -> dict[str, object]:
    try:
        row = connection.execute(
            """
            SELECT grant_id::text, outcome FROM auth.issue_run_grant(
                gen_random_uuid(), %s, %s, %s, 'knowledge_qa_stream', %s, true,
                pg_catalog.clock_timestamp() + interval '2 minutes')
            """,
            (request, tenant, actor, thread),
        ).fetchone()
        return {"ok": True, "grant_id": row[0], "outcome": row[1]}
    except psycopg.Error as exc:
        return {"ok": False, "sqlstate": exc.sqlstate}


def issue_expire(connection: psycopg.Connection, request: str, tenant: str, actor: str, batch: int) -> dict[str, object]:
    try:
        row = connection.execute(
            """
            SELECT grant_id::text, outcome FROM auth.issue_expire_grant(
                gen_random_uuid(), %s, %s, %s, %s, pg_catalog.clock_timestamp() + interval '2 minutes')
            """,
            (request, tenant, actor, batch),
        ).fetchone()
        return {"ok": True, "grant_id": row[0], "outcome": row[1]}
    except psycopg.Error as exc:
        return {"ok": False, "sqlstate": exc.sqlstate}


def context_labels(app: psycopg.Connection, grant_id: str, guc: tuple[str, str, str, str] | None = None) -> list[str]:
    seen: list[str] = []
    try:
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (grant_id,))
            if guc is not None:
                tenant, actor, read, write = guc
                app.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
                app.execute("SELECT set_config('app.actor_id', %s, true)", (actor,))
                app.execute("SELECT set_config('app.tenant_memory_read', %s, true)", (read,))
                app.execute("SELECT set_config('app.tenant_memory_write', %s, true)", (write,))
            seen = labels(app.execute("SELECT id::text FROM agent.memory_item").fetchall())
            raise ProbeRollback()
    except ProbeRollback:
        return seen


def guc_labels(app: psycopg.Connection, tenant: str, actor: str, read: str, write: str) -> list[str]:
    seen: list[str] = []
    try:
        with app.transaction():
            app.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
            app.execute("SELECT set_config('app.actor_id', %s, true)", (actor,))
            app.execute("SELECT set_config('app.tenant_memory_read', %s, true)", (read,))
            app.execute("SELECT set_config('app.tenant_memory_write', %s, true)", (write,))
            seen = labels(app.execute("SELECT id::text FROM agent.memory_item").fetchall())
            raise ProbeRollback()
    except ProbeRollback:
        return seen


def record(results: list[dict[str, object]], name: str, passed: bool, detail: object) -> None:
    results.append({"id": name, "passed": bool(passed), "detail": detail})


def main() -> int:
    port = choose_port()
    env = load_env(ROOT / ".env")
    before = production_snapshot(env)
    admin_password = secrets.token_urlsafe(24)
    authorizer_password = secrets.token_urlsafe(24)
    app_passwords = {role: secrets.token_urlsafe(18) for role in ("agent_app", "agent_migrator", "business_app", "business_migrator")}
    hidden = [admin_password, authorizer_password, env.get("POSTGRES_PASSWORD", ""), *app_passwords.values()]
    ensure_shadow(port, admin_password)
    wait_ready(port, admin_password)
    admin = connect(admin_password, autocommit=True, port=port)
    report: dict[str, object] = {"port": port}
    error = None
    try:
        identity = admin.execute("SELECT system_identifier::text, current_database() FROM pg_control_system(), (SELECT current_database()) AS db").fetchone()
        report["shadow"] = {
            "container": CONTAINER, "volume": VOLUME, "host_port": port, "database": identity[1],
            "system_identifier": identity[0], "dialed_port": int(admin.info.port),
        }
        if identity[0] == before["system_identifier"] or identity[1] != DB or int(admin.info.port) != port:
            raise RuntimeError("shadow connection is not isolated")
        install_structure(admin, app_passwords)
        seed_memory(admin)
        report["memory_rows_after_seed"] = admin.execute("SELECT count(*) FROM agent.memory_item").fetchone()[0]
        report["audit_rows_after_seed"] = admin.execute("SELECT count(*) FROM agent.memory_audit").fetchone()[0]
        psql(port, admin_password, confirm("formal-authorization-draft", "001_create_authorization_roles.sql"), {"auth_authorizer_password": authorizer_password, "rotate_authorizer_password": "no"})
        roles_after_001 = admin.execute("SELECT count(*) FROM pg_roles WHERE rolname = ANY(%s)", (list(FORMAL),)).fetchone()[0]
        try:
            psql(port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\nBEGIN;\n\\ir /draft/002_create_auth_schema.sql\n\\ir /draft/003_create_authorization_tables.sql\nDO $fail$ BEGIN RAISE EXCEPTION 'planned phase1 failure'; END $fail$;\nCOMMIT;\n")
            mid_failed = False
        except RuntimeError as exc:
            mid_failed = "planned phase1 failure" in str(exc)
        report["phase1_mid_failure"] = {
            "aborted": mid_failed,
            "roles_remain": roles_after_001 == 5 and admin.execute("SELECT count(*) FROM pg_roles WHERE rolname = ANY(%s)", (list(FORMAL),)).fetchone()[0] == 5,
            "auth_absent": admin.execute("SELECT to_regnamespace('auth')").fetchone()[0] is None,
        }
        psql(port, admin_password, "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\nBEGIN;\n\\ir /draft/002_create_auth_schema.sql\nCOMMIT;\n")
        psql(port, admin_password, confirm("formal-authorization-rollback", "rollback_phase1.sql"))
        report["phase1_partial_002_rollback"] = {
            "auth_absent": admin.execute("SELECT to_regnamespace('auth')").fetchone()[0] is None,
            "formal_roles": admin.execute("SELECT count(*) FROM pg_roles WHERE rolname = ANY(%s)", (list(FORMAL),)).fetchone()[0],
            "prototype_role": admin.execute("SELECT count(*) FROM pg_roles WHERE rolname = 'agent_auth_proto_keep'").fetchone()[0],
            "memory_rows": admin.execute("SELECT count(*) FROM agent.memory_item").fetchone()[0],
        }
        psql(port, admin_password, confirm("formal-authorization-draft", "001_create_authorization_roles.sql"), {"auth_authorizer_password": authorizer_password, "rotate_authorizer_password": "no"})
        psql(port, admin_password, confirm("formal-authorization-draft", "apply_phase1.sql"))
        psql(port, admin_password, confirm("formal-authorization-draft", "010_freeze_issued_grant_scope.sql"))
        authorizer = connect(authorizer_password, user="agent_authorizer", autocommit=True, port=port)
        app = connect(app_passwords["agent_app"], user="agent_app", autocommit=False, port=port)
        migrator = connect(app_passwords["agent_migrator"], user="agent_migrator", autocommit=True, port=port)
        business = connect(app_passwords["business_app"], user="business_app", autocommit=True, port=port)
        catalog = {
            "schema_version": admin.execute("SELECT version FROM auth.schema_version").fetchone()[0],
            "definer_functions": admin.execute("SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'auth' AND p.prosecdef AND p.proconfig::text LIKE '%search_path=pg_catalog%'").fetchone()[0],
            "invoker_freeze": admin.execute("SELECT NOT prosecdef FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'auth' AND proname = 'grant_scope_frozen'").fetchone()[0],
            "public_execute": admin.execute("SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'auth' AND has_function_privilege('public', p.oid, 'EXECUTE')").fetchone()[0],
            "business_usage": admin.execute("SELECT has_schema_privilege('business_app', 'auth', 'USAGE')").fetchone()[0],
            "login_dml": admin.execute("SELECT count(*) FROM information_schema.role_table_grants WHERE table_schema = 'auth' AND grantee IN ('agent_authorizer', 'agent_app', 'agent_migrator', 'business_app') AND privilege_type IN ('INSERT', 'UPDATE', 'DELETE', 'TRUNCATE')").fetchone()[0],
            "authorizer_issue": admin.execute("SELECT has_function_privilege('agent_authorizer', 'auth.issue_memory_grant(uuid,text,uuid,uuid,text,text,uuid,text,bool,bool,text,uuid,integer,timestamptz)', 'EXECUTE') AND NOT has_function_privilege('agent_authorizer', 'auth.consume_grant(uuid)', 'EXECUTE')").fetchone()[0],
            "app_consume": admin.execute("SELECT has_function_privilege('agent_app', 'auth.consume_grant(uuid)', 'EXECUTE') AND has_function_privilege('agent_app', 'auth.attach_run(uuid)', 'EXECUTE') AND NOT has_function_privilege('agent_app', 'auth.issue_memory_grant(uuid,text,uuid,uuid,text,text,uuid,text,bool,bool,text,uuid,integer,timestamptz)', 'EXECUTE')").fetchone()[0],
            "owners_nologin": admin.execute("SELECT count(*) FROM pg_roles WHERE rolname = ANY(%s) AND NOT rolcanlogin AND NOT rolsuper AND NOT rolcreaterole AND NOT rolinherit AND NOT rolbypassrls", (list(FORMAL[:4]),)).fetchone()[0],
        }
        report["phase1_catalog"] = catalog
        lifecycle: list[dict[str, object]] = []
        memory = issue_memory(authorizer, "life-memory", TA, UA1, "memory_list_user", "user", False, False)
        run = issue_run(authorizer, "life-run", TA, UA1, "thread-life")
        expire = issue_expire(authorizer, "life-expire", TA, SYSTEM, 10)
        record(lifecycle, "three-kinds-issued", memory.get("outcome") == "issued" and run.get("outcome") == "issued" and expire.get("outcome") == "issued", {"memory": memory.get("outcome"), "run": run.get("outcome"), "expire": expire.get("outcome")})
        reused = issue_memory(authorizer, "life-memory", TA, UA1, "memory_list_user", "user", False, False)
        record(lifecycle, "same-request-reused", reused.get("outcome") == "reused" and reused.get("grant_id") == memory.get("grant_id"), reused)
        conflict = issue_memory(authorizer, "life-memory", TB, UA1, "memory_list_user", "user", False, False)
        record(lifecycle, "different-claims-conflict", conflict.get("sqlstate") == "23505", conflict)
        record(lifecycle, "cross-kind-unique", issue_run(authorizer, "life-memory", TA, UA1, "thread-x").get("sqlstate") == "23505" and issue_expire(authorizer, "life-run", TA, SYSTEM, 1).get("sqlstate") == "23505", {})
        barrier = threading.Barrier(2)
        slots: list[dict[str, object]] = [{}, {}]

        def racer(index: int) -> None:
            connection = connect(authorizer_password, user="agent_authorizer", autocommit=True, port=port)
            try:
                barrier.wait(5)
                slots[index] = issue_memory(connection, "life-race", TA, UA1, "memory_list_user", "user", False, False)
            finally:
                connection.close()

        threads = [threading.Thread(target=racer, args=(index,)) for index in (0, 1)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(15)
        outcomes = sorted(str(item.get("outcome")) for item in slots)
        record(lifecycle, "concurrent-first-issue", outcomes == ["issued", "reused"] and len({item.get("grant_id") for item in slots}) == 1, {"outcomes": outcomes})
        holder = connect(authorizer_password, user="agent_authorizer", autocommit=False, port=port)
        held = holder.execute(
            """
            SELECT outcome FROM auth.issue_memory_grant(
                gen_random_uuid(), 'life-winner', %s, %s, 'memory_list_user', 'memory', NULL, 'user', false, false, NULL, NULL, NULL,
                pg_catalog.clock_timestamp() + interval '2 minutes')
            """,
            (TA, UA1),
        ).fetchone()[0]
        box: dict[str, object] = {}

        def waiter() -> None:
            connection = connect(authorizer_password, user="agent_authorizer", autocommit=True, port=port)
            try:
                connection.execute("SET lock_timeout = '8s'")
                box["result"] = issue_memory(connection, "life-winner", TA, UA1, "memory_list_user", "user", False, False)
            finally:
                connection.close()

        waiter_thread = threading.Thread(target=waiter)
        waiter_thread.start()
        time.sleep(0.4)
        holder.rollback()
        holder.close()
        waiter_thread.join(12)
        record(lifecycle, "winner-rollback-then-issued", held == "issued" and box.get("result", {}).get("outcome") == "issued", {"waiter": box.get("result", {}).get("outcome")})
        fresh = issue_memory(authorizer, "life-refresh", TA, UA1, "memory_list_user", "user", False, False)
        same = issue_memory(authorizer, "life-refresh", TA, UA1, "memory_list_user", "user", False, False)
        before_expiry = admin.execute("SELECT expires_at FROM auth.authorization_grant WHERE grant_id = %s", (fresh["grant_id"],)).fetchone()[0]
        admin.execute("UPDATE auth.authorization_grant SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE grant_id = %s", (fresh["grant_id"],))
        admin.execute("UPDATE auth.authorization_request SET created_at = pg_catalog.clock_timestamp() - interval '14 minutes' WHERE request_id = 'life-refresh'")
        refreshed = issue_memory(authorizer, "life-refresh", TA, UA1, "memory_list_user", "user", False, False)
        bounded = admin.execute(
            """
            SELECT grant_row.expires_at <= request_row.created_at + interval '15 minutes'
               AND grant_row.expires_at > pg_catalog.clock_timestamp()
            FROM auth.authorization_grant AS grant_row
            JOIN auth.authorization_request AS request_row ON request_row.request_id = grant_row.request_id
            WHERE grant_row.request_id = 'life-refresh'
            """
        ).fetchone()[0]
        record(lifecycle, "refresh-inside-15-minutes", same.get("outcome") == "reused" and same.get("grant_id") == fresh.get("grant_id") and refreshed.get("outcome") == "reused" and refreshed.get("grant_id") == fresh.get("grant_id") and bounded is True, {"same": same.get("outcome"), "refreshed": refreshed.get("outcome"), "before": str(before_expiry)})
        expired = issue_memory(authorizer, "life-terminated", TA, UA1, "memory_list_user", "user", False, False)
        admin.execute("UPDATE auth.authorization_request SET created_at = pg_catalog.clock_timestamp() - interval '16 minutes' WHERE request_id = 'life-terminated'")
        admin.execute("UPDATE auth.authorization_grant SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE request_id = 'life-terminated'")
        terminated = issue_memory(authorizer, "life-terminated", TA, UA1, "memory_list_user", "user", False, False)
        record(lifecycle, "past-15-minutes-terminated", terminated.get("outcome") == "terminated" and terminated.get("grant_id") == expired.get("grant_id") and admin.execute("SELECT status FROM auth.authorization_request WHERE request_id = 'life-terminated'").fetchone()[0] == "terminated", terminated)
        revoke_target = issue_memory(authorizer, "life-revoke", TA, UA1, "memory_list_user", "user", False, False)
        revoked = authorizer.execute("SELECT auth.revoke_unconsumed_grant(%s)", (revoke_target["grant_id"],)).fetchone()[0]
        record(lifecycle, "revoke-unconsumed", revoked is True and admin.execute("SELECT status FROM auth.authorization_request WHERE request_id = 'life-revoke'").fetchone()[0] == "revoked" and sqlstate(app, "SELECT auth.consume_grant(%s)", (revoke_target["grant_id"],)) == "28000", {"revoked": revoked})
        once = issue_memory(authorizer, "life-once", TA, UA1, "memory_list_user", "user", False, False)
        with app.transaction():
            app.execute("SELECT auth.consume_grant(%s)", (once["grant_id"],))
        app.commit()
        record(lifecycle, "committed-consume-is-final", sqlstate(app, "SELECT auth.consume_grant(%s)", (once["grant_id"],)) == "28000" and issue_memory(authorizer, "life-once", TA, UA1, "memory_list_user", "user", False, False).get("outcome") == "consumed", {})
        rolled = issue_memory(authorizer, "life-rollback", TA, UA1, "memory_list_user", "user", False, False)
        try:
            with app.transaction():
                app.execute("SELECT auth.consume_grant(%s)", (rolled["grant_id"],))
                raise ProbeRollback()
        except ProbeRollback:
            pass
        record(lifecycle, "rollback-restores-issued", issue_memory(authorizer, "life-rollback", TA, UA1, "memory_list_user", "user", False, False).get("outcome") == "reused", {})
        run_grant = issue_run(authorizer, "life-attach", TA, UA1, "thread-attach")
        with app.transaction():
            run_id = app.execute("SELECT run_id::text FROM auth.consume_run_grant(%s)", (run_grant["grant_id"],)).fetchone()[0]
        app.commit()
        with app.transaction():
            first = app.execute("SELECT thread_id FROM auth.attach_run(%s)", (run_id,)).fetchone()[0]
            second = app.execute("SELECT thread_id FROM auth.attach_run(%s)", (run_id,)).fetchone()[0]
            contexts = app.execute("SELECT count(*) FROM auth.current_context()").fetchone()[0]
        app.commit()
        other = issue_run(authorizer, "life-attach-other", TA, UA1, "thread-other")
        with app.transaction():
            other_id = app.execute("SELECT run_id::text FROM auth.consume_run_grant(%s)", (other["grant_id"],)).fetchone()[0]
        app.commit()
        with app.transaction():
            app.execute("SELECT auth.attach_run(%s)", (run_id,))
            different = sqlstate(app, "SELECT auth.attach_run(%s)", (other_id,))
        app.rollback()
        authorizer.execute("SELECT auth.revoke_run(%s)", (other_id,))
        record(lifecycle, "attach-idempotent-and-conflict", first == "thread-attach" and second == "thread-attach" and contexts == 1 and different == "55000" and sqlstate(app, "SELECT auth.attach_run(%s)", (other_id,)) == "28000", {"different": different})
        user_expire = issue_expire(authorizer, "life-expire-user", TA, UA1, 10)
        wide_batch = issue_expire(authorizer, "life-expire-wide", TA, SYSTEM, 101)
        record(lifecycle, "expire-actor-and-batch", user_expire.get("sqlstate") == "22023" and wide_batch.get("sqlstate") == "22023" and expire.get("outcome") == "issued", {"user": user_expire.get("sqlstate"), "batch": wide_batch.get("sqlstate")})
        admin.execute("SET ROLE agent_auth_grant_owner")
        kept = admin.execute("SELECT auth.cleanup_expired_grants()").fetchone()[0]
        admin.execute("RESET ROLE")
        still_issued = admin.execute("SELECT status FROM auth.authorization_request WHERE request_id = 'life-memory'").fetchone()[0]
        record(lifecycle, "cleanup-does-not-consume-live-grant", still_issued == "issued" and admin.execute("SELECT count(*) FROM auth.authorization_grant WHERE request_id = 'life-memory'").fetchone()[0] == 1, {"cleaned": kept, "status": still_issued})
        old = issue_memory(authorizer, "life-old", TA, UA1, "memory_list_user", "user", False, False)
        young = issue_memory(authorizer, "life-young", TA, UA1, "memory_list_user", "user", False, False)
        admin.execute("UPDATE auth.authorization_request SET created_at = pg_catalog.clock_timestamp() - interval '31 days' WHERE request_id = 'life-old'")
        admin.execute("UPDATE auth.authorization_request SET created_at = pg_catalog.clock_timestamp() - interval '16 minutes' WHERE request_id = 'life-young'")
        admin.execute("UPDATE auth.authorization_grant SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE request_id IN ('life-old', 'life-young')")
        admin.execute("SET ROLE agent_auth_grant_owner")
        admin.execute("SELECT auth.cleanup_expired_grants()")
        retired_early = admin.execute("SELECT auth.cleanup_retired_requests()").fetchone()[0]
        admin.execute("RESET ROLE")
        young_status = admin.execute("SELECT status FROM auth.authorization_request WHERE request_id = 'life-young'").fetchone()[0]
        young_left = admin.execute("SELECT count(*) FROM auth.authorization_request WHERE request_id = 'life-young'").fetchone()[0]
        old_left = admin.execute("SELECT count(*) FROM auth.authorization_request WHERE request_id = 'life-old'").fetchone()[0]
        admin.execute("UPDATE auth.authorization_request SET created_at = pg_catalog.clock_timestamp() - interval '31 days' WHERE request_id = 'life-young'")
        admin.execute("SET ROLE agent_auth_grant_owner")
        retired_later = admin.execute("SELECT auth.cleanup_retired_requests()").fetchone()[0]
        admin.execute("RESET ROLE")
        young_after = admin.execute("SELECT count(*) FROM auth.authorization_request WHERE request_id = 'life-young'").fetchone()[0]
        record(lifecycle, "retired-ledger-keeps-recent-terminal", young_status == "terminated" and young_left == 1 and old_left == 0 and retired_early == 1 and young_after == 0 and retired_later == 1, {"young": young_status, "young_before_aging": young_left, "old_after_early": old_left, "early": retired_early, "later": retired_later, "young_after": young_after})
        issued_old = issue_memory(authorizer, "life-issued-old", TA, UA1, "memory_list_user", "user", False, False)
        admin.execute("UPDATE auth.authorization_request SET created_at = pg_catalog.clock_timestamp() - interval '31 days' WHERE request_id = 'life-issued-old'")
        admin.execute("SET ROLE agent_auth_grant_owner")
        retired_issued = admin.execute("SELECT auth.cleanup_retired_requests()").fetchone()[0]
        retired_again = admin.execute("SELECT auth.cleanup_retired_requests()").fetchone()[0]
        admin.execute("RESET ROLE")
        record(lifecycle, "retired-keeps-issued-and-is-idempotent", issued_old.get("outcome") == "issued" and retired_issued == 0 and retired_again == 0 and admin.execute("SELECT status FROM auth.authorization_request WHERE request_id = 'life-issued-old'").fetchone()[0] == "issued", {"retired": retired_issued, "again": retired_again})
        open_grant = issue_memory(authorizer, "life-open", TA, UA1, "memory_list_user", "user", False, False)
        holder_app = connect(app_passwords["agent_app"], user="agent_app", autocommit=False, port=port)
        holder_app.execute("SELECT auth.consume_grant(%s)", (open_grant["grant_id"],))
        admin.execute("SET ROLE agent_auth_context_owner")
        removed_open = admin.execute("SELECT auth.cleanup_finished_contexts()").fetchone()[0]
        admin.execute("RESET ROLE")
        visible = holder_app.execute("SELECT count(*) FROM auth.current_context()").fetchone()[0]
        holder_app.rollback()
        holder_app.close()
        record(lifecycle, "cleanup-keeps-open-context", visible == 1, {"removed_other_contexts": removed_open, "holder": visible})
        locked = issue_memory(authorizer, "life-lock-issue", TA, UA1, "memory_list_user", "user", False, False)
        admin.execute("UPDATE auth.authorization_request SET created_at = pg_catalog.clock_timestamp() - interval '16 minutes' WHERE request_id = 'life-lock-issue'")
        locker = connect(admin_password, autocommit=False, port=port)
        locker.execute("SELECT request_id FROM auth.authorization_request WHERE request_id = 'life-lock-issue' FOR UPDATE")
        admin.execute("SET ROLE agent_auth_grant_owner")
        skipped = admin.execute("SELECT auth.cleanup_expired_grants()").fetchone()[0]
        admin.execute("RESET ROLE")
        during = locker.execute("SELECT status FROM auth.authorization_request WHERE request_id = 'life-lock-issue'").fetchone()[0]
        locker.rollback()
        locker.close()
        admin.execute("SET ROLE agent_auth_grant_owner")
        admin.execute("SELECT auth.cleanup_expired_grants()")
        admin.execute("RESET ROLE")
        record(lifecycle, "cleanup-versus-issue", during == "issued" and issue_memory(authorizer, "life-lock-issue", TA, UA1, "memory_list_user", "user", False, False).get("outcome") == "terminated", {"during": during, "skipped": skipped})
        late = issue_memory(authorizer, "life-lock-consume", TA, UA1, "memory_list_user", "user", False, False)
        admin.execute("UPDATE auth.authorization_request SET created_at = pg_catalog.clock_timestamp() - interval '16 minutes' WHERE request_id = 'life-lock-consume'")
        locker = connect(admin_password, autocommit=False, port=port)
        waiter_app = connect(app_passwords["agent_app"], user="agent_app", autocommit=False, port=port)
        locker.execute("SELECT request_id FROM auth.authorization_request WHERE request_id = 'life-lock-consume' FOR UPDATE")
        waiter_app.execute("SET lock_timeout = '1s'")
        waited = sqlstate(waiter_app, "SELECT auth.consume_grant(%s)", (late["grant_id"],))
        locker.rollback()
        locker.close()
        waiter_app.close()
        after_wait = sqlstate(app, "SELECT auth.consume_grant(%s)", (late["grant_id"],))
        during_status = admin.execute("SELECT status FROM auth.authorization_request WHERE request_id = 'life-lock-consume'").fetchone()[0]
        admin.execute("SET ROLE agent_auth_grant_owner")
        admin.execute("SELECT auth.cleanup_expired_grants()")
        admin.execute("RESET ROLE")
        final_status = admin.execute("SELECT status FROM auth.authorization_request WHERE request_id = 'life-lock-consume'").fetchone()[0]
        record(lifecycle, "cleanup-versus-consume", waited == "55P03" and after_wait == "28000" and during_status == "issued" and final_status == "terminated", {"waited": waited, "after": after_wait, "during": during_status, "final": final_status})
        report["lifecycle"] = lifecycle

        psql(
            port,
            admin_password,
            "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\nSELECT pg_catalog.set_config('auth.memory_policy_basis', 'plan-2.3', false);\n\\ir /draft/apply_memory_phase_a.sql\n",
        )
        phase_a: list[dict[str, object]] = []
        guc_a1 = guc_labels(app, TA, UA1, "off", "off")
        guc_a1_read = guc_labels(app, TA, UA1, "on", "off")
        guc_a1_both = guc_labels(app, TA, UA1, "on", "on")
        guc_a2 = guc_labels(app, TA, UA2, "off", "off")
        record(phase_a, "guc-user-a1", guc_a1 == ["memory-A1", "memory-A2"], {"rows": guc_a1})
        record(phase_a, "guc-no-cross-tenant", "memory-B1" not in guc_a1_both and "memory-A4" in guc_a1_read and "memory-B2" not in guc_a1_both, {"read_on": guc_a1_read, "read_and_write_on": guc_a1_both})
        record(phase_a, "guc-user-a2-not-a1", guc_a2 == ["memory-A3"], {"rows": guc_a2})
        get_a1 = issue_memory(authorizer, "row-get-a1", TA, UA1, "memory_get", None, False, False, A1)
        update_a1 = issue_memory(authorizer, "row-update-a1", TA, UA1, "memory_update", None, False, True, A1, 1)
        archive_a1 = issue_memory(authorizer, "row-archive-a1", TA, UA1, "memory_archive", None, False, True, A1, 1)
        delete_a1 = issue_memory(authorizer, "row-delete-a1", TA, UA1, "memory_delete", None, False, True, A1, 1)
        list_user = issue_memory(authorizer, "row-list-user", TA, UA1, "memory_list_user", "user", False, False)
        list_tenant = issue_memory(authorizer, "row-list-tenant", TA, TADM, "memory_list_tenant", "tenant", True, False)
        list_visible = issue_memory(authorizer, "row-list-visible", TA, UA1, "memory_list_visible", None, True, False)
        bad_version = issue_memory(authorizer, "row-bad-version", TA, UA1, "memory_update", None, False, True, A1, 9)
        forged_admin = issue_memory(authorizer, "row-forged-admin", TA, UA1, "memory_list_user", "user", True, True)
        get_rows = context_labels(app, get_a1["grant_id"])
        list_user_rows = context_labels(app, list_user["grant_id"])
        list_tenant_rows = context_labels(app, list_tenant["grant_id"])
        list_visible_rows = context_labels(app, list_visible["grant_id"])
        record(phase_a, "context-get-a1-only", get_rows == ["memory-A1"], {"rows": get_rows})
        record(phase_a, "context-list-user-a1", list_user_rows == ["memory-A1", "memory-A2"], {"rows": list_user_rows})
        record(phase_a, "context-hides-a3-and-b", "memory-A3" not in list_user_rows and "memory-B1" not in list_user_rows, {"rows": list_user_rows})
        record(phase_a, "context-tenant-shared", list_tenant_rows == ["memory-A4"], {"rows": list_tenant_rows})
        record(phase_a, "context-visible-own-and-shared", list_visible_rows == ["memory-A1", "memory-A2", "memory-A4"], {"rows": list_visible_rows})
        record(phase_a, "ordinary-user-cannot-forge-admin", forged_admin.get("sqlstate") == "22023", forged_admin)
        mixed = context_labels(app, get_a1["grant_id"], (TB, UB1, "on", "on"))
        record(phase_a, "forged-guc-does-not-expand-context", mixed == ["memory-A1"], {"rows": mixed})

        def affected(grant_id: str, statement: str, params: tuple[object, ...]) -> int | str:
            try:
                with app.transaction():
                    app.execute("SELECT auth.consume_grant(%s)", (grant_id,))
                    result = app.execute(statement, params)
                    count = result.rowcount
                    raise ProbeRollback()
            except ProbeRollback:
                return count
            except psycopg.Error as exc:
                return exc.sqlstate or "error"

        record(phase_a, "update-a1-cannot-change-a2", affected(update_a1["grant_id"], "UPDATE agent.memory_item SET content = 'changed', version = version + 1, status = 'active', updated_by = %s WHERE id = %s", (UA1, A2)) == 0, {})
        record(phase_a, "archive-a1-cannot-change-a2", affected(archive_a1["grant_id"], "UPDATE agent.memory_item SET status = 'archived', version = version + 1, updated_by = %s WHERE id = %s", (UA1, A2)) == 0, {})
        record(phase_a, "delete-a1-cannot-change-a2", affected(delete_a1["grant_id"], "UPDATE agent.memory_item SET status = 'deleted', content = '', metadata = '{}'::jsonb, deleted_at = now(), version = version + 1, updated_by = %s WHERE id = %s", (UA1, A2)) == 0, {})
        record(phase_a, "version-mismatch-rejects", affected(bad_version["grant_id"], "UPDATE agent.memory_item SET content = 'changed', version = version + 1, updated_by = %s WHERE id = %s", (UA1, A1)) == 0, {})
        stale = issue_memory(authorizer, "row-stale", TA, UA1, "memory_get", None, False, False, A1)
        admin.execute("UPDATE auth.authorization_grant SET expires_at = pg_catalog.clock_timestamp() - interval '1 minute' WHERE grant_id = %s", (stale["grant_id"],))
        record(phase_a, "expired-grant-cannot-read", sqlstate(app, "SELECT auth.consume_grant(%s)", (stale["grant_id"],)) == "28000", {})
        revoked_row = issue_memory(authorizer, "row-revoked", TA, UA1, "memory_get", None, False, False, A1)
        authorizer.execute("SELECT auth.revoke_unconsumed_grant(%s)", (revoked_row["grant_id"],))
        record(phase_a, "revoked-grant-cannot-read", sqlstate(app, "SELECT auth.consume_grant(%s)", (revoked_row["grant_id"],)) == "28000", {})
        wrong = issue_memory(authorizer, "row-wrong-resource", TA, UA1, "memory_get", None, False, False, B1)
        wrong_rows = context_labels(app, wrong["grant_id"])
        record(phase_a, "wrong-resource-binding-sees-nothing", wrong_rows == [], {"rows": wrong_rows})
        try:
            with app.transaction():
                app.execute("SELECT auth.consume_grant(%s)", (get_a1["grant_id"],))
                forged_audit = sqlstate(app, "INSERT INTO agent.memory_audit (memory_id, tenant_id, actor_id, action, request_id, content_sha256) VALUES (%s, %s, %s, 'update', 'forged', %s)", (A1, TA, UA2, SHA))
                raise ProbeRollback()
        except ProbeRollback:
            pass
        record(phase_a, "forged-audit-actor-rejected", forged_audit == "42501", {"sqlstate": forged_audit})
        report["phase_a"] = phase_a
        phase_a_passed = all(item["passed"] for item in phase_a)
        report["phase_a_passed"] = phase_a_passed
        if phase_a_passed:
            phase_b: list[dict[str, object]] = []
            admin.execute("SELECT set_config('auth.migration_confirm', 'formal-authorization-draft', false)")
            phase_b_statement = next(statement for statement in split_sql((HERE / "007_replace_memory_guc_policies.sql").read_text(encoding="utf-8")) if statement.startswith("DO"))
            record(phase_b, "missing-drain-flag", sqlstate(admin, phase_b_statement) == "P0001" and admin.execute("SELECT count(*) FROM pg_policy WHERE polname = 'memory_item_user'").fetchone()[0] == 1, {})
            try:
                with admin.transaction():
                    admin.execute("SELECT set_config('auth.confirm_old_python_drained', 'yes', true)")
                    admin.execute(phase_b_statement)
                    raise ProbeRollback()
            except ProbeRollback:
                pass
            record(phase_b, "transaction-rollback-keeps-guc", admin.execute("SELECT count(*) FROM pg_policy WHERE polname = 'memory_item_user'").fetchone()[0] == 1 and admin.execute("SELECT count(*) FROM pg_policy WHERE polname = 'memory_item_context_restrictive'").fetchone()[0] == 0, {})
            admin.execute("SELECT set_config('auth.confirm_old_python_drained', 'yes', false)")
            admin.execute(phase_b_statement)
            names = [row[0] for row in admin.execute("SELECT polname FROM pg_policy WHERE polname LIKE 'memory_%' ORDER BY 1").fetchall()]
            record(phase_b, "guc-policies-removed", "memory_item_user" not in names and "memory_audit_tenant" not in names, {"names": names})
            record(phase_b, "maintainer-and-context-remain", "memory_item_maintainer" in names and "memory_audit_maintainer" in names and "memory_item_context_select" in names and "memory_item_context_restrictive" in names, {})
            record(phase_b, "guc-only-sees-nothing", guc_labels(app, TA, UA1, "on", "on") == [], {})
            record(phase_b, "context-get-still-a1", context_labels(app, get_a1["grant_id"]) == ["memory-A1"], {})
            record(phase_b, "context-cannot-cross-tenant-or-user", context_labels(app, list_user["grant_id"]) == ["memory-A1", "memory-A2"], {})
            record(phase_b, "version-and-id-still-reject", affected(update_a1["grant_id"], "UPDATE agent.memory_item SET content = 'changed', version = version + 1, updated_by = %s WHERE id = %s", (UA1, A2)) == 0 and affected(bad_version["grant_id"], "UPDATE agent.memory_item SET content = 'changed', version = version + 1, updated_by = %s WHERE id = %s", (UA1, A1)) == 0, {})
            record(phase_b, "migrator-sees-all", migrator.execute("SELECT count(*) FROM agent.memory_item").fetchone()[0] == 6, {})
            audit_before = admin.execute("SELECT count(*), min(actor_id::text) FROM agent.memory_audit").fetchone()
            record(phase_b, "app-cannot-change-audit", sqlstate(app, "UPDATE agent.memory_audit SET action = 'delete'") == "42501", {})
            record(phase_b, "audit-row-unchanged", admin.execute("SELECT count(*), min(actor_id::text) FROM agent.memory_audit").fetchone() == audit_before, {})
            psql(port, admin_password, confirm("restore-guc", "rollback_memory_policies.sql"))
            record(phase_b, "rollback-restores-guc-behavior", guc_labels(app, TA, UA1, "off", "off") == ["memory-A1", "memory-A2"] and admin.execute("SELECT count(*) FROM pg_policy WHERE polname = 'memory_item_context_select'").fetchone()[0] == 0, {})
            record(phase_b, "rollback-keeps-memory-rows", admin.execute("SELECT count(*) FROM agent.memory_item").fetchone()[0] == 6 and admin.execute("SELECT count(*) FROM agent.memory_audit").fetchone()[0] == audit_before[0], {})
            report["phase_b"] = phase_b
        else:
            report["phase_b"] = "skipped because phase A row tests failed"

        freeze: list[dict[str, object]] = []
        legal = issue_expire(authorizer, "freeze-legal", TA, SYSTEM, 10)
        record(freeze, "system-actor-can-issue", legal.get("outcome") == "issued", legal)
        record(freeze, "user-cannot-issue-expire", issue_expire(authorizer, "freeze-user", TA, UA1, 10).get("sqlstate") == "22023", {})
        admin.execute("SET ROLE agent_auth_grant_owner")
        record(freeze, "owner-cannot-change-tenant", sqlstate(admin, "UPDATE auth.expire_grant SET tenant_id = %s WHERE grant_id = %s", (TB, legal["grant_id"])) == "42501", {})
        record(freeze, "owner-cannot-change-actor", sqlstate(admin, "UPDATE auth.expire_grant SET actor_id = %s WHERE grant_id = %s", (UA1, legal["grant_id"])) == "42501", {})
        record(freeze, "owner-cannot-enable-read", sqlstate(admin, "UPDATE auth.expire_grant SET allow_tenant_read = true WHERE grant_id = %s", (legal["grant_id"],)) == "42501", {})
        record(freeze, "owner-cannot-raise-batch", sqlstate(admin, "UPDATE auth.expire_grant SET batch_limit = 50 WHERE grant_id = %s", (legal["grant_id"],)) == "42501", {})
        admin.execute("RESET ROLE")
        memory_grant = issue_memory(authorizer, "freeze-memory", TA, UA1, "memory_list_user", "user", False, False)
        admin.execute("SET ROLE agent_auth_grant_owner")
        record(freeze, "owner-cannot-enable-memory-write", sqlstate(admin, "UPDATE auth.authorization_grant SET allow_tenant_write = true WHERE grant_id = %s", (memory_grant["grant_id"],)) == "42501", {})
        admin.execute("RESET ROLE")
        record(freeze, "app-cannot-update-grant", sqlstate(app, "UPDATE auth.expire_grant SET batch_limit = 50") == "42501", {})
        record(freeze, "authorizer-cannot-update-grant", sqlstate(authorizer, "UPDATE auth.expire_grant SET batch_limit = 50") == "42501", {})
        record(freeze, "app-cannot-update-audit", sqlstate(app, "UPDATE agent.memory_audit SET action = 'delete'") == "42501", {})
        record(freeze, "migrator-can-maintain-audit", sqlstate(migrator, "UPDATE agent.memory_audit SET request_id = 'maintainer-touch' WHERE memory_id = %s", (A1,)) is None, {})
        migrator.execute("UPDATE agent.memory_audit SET request_id = 'synthetic-seed' WHERE memory_id = %s", (A1,))
        report["freeze"] = freeze
        report["memory_content_freeze"] = "not added; production memory_audit_immutable and the formal RLS draft do not compare old and new memory content"

        admin.execute("SELECT set_config('auth.migration_confirm', 'formal-authorization-draft', false)")
        admin.execute("SELECT set_config('auth.checkpoint_application_boundary', 'attach-designed-history-still-open', false)")
        boundary: dict[str, object] = {"history_prune_blocks_production_009": True}
        boundary["008"] = sqlstate(admin, next(statement for statement in split_sql((HERE / "008_run_authorization_boundary.sql").read_text(encoding="utf-8")) if statement.startswith("DO")))
        checkpoint_statement = next(statement for statement in split_sql((HERE / "009_add_checkpoint_context_policies.sql").read_text(encoding="utf-8")) if statement.startswith("DO"))
        try:
            with admin.transaction():
                admin.execute("SELECT set_config('auth.checkpoint_phase', 'restrictive', true)")
                admin.execute("SELECT set_config('auth.confirm_old_python_drained', 'no', true)")
                admin.execute(checkpoint_statement)
                boundary["restrictive_without_drain"] = "no-error"
                raise ProbeRollback()
        except psycopg.Error as exc:
            boundary["restrictive_without_drain"] = exc.sqlstate
            boundary["restrictive_message"] = exc.diag.message_primary
        except ProbeRollback:
            pass
        boundary["policies_after_restrictive_probe"] = [row[0] for row in admin.execute("SELECT polname FROM pg_policy WHERE polname LIKE 'checkpoint%' OR polname LIKE 'thread_run%' ORDER BY 1").fetchall()]
        admin.execute(
            """
            INSERT INTO agent.checkpoints (thread_id, checkpoint_ns, checkpoint_id, checkpoint, metadata)
            VALUES (%s, '', 'cp-1', '{}'::jsonb, '{}'::jsonb)
            """,
            (f"kq:{TA}:{UA1}",),
        )
        admin.execute("SELECT set_config('auth.checkpoint_phase', 'permissive', false)")
        try:
            with admin.transaction():
                admin.execute(checkpoint_statement)
                boundary["permissive_keeps_guc_policy"] = admin.execute("SELECT count(*) FROM pg_policy WHERE polname = 'checkpoint_tenant'").fetchone()[0] == 3
                raise ProbeRollback()
        except ProbeRollback:
            pass
        boundary["checkpoint_tenant_after_rollback"] = admin.execute("SELECT count(*) FROM pg_policy WHERE polname = 'checkpoint_tenant'").fetchone()[0]
        memory_ctx = issue_memory(authorizer, "boundary-memory", TA, UA1, "memory_get", None, False, False, A1)
        run_ctx = issue_run(authorizer, "boundary-run", TA, UA1, f"kq:{TA}:{UA1}")
        with app.transaction():
            run_ctx_id = app.execute("SELECT run_id::text FROM auth.consume_run_grant(%s)", (run_ctx["grant_id"],)).fetchone()[0]
        app.commit()
        try:
            with app.transaction():
                app.execute("SELECT auth.consume_grant(%s)", (memory_ctx["grant_id"],))
                boundary["memory_grant_checkpoint_rows"] = app.execute("SELECT count(*) FROM agent.checkpoints").fetchone()[0]
                raise ProbeRollback()
        except ProbeRollback:
            pass
        try:
            with app.transaction():
                app.execute("SELECT set_config('app.tenant_id', %s, true)", (TA,))
                boundary["guc_checkpoint_rows"] = app.execute("SELECT count(*) FROM agent.checkpoints").fetchone()[0]
                raise ProbeRollback()
        except ProbeRollback:
            pass
        try:
            with app.transaction():
                app.execute("SELECT auth.attach_run(%s)", (run_ctx_id,))
                boundary["run_without_checkpoint_policy_rows"] = app.execute("SELECT count(*) FROM agent.checkpoints").fetchone()[0]
                raise ProbeRollback()
        except ProbeRollback:
            pass
        report["boundary"] = boundary
        report["redis"] = "not connected"
        rollback: dict[str, object] = {}
        try:
            if admin.execute("SELECT count(*) FROM pg_policy WHERE polname = 'memory_item_context_select'").fetchone()[0] == 0:
                psql(
                    port,
                    admin_password,
                    "\\set ON_ERROR_STOP on\nSELECT pg_catalog.set_config('auth.migration_confirm', 'formal-authorization-draft', false);\nSELECT pg_catalog.set_config('auth.memory_policy_basis', 'plan-2.3', false);\n\\ir /draft/apply_memory_phase_a.sql\n",
                )
            try:
                psql(port, admin_password, confirm("formal-authorization-rollback", "rollback_phase1.sql"))
                rollback["phase1_while_policies_reference_auth"] = "unexpected-success"
            except RuntimeError as exc:
                message = " ".join(str(exc).split())
                rollback["phase1_while_policies_reference_auth"] = "refused" if "still references auth" in message else message[-400:]
            psql(port, admin_password, confirm("restore-guc", "rollback_memory_policies.sql"))
            rollback["phase_a_restores_guc_rows"] = guc_labels(app, TA, UA1, "off", "off")
            rollback["context_policy_after_restore"] = admin.execute("SELECT count(*) FROM pg_policy WHERE polname LIKE '%context%'").fetchone()[0]
            for table in ("transaction_context", "run_authorization", "authorization_grant", "run_grant", "expire_grant", "authorization_request"):
                admin.execute(psycopg.sql.SQL("DELETE FROM auth.{}").format(psycopg.sql.Identifier(table)))
            psql(port, admin_password, confirm("formal-authorization-rollback", "rollback_phase1.sql"))
            rollback["auth_schema"] = admin.execute("SELECT nspname FROM pg_namespace WHERE nspname = 'auth'").fetchone()
            rollback["formal_roles"] = [row[0] for row in admin.execute("SELECT rolname FROM pg_roles WHERE rolname = ANY(%s) ORDER BY 1", (list(FORMAL),)).fetchall()]
            rollback["memory_rows"] = admin.execute("SELECT count(*) FROM agent.memory_item").fetchone()[0]
            rollback["memory_ids"] = labels(admin.execute("SELECT id::text FROM agent.memory_item").fetchall())
            rollback["audit_rows"] = admin.execute("SELECT count(*) FROM agent.memory_audit").fetchone()[0]
            rollback["checkpoint_rows"] = admin.execute("SELECT count(*) FROM agent.checkpoints").fetchone()[0]
            rollback["thread_run_rows"] = admin.execute("SELECT count(*) FROM agent.thread_run").fetchone()[0]
            rollback["knowledge_rows"] = admin.execute("SELECT count(*) FROM agent.knowledge_document").fetchone()[0]
            rollback["business_contract"] = admin.execute("SELECT count(*) FROM business.contract").fetchone()[0]
            rollback["proto_marker"] = admin.execute("SELECT count(*) FROM auth_proto.marker").fetchone()[0]
            rollback["proto_role"] = admin.execute("SELECT rolname FROM pg_roles WHERE rolname = 'agent_auth_proto_keep'").fetchone()[0]
        except Exception as exc:
            rollback["error"] = " ".join(str(exc).split())[-800:]
        report["rollback"] = rollback
        authorizer.close()
        app.close()
        migrator.close()
        business.close()
    except Exception as exc:
        error = " ".join(str(exc).split())
        for secret in hidden:
            error = error.replace(secret, "***")
        report["error"] = error[-2000:]
    finally:
        admin.close()
    after = production_snapshot(env)
    report["production_unchanged"] = before == after
    report["production"] = {key: before[key] for key in ("system_identifier", "database", "port", "policy_count", "formal_roles", "auth", "counts")}
    text = json.dumps(report, indent=2, default=str)
    for secret in hidden:
        text = text.replace(secret, "***")
    (HERE / "day74_results.json").write_text(text, encoding="utf-8")
    print(text)
    return 0 if error is None and report["production_unchanged"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
