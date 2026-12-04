"""Parse and apply the Day73 authorization drafts on an isolated PostgreSQL cluster.

Refuses port 5432 for every write. The production connection is read only.
"""

from __future__ import annotations

import json
import secrets
import socket
import subprocess
import time
from pathlib import Path

import psycopg

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
CONTAINER = "enterprise-agent-day73-auth-migration"
VOLUME = "day73_auth_migration_data"
PORT = 55489
DB = "day73_auth_migration"
ADMIN = "day73_admin"
IMAGE = "pgvector/pgvector:0.8.7-pg16"
PRODUCTION_PORT = 5432
PRODUCTION_VOLUME = "enterprise-agent_postgres-data"
PRODUCTION_CONTAINER = "enterprise-agent-postgres-1"
PRODUCTION_TABLES = (
    "agent.memory_item", "agent.memory_audit", "agent.checkpoints", "agent.checkpoint_blobs",
    "agent.checkpoint_writes", "agent.thread_run", "agent.knowledge_document", "agent.knowledge_chunk",
    "agent.schema_migrations", "business.contract", "business.flyway_schema_history",
)
PRODUCTION_ROLES = ("agent_app", "agent_migrator", "business_app", "business_migrator")
FORMAL_ROLES = (
    "agent_auth_owner", "agent_auth_grant_owner", "agent_auth_context_owner",
    "agent_auth_run_owner", "agent_authorizer",
)
FORWARD = (
    "001_create_authorization_roles.sql",
    "002_create_auth_schema.sql",
    "003_create_authorization_tables.sql",
    "004_create_authorization_functions.sql",
    "005_grant_authorization_privileges.sql",
    "006_add_memory_context_policies.sql",
    "007_replace_memory_guc_policies.sql",
    "008_run_authorization_boundary.sql",
    "009_add_checkpoint_context_policies.sql",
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


def static_checks() -> list[str]:
    failures: list[str] = []
    for name in (*FORWARD, "apply_phase1.sql", "apply_memory_phase_a.sql", "rollback_phase1.sql", "rollback_memory_policies.sql", "rollback_checkpoint_policies.sql", "README.md"):
        if not (HERE / name).is_file():
            failures.append(f"missing {name}")
    flyway = ROOT / "backend-java" / "src" / "main" / "resources" / "db" / "migration"
    agent = ROOT / "agent-python" / "migrations"
    for directory in (flyway, agent):
        for path in directory.glob("*.sql"):
            text = path.read_text(encoding="utf-8")
            if "CREATE SCHEMA auth" in text or "issue_memory_grant" in text:
                failures.append(f"draft leaked into {path}")
    for name in FORWARD:
        text = (HERE / name).read_text(encoding="utf-8")
        if "enterprise" not in text or "day71_auth_shadow" not in text or "day72_auth_shadow" not in text:
            failures.append(f"{name} does not refuse the protected database names")
        if "FLUSH" in text.upper() or "DROP TABLE agent" in text or "DROP SCHEMA agent" in text:
            failures.append(f"{name} contains a forbidden destructive statement")
    roles = (HERE / "001_create_authorization_roles.sql").read_text(encoding="utf-8")
    if "PASSWORD '" in roles or "\\gexec" not in roles:
        failures.append("001 must take the password from a psql variable and use \\gexec")
    for name in FORWARD[1:]:
        if "CREATE ROLE" in (HERE / name).read_text(encoding="utf-8"):
            failures.append(f"{name} creates a role")
    for name in ("002_create_auth_schema.sql", "004_create_authorization_functions.sql"):
        parts = (HERE / name).read_text(encoding="utf-8").split("CREATE FUNCTION ")
        for part in parts[1:]:
            header = part.split("AS $", 1)[0]
            if "SECURITY DEFINER" not in header or "search_path = pg_catalog" not in header:
                failures.append(f"{name} has a function without a fixed definer search path")
    functions = (HERE / "004_create_authorization_functions.sql").read_text(encoding="utf-8")
    if "IS DISTINCT FROM 'day72_auth_shadow'" in functions:
        failures.append("004 still contains the Day72 database guard")
    if functions.count("LIMIT 500") < 4 or functions.count("FOR UPDATE SKIP LOCKED") < 1:
        failures.append("004 does not keep the Day72 cleanup batch and lock")
    if "FOR UPDATE OF grant_row SKIP LOCKED" not in functions:
        failures.append("004 does not keep SKIP LOCKED on grant cleanup")
    phase_b = (HERE / "007_replace_memory_guc_policies.sql").read_text(encoding="utf-8")
    if "DROP POLICY memory_item_maintainer" in phase_b or "confirm_old_python_drained" not in phase_b:
        failures.append("007 drops a maintainer policy or has no drain gate")
    boundary = (HERE / "008_run_authorization_boundary.sql").read_text(encoding="utf-8")
    if "CREATE POLICY" in boundary or "GRANT " in boundary:
        failures.append("008 is not a read-only boundary check")
    rollback_code = "\n".join(
        line for line in (HERE / "rollback_phase1.sql").read_text(encoding="utf-8").splitlines()
        if not line.strip().startswith("--")
    )
    if "CASCADE" in rollback_code or "auth_proto" in rollback_code or "DROP ROLE IF EXISTS agent_app" in rollback_code:
        failures.append("phase 1 rollback is broader than an empty auth schema")
    return failures


def production_snapshot(env: dict[str, str]) -> dict[str, object]:
    connection = psycopg.connect(
        host=env.get("POSTGRES_HOST", "127.0.0.1"),
        port=int(env.get("POSTGRES_PORT", str(PRODUCTION_PORT))),
        dbname=env["POSTGRES_DB"],
        user=env["POSTGRES_USER"],
        password=env["POSTGRES_PASSWORD"],
        connect_timeout=5,
        autocommit=True,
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
        policies = [row[0] for row in connection.execute(
            """
            SELECT namespace.nspname || '.' || relation.relname || ':' || policy.polname
            FROM pg_policy AS policy
            JOIN pg_class AS relation ON relation.oid = policy.polrelid
            JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
            WHERE namespace.nspname IN ('agent', 'business')
            ORDER BY 1
            """
        ).fetchall()]
        roles = [list(row) for row in connection.execute(
            """
            SELECT rolname, rolcanlogin, rolsuper, rolbypassrls, rolcreaterole, rolinherit
            FROM pg_roles
            WHERE rolname = ANY(%s) OR rolname LIKE 'agent_auth%%' OR rolname = 'agent_authorizer'
            ORDER BY 1
            """,
            (list(PRODUCTION_ROLES),),
        ).fetchall()]
        schemas = [row[0] for row in connection.execute(
            """
            SELECT nspname FROM pg_namespace
            WHERE nspname IN ('auth', 'auth_proto', 'auth_shadow', 'memory_rls_shadow', 'expire_rls_shadow', 'auth_unified_shadow')
            ORDER BY 1
            """
        ).fetchall()]
        identity = connection.execute(
            "SELECT system_identifier::text, current_database(), inet_server_port() FROM pg_control_system(), (SELECT inet_server_port()) AS listener"
        ).fetchone()
        return {
            "system_identifier": identity[0],
            "database": identity[1],
            "port": identity[2],
            "counts": counts,
            "policies": policies,
            "roles": roles,
            "schemas": schemas,
        }
    finally:
        connection.close()


def assert_shadow_target(port: int, database: str) -> None:
    if port == PRODUCTION_PORT or database in {"enterprise", "day71_auth_shadow", "day72_auth_shadow"}:
        raise RuntimeError(f"refusing shadow target {database} on port {port}")
    if port != PORT or database != DB or CONTAINER == PRODUCTION_CONTAINER or VOLUME == PRODUCTION_VOLUME:
        raise RuntimeError("shadow constants do not match the Day73 drill")


def ensure_shadow(admin_password: str) -> None:
    assert_shadow_target(PORT, DB)
    probe = socket.socket()
    probe.settimeout(1)
    listening = probe.connect_ex(("127.0.0.1", PORT)) == 0
    probe.close()
    existing = subprocess.run(
        ["docker", "ps", "-a", "--filter", f"name=^{CONTAINER}$", "--format", "{{.Names}}"],
        capture_output=True, text=True, check=True,
    )
    if CONTAINER in existing.stdout.split():
        inspect = subprocess.run(["docker", "inspect", CONTAINER], capture_output=True, text=True, check=True)
        if PRODUCTION_VOLUME in inspect.stdout or PRODUCTION_CONTAINER in inspect.stdout:
            raise RuntimeError("day73 container inspect mentions the production container or volume")
        subprocess.run(["docker", "rm", "-f", CONTAINER], check=True, capture_output=True)
    elif listening:
        raise RuntimeError(f"port {PORT} is already in use")
    volumes = subprocess.run(["docker", "volume", "ls", "--format", "{{.Name}}"], capture_output=True, text=True, check=True)
    names = volumes.stdout.split()
    if PRODUCTION_VOLUME not in names:
        raise RuntimeError("production volume is not present; refusing to continue")
    if VOLUME in names:
        subprocess.run(["docker", "volume", "rm", VOLUME], check=True, capture_output=True)
    subprocess.run([
        "docker", "run", "-d", "--name", CONTAINER,
        "-p", f"127.0.0.1:{PORT}:5432",
        "-e", f"POSTGRES_USER={ADMIN}",
        "-e", f"POSTGRES_PASSWORD={admin_password}",
        "-e", f"POSTGRES_DB={DB}",
        "-v", f"{VOLUME}:/var/lib/postgresql/data",
        IMAGE,
    ], check=True, capture_output=True)
    inspect = subprocess.run(["docker", "inspect", CONTAINER], capture_output=True, text=True, check=True)
    if VOLUME not in inspect.stdout or PRODUCTION_VOLUME in inspect.stdout:
        raise RuntimeError("day73 volume was not the only data volume on the new container")


def wait_shadow(admin_password: str) -> None:
    last = "not started"
    for _ in range(60):
        try:
            connection = connect_shadow(admin_password, autocommit=True)
            connection.close()
            return
        except psycopg.Error as exc:
            last = exc.sqlstate or "waiting"
            time.sleep(1)
    raise RuntimeError(f"day73 database did not become ready: {last}")


def connect_shadow(password: str, *, user: str = ADMIN, database: str = DB, autocommit: bool = False) -> psycopg.Connection:
    assert_shadow_target(PORT, DB)
    if database == "enterprise" and PORT == PRODUCTION_PORT:
        raise RuntimeError("refusing the production database")
    return psycopg.connect(
        host="127.0.0.1", port=PORT, dbname=database, user=user, password=password,
        connect_timeout=5, autocommit=autocommit,
    )


def apply_sql(connection: psycopg.Connection, name: str) -> None:
    for number, statement in enumerate(split_sql((HERE / name).read_text(encoding="utf-8")), start=1):
        try:
            connection.execute(statement)
        except psycopg.Error as exc:
            raise RuntimeError(f"{name} statement {number} failed: {exc.sqlstate} {' '.join(statement.split())[:220]}") from exc


def psql(admin_password: str, driver: str, variables: dict[str, str] | None = None) -> None:
    assert_shadow_target(PORT, DB)
    local = HERE / "_review_driver.sql"
    local.write_text(driver, encoding="utf-8")
    try:
        subprocess.run(["docker", "exec", CONTAINER, "mkdir", "-p", "/draft"], check=True, capture_output=True)
        subprocess.run(["docker", "cp", str(HERE) + "/.", f"{CONTAINER}:/draft"], check=True, capture_output=True)
        arguments = [
            "docker", "exec", "-e", f"PGPASSWORD={admin_password}", CONTAINER,
            "psql", "-U", ADMIN, "-d", DB, "-v", "ON_ERROR_STOP=1",
        ]
        for key, value in (variables or {}).items():
            arguments.extend(["-v", f"{key}={value}"])
        arguments.extend(["-f", "/draft/_review_driver.sql"])
        completed = subprocess.run(arguments, capture_output=True, text=True)
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout).strip()
            for secret in (variables or {}).values():
                message = message.replace(secret, "***")
            message = message.replace(admin_password, "***")
            raise RuntimeError(message[-1200:])
    finally:
        local.unlink(missing_ok=True)


def confirm(setting: str, script: str, variables: dict[str, str] | None = None) -> str:
    return (
        "\\set ON_ERROR_STOP on\n"
        f"SELECT pg_catalog.set_config('auth.migration_confirm', '{setting}', false);\n"
        f"\\ir /draft/{script}\n"
    )


def install_stubs(connection: psycopg.Connection, passwords: dict[str, str]) -> None:
    connection.execute("CREATE SCHEMA agent")
    for role, password in passwords.items():
        connection.execute(
            psycopg.sql.SQL(
                "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS"
            ).format(psycopg.sql.Identifier(role), psycopg.sql.Literal(password))
        )
        connection.execute(
            psycopg.sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                psycopg.sql.Identifier(DB), psycopg.sql.Identifier(role)
            )
        )
    connection.execute(
        """
        CREATE TABLE agent.memory_item (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL,
            user_id uuid,
            scope text NOT NULL,
            status text NOT NULL,
            expires_at timestamptz,
            version integer NOT NULL
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE agent.memory_audit (
            id uuid PRIMARY KEY,
            memory_id uuid NOT NULL,
            tenant_id uuid NOT NULL,
            actor_id uuid NOT NULL,
            action text NOT NULL
        )
        """
    )
    connection.execute(
        """
        CREATE FUNCTION agent.memory_audit_immutable()
        RETURNS trigger LANGUAGE plpgsql AS $stub$ BEGIN RETURN NULL; END $stub$
        """
    )
    for table in ("memory_item", "memory_audit"):
        connection.execute(f"ALTER TABLE agent.{table} ENABLE ROW LEVEL SECURITY")
        connection.execute(f"ALTER TABLE agent.{table} FORCE ROW LEVEL SECURITY")
    for name in ("005_memory.sql",):
        for statement in split_sql((ROOT / "agent-python" / "migrations" / name).read_text(encoding="utf-8")):
            if statement.startswith("CREATE POLICY"):
                connection.execute(statement)
    for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
        connection.execute(f"CREATE TABLE agent.{table} (thread_id text PRIMARY KEY)")
        connection.execute(f"ALTER TABLE agent.{table} ENABLE ROW LEVEL SECURITY")
        connection.execute(f"ALTER TABLE agent.{table} FORCE ROW LEVEL SECURITY")
    connection.execute("CREATE TABLE agent.thread_run (tenant_id uuid NOT NULL, thread_id text NOT NULL, PRIMARY KEY (tenant_id, thread_id))")
    connection.execute("ALTER TABLE agent.thread_run ENABLE ROW LEVEL SECURITY")
    connection.execute("ALTER TABLE agent.thread_run FORCE ROW LEVEL SECURITY")
    for statement in split_sql((ROOT / "agent-python" / "migrations" / "007_checkpoint_rls.sql").read_text(encoding="utf-8")):
        if statement.startswith("CREATE POLICY checkpoint_tenant") or statement.startswith("CREATE POLICY checkpoint_maintainer"):
            connection.execute(statement)
    for statement in split_sql((ROOT / "agent-python" / "migrations" / "006_thread_run.sql").read_text(encoding="utf-8")):
        if statement.startswith("CREATE POLICY"):
            connection.execute(statement)
    connection.execute("CREATE TABLE agent.knowledge_document (id uuid PRIMARY KEY, tenant_id uuid NOT NULL)")
    connection.execute("CREATE TABLE agent.knowledge_chunk (id uuid PRIMARY KEY, tenant_id uuid NOT NULL)")
    for table in ("knowledge_document", "knowledge_chunk"):
        connection.execute(f"ALTER TABLE agent.{table} ENABLE ROW LEVEL SECURITY")
        connection.execute(f"ALTER TABLE agent.{table} FORCE ROW LEVEL SECURITY")
        connection.execute(
            f"""
            CREATE POLICY tenant_isolation ON agent.{table}
            USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
            WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
            """
        )


def expect_error(connection: psycopg.Connection, statement: str) -> str:
    try:
        connection.execute(statement)
    except psycopg.Error as exc:
        return exc.sqlstate or "error"
    raise RuntimeError("statement succeeded where the draft must refuse it")


def catalog(connection: psycopg.Connection) -> dict[str, object]:
    functions = [list(row) for row in connection.execute(
        """
        SELECT procedure.proname, owner.rolname, procedure.prosecdef, procedure.proconfig
        FROM pg_proc AS procedure
        JOIN pg_namespace AS namespace ON namespace.oid = procedure.pronamespace
        JOIN pg_roles AS owner ON owner.oid = procedure.proowner
        WHERE namespace.nspname = 'auth'
        ORDER BY 1
        """
    ).fetchall()]
    tables = [list(row) for row in connection.execute(
        """
        SELECT relation.relname, owner.rolname
        FROM pg_class AS relation
        JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        JOIN pg_roles AS owner ON owner.oid = relation.relowner
        WHERE namespace.nspname = 'auth' AND relation.relkind = 'r'
        ORDER BY 1
        """
    ).fetchall()]
    execute = [list(row) for row in connection.execute(
        """
        SELECT grantee.rolname, procedure.proname
        FROM pg_proc AS procedure
        JOIN pg_namespace AS namespace ON namespace.oid = procedure.pronamespace
        JOIN pg_roles AS grantee ON has_function_privilege(grantee.oid, procedure.oid, 'EXECUTE')
        WHERE namespace.nspname = 'auth'
          AND grantee.rolname IN ('agent_authorizer', 'agent_app', 'agent_migrator', 'business_app')
        ORDER BY 1, 2
        """
    ).fetchall()]
    public_execute = [row[0] for row in connection.execute(
        """
        SELECT procedure.proname
        FROM pg_proc AS procedure
        JOIN pg_namespace AS namespace ON namespace.oid = procedure.pronamespace
        WHERE namespace.nspname = 'auth'
          AND has_function_privilege('public', procedure.oid, 'EXECUTE')
        ORDER BY 1
        """
    ).fetchall()]
    table_dml = [list(row) for row in connection.execute(
        """
        SELECT grantee, table_name, privilege_type
        FROM information_schema.role_table_grants
        WHERE table_schema = 'auth'
          AND grantee IN ('agent_authorizer', 'agent_app', 'agent_migrator', 'business_app', 'PUBLIC')
          AND privilege_type IN ('INSERT', 'UPDATE', 'DELETE', 'TRUNCATE')
        ORDER BY 1, 2, 3
        """
    ).fetchall()]
    version = connection.execute("SELECT version FROM auth.schema_version").fetchone()[0]
    return {
        "functions": functions,
        "tables": tables,
        "execute": execute,
        "public_execute": public_execute,
        "table_dml": table_dml,
        "schema_version": version,
        "business_usage": connection.execute("SELECT has_schema_privilege('business_app', 'auth', 'USAGE')").fetchone()[0],
    }


def main() -> int:
    failures = static_checks()
    if failures:
        print(json.dumps({"static": failures}, indent=2))
        return 1
    env = load_env(ROOT / ".env")
    before = production_snapshot(env)
    admin_password = secrets.token_urlsafe(24)
    authorizer_password = secrets.token_urlsafe(24)
    replacement_password = secrets.token_urlsafe(24)
    app_passwords = {role: secrets.token_urlsafe(18) for role in PRODUCTION_ROLES}
    hidden = [admin_password, authorizer_password, replacement_password, env.get("POSTGRES_PASSWORD", ""), *app_passwords.values()]
    ensure_shadow(admin_password)
    wait_shadow(admin_password)
    admin = connect_shadow(admin_password, autocommit=True)
    report: dict[str, object] = {"static": "passed"}
    error = None
    try:
        identity = admin.execute(
            "SELECT system_identifier::text, current_database(), inet_server_port() FROM pg_control_system(), (SELECT inet_server_port()) AS listener"
        ).fetchone()
        report["shadow"] = {
            "container": CONTAINER,
            "volume": VOLUME,
            "host_port": PORT,
            "database": identity[1],
            "system_identifier": identity[0],
            "server_port_inside_container": identity[2],
        }
        if identity[0] == before["system_identifier"] or identity[1] != DB or int(admin.info.port) != PORT:
            raise RuntimeError("shadow cluster is not isolated from production")
        guard = split_sql((HERE / "002_create_auth_schema.sql").read_text(encoding="utf-8"))[0]
        report["confirm_required"] = expect_error(admin, guard)
        admin.execute("CREATE DATABASE enterprise")
        refused = connect_shadow(admin_password, database="enterprise", autocommit=True)
        try:
            guard_state = expect_error(
                refused,
                "DO $guard$ BEGIN IF current_database() IN ('enterprise', 'day71_auth_shadow', 'day72_auth_shadow') THEN RAISE EXCEPTION 'refused %', current_database(); END IF; END $guard$",
            )
        finally:
            refused.close()
            admin.execute("DROP DATABASE enterprise")
        report["enterprise_name_on_shadow_refused"] = guard_state
        install_stubs(admin, app_passwords)
        psql(
            admin_password,
            confirm("formal-authorization-draft", "001_create_authorization_roles.sql"),
            {"auth_authorizer_password": authorizer_password, "rotate_authorizer_password": "no"},
        )
        psql(
            admin_password,
            confirm("formal-authorization-draft", "001_create_authorization_roles.sql"),
            {"auth_authorizer_password": replacement_password, "rotate_authorizer_password": "no"},
        )
        psycopg.connect(host="127.0.0.1", port=PORT, dbname=DB, user="agent_authorizer", password=authorizer_password, connect_timeout=5).close()
        try:
            psycopg.connect(host="127.0.0.1", port=PORT, dbname=DB, user="agent_authorizer", password=replacement_password, connect_timeout=5).close()
            raise RuntimeError("repeat of 001 rotated the password without the rotate flag")
        except psycopg.OperationalError:
            report["password_not_rotated"] = True
        psql(admin_password, confirm("formal-authorization-draft", "apply_phase1.sql"))
        snapshot = catalog(admin)
        report["catalog"] = snapshot
        bad_functions = [
            row for row in snapshot["functions"]
            if not row[2] or not row[3] or "search_path=pg_catalog" not in row[3]
        ]
        expected_tables = {
            "authorization_grant": "agent_auth_grant_owner",
            "authorization_request": "agent_auth_grant_owner",
            "expire_grant": "agent_auth_grant_owner",
            "run_authorization": "agent_auth_run_owner",
            "run_grant": "agent_auth_grant_owner",
            "schema_version": "agent_auth_owner",
            "transaction_context": "agent_auth_context_owner",
        }
        expected_execute = {
            ("agent_app", "attach_run"),
            ("agent_app", "claim_expire_slot"),
            ("agent_app", "consume_expire_grant"),
            ("agent_app", "consume_grant"),
            ("agent_app", "consume_run_grant"),
            ("agent_app", "current_context"),
            ("agent_app", "maintenance_actor"),
            ("agent_authorizer", "issue_expire_grant"),
            ("agent_authorizer", "issue_memory_grant"),
            ("agent_authorizer", "issue_run_grant"),
            ("agent_authorizer", "maintenance_actor"),
            ("agent_authorizer", "revoke_run"),
            ("agent_authorizer", "revoke_unconsumed_grant"),
            ("agent_migrator", "current_context"),
            ("agent_migrator", "maintenance_actor"),
        }
        if (
            bad_functions
            or snapshot["public_execute"]
            or snapshot["table_dml"]
            or snapshot["business_usage"]
            or snapshot["schema_version"] != 1
            or {row[0]: row[1] for row in snapshot["tables"]} != expected_tables
            or set(map(tuple, snapshot["execute"])) != expected_execute
        ):
            raise RuntimeError(f"catalog does not match the Day72 matrix: functions={bad_functions} execute={snapshot['execute']}")
        authorizer = psycopg.connect(host="127.0.0.1", port=PORT, dbname=DB, user="agent_authorizer", password=authorizer_password, autocommit=True)
        issued = authorizer.execute(
            """
            SELECT grant_id::text, outcome
            FROM auth.issue_memory_grant(
                gen_random_uuid(), 'day73-smoke',
                '11111111-1111-4111-8111-111111111111'::uuid,
                '22222222-2222-4222-8222-222222222222'::uuid,
                'memory_list_user', 'memory', NULL, 'user', false, false,
                NULL, NULL, NULL, clock_timestamp() + interval '2 minutes'
            )
            """
        ).fetchone()
        reused = authorizer.execute(
            """
            SELECT grant_id::text, outcome
            FROM auth.issue_memory_grant(
                gen_random_uuid(), 'day73-smoke',
                '11111111-1111-4111-8111-111111111111'::uuid,
                '22222222-2222-4222-8222-222222222222'::uuid,
                'memory_list_user', 'memory', NULL, 'user', false, false,
                NULL, NULL, NULL, clock_timestamp() + interval '2 minutes'
            )
            """
        ).fetchone()
        authorizer.close()
        if issued[1] != "issued" or reused[1] != "reused" or issued[0] != reused[0]:
            raise RuntimeError(f"lifecycle smoke returned {issued} then {reused}")
        app = psycopg.connect(host="127.0.0.1", port=PORT, dbname=DB, user="agent_app", password=app_passwords["agent_app"], autocommit=False)
        app.execute("BEGIN")
        consumed = app.execute("SELECT grant_id::text, action FROM auth.consume_grant(%s::uuid)", (issued[0],)).fetchone()
        app.execute("ROLLBACK")
        app.close()
        authorizer = psycopg.connect(host="127.0.0.1", port=PORT, dbname=DB, user="agent_authorizer", password=authorizer_password, autocommit=True)
        after_rollback = authorizer.execute(
            """
            SELECT outcome FROM auth.issue_memory_grant(
                gen_random_uuid(), 'day73-smoke',
                '11111111-1111-4111-8111-111111111111'::uuid,
                '22222222-2222-4222-8222-222222222222'::uuid,
                'memory_list_user', 'memory', NULL, 'user', false, false,
                NULL, NULL, NULL, clock_timestamp() + interval '2 minutes'
            )
            """
        ).fetchone()[0]
        if after_rollback != "reused":
            raise RuntimeError(f"rollback did not restore an issued grant: {after_rollback}")
        app_denied = psycopg.connect(host="127.0.0.1", port=PORT, dbname=DB, user="agent_app", password=app_passwords["agent_app"], autocommit=True)
        try:
            denied = expect_error(app_denied, "SELECT auth.issue_memory_grant(gen_random_uuid(), 'other', '11111111-1111-4111-8111-111111111111'::uuid, '22222222-2222-4222-8222-222222222222'::uuid, 'memory_list_user', 'memory', NULL, 'user', false, false, NULL, NULL, NULL, clock_timestamp() + interval '1 minute')")
        finally:
            app_denied.close()
        business = psycopg.connect(host="127.0.0.1", port=PORT, dbname=DB, user="business_app", password=app_passwords["business_app"], autocommit=True)
        business_state = expect_error(business, "SELECT auth.current_context()")
        business.close()
        authorizer.close()
        report["smoke"] = {
            "issued": issued[1],
            "reused_same_grant": reused[0] == issued[0],
            "consume_then_rollback": consumed[1],
            "retry_after_rollback": after_rollback,
            "agent_app_issue": denied,
            "business_app_context": business_state,
        }
        admin.execute("SELECT set_config('auth.migration_confirm', 'formal-authorization-draft', false)")
        admin.execute("SELECT set_config('auth.memory_policy_basis', 'plan-2.3', false)")
        with admin.transaction():
            apply_sql(admin, "006_add_memory_context_policies.sql")
        admin.execute("SELECT set_config('auth.checkpoint_application_boundary', 'attach-designed-history-still-open', false)")
        admin.execute("SELECT set_config('auth.checkpoint_phase', 'permissive', false)")
        apply_sql(admin, "008_run_authorization_boundary.sql")
        apply_sql(admin, "009_add_checkpoint_context_policies.sql")
        phase_b_statement = next(
            statement for statement in split_sql((HERE / "007_replace_memory_guc_policies.sql").read_text(encoding="utf-8"))
            if statement.startswith("DO")
        )
        phase_b_without_drain = expect_error(admin, phase_b_statement)
        try:
            with admin.transaction():
                admin.execute("SELECT set_config('auth.confirm_old_python_drained', 'yes', true)")
                apply_sql(admin, "007_replace_memory_guc_policies.sql")
                remaining = admin.execute(
                    """
                    SELECT count(*) FROM pg_policy AS policy
                    JOIN pg_class AS relation ON relation.oid = policy.polrelid
                    JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
                    WHERE namespace.nspname = 'agent' AND policy.polname = 'memory_item_user'
                    """
                ).fetchone()[0]
                restrictive = admin.execute(
                    "SELECT count(*) FROM pg_policy WHERE polname = 'memory_item_context_restrictive'"
                ).fetchone()[0]
                if remaining != 0 or restrictive != 1:
                    raise RuntimeError("phase B did not replace the GUC policy inside its transaction")
                raise ProbeRollback()
        except ProbeRollback:
            pass
        guc_restored = admin.execute(
            "SELECT count(*) FROM pg_policy WHERE polname = 'memory_item_user'"
        ).fetchone()[0]
        try:
            with admin.transaction():
                admin.execute("SELECT set_config('auth.checkpoint_phase', 'restrictive', true)")
                admin.execute("SELECT set_config('auth.confirm_old_python_drained', 'yes', true)")
                apply_sql(admin, "009_add_checkpoint_context_policies.sql")
                raise ProbeRollback()
        except ProbeRollback:
            pass
        checkpoint_guc = admin.execute(
            "SELECT count(*) FROM pg_policy WHERE polname = 'checkpoint_tenant'"
        ).fetchone()[0]
        report["policy_drill"] = {
            "phase_b_without_drain": phase_b_without_drain,
            "guc_policy_after_phase_b_rollback": guc_restored,
            "checkpoint_guc_after_restrictive_rollback": checkpoint_guc,
        }
        rollback_refused = None
        try:
            psql(admin_password, confirm("formal-authorization-rollback", "rollback_phase1.sql"))
        except RuntimeError as exc:
            rollback_refused = "policy" in str(exc)
        if not rollback_refused:
            raise RuntimeError("phase 1 rollback ignored policies that still reference auth")
        psql(admin_password, confirm("restore-guc", "rollback_memory_policies.sql"))
        psql(admin_password, confirm("restore-guc", "rollback_checkpoint_policies.sql"))
        admin.execute("DELETE FROM auth.transaction_context")
        admin.execute("DELETE FROM auth.authorization_grant")
        admin.execute("DELETE FROM auth.authorization_request")
        psql(admin_password, confirm("formal-authorization-rollback", "rollback_phase1.sql"))
        report["rollback"] = {
            "refused_while_policies_reference_auth": True,
            "auth_schema_after": admin.execute("SELECT to_regnamespace('auth')").fetchone()[0],
            "formal_roles_after": admin.execute(
                "SELECT count(*) FROM pg_roles WHERE rolname = ANY(%s)", (list(FORMAL_ROLES),)
            ).fetchone()[0],
            "memory_table_after": admin.execute("SELECT to_regclass('agent.memory_item')").fetchone()[0],
        }
    except Exception as exc:
        error = " ".join(str(exc).split())
        for secret in hidden:
            error = error.replace(secret, "***")
        report["error"] = error[-2000:]
    finally:
        admin.close()
    after = production_snapshot(env)
    report["production_unchanged"] = before == after
    report["production"] = {
        "system_identifier": before["system_identifier"],
        "database": before["database"],
        "port": before["port"],
        "policy_count": len(before["policies"]),
        "schemas": before["schemas"],
        "formal_roles_present": [row[0] for row in before["roles"] if row[0] in FORMAL_ROLES],
        "counts": before["counts"],
    }
    text = json.dumps(report, indent=2, default=str)
    for secret in hidden:
        text = text.replace(secret, "***")
    (HERE / "review_results.json").write_text(text, encoding="utf-8")
    print(text)
    return 0 if error is None and report["production_unchanged"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
