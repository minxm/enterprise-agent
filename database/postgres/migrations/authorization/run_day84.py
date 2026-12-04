"""Day84 shadow checks: authorization mode, grant lifetime, and Day83 HTTP regression.

Reuses the day83 shadow containers. Does not delete volumes, flush Redis, or
touch the production database.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import psycopg
from psycopg.rows import tuple_row
from psycopg_pool import ConnectionPool

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
import sys
sys.path.insert(0, str(ROOT / "agent-python"))
from app.persistence.authorization_transaction import (  # noqa: E402
    AuthorizationTransactionFailed,
    FailClosedConnection,
    release_authorization_failure,
)

DB = "day83_auth_shadow"
PG_PORT = 55540
REDIS_PORT = 56390
JAVA = "18081"
PYTHON = "18091"
TA = "11111111-1111-4111-8111-111111111111"
UA = "33333333-3333-4333-8333-333333333331"
PROOF = "a" * 43
RESULTS: list[dict[str, object]] = []


def record(name: str, passed: bool, detail: object, transport: str) -> None:
    RESULTS.append({"id": name, "passed": bool(passed), "transport": transport, "detail": detail})


def psql(sql: str) -> str:
    completed = subprocess.run(
        ["docker", "exec", "enterprise-agent-day83-auth-shadow", "psql", "-U", "day83_admin", "-d", DB, "-tA", "-c", sql],
        capture_output=True, text=True, check=True,
    )
    return completed.stdout.strip()


def status_of(request_id: str) -> str:
    return psql(
        "select coalesce(max(status), 'absent') from auth.authorization_request where request_id = "
        + "'" + request_id.replace("'", "") + "'"
    )


def connect(user: str, password: str, *, autocommit: bool) -> psycopg.Connection:
    if PG_PORT == 5432:
        raise RuntimeError("refusing production postgres")
    return psycopg.connect(
        host="127.0.0.1", port=PG_PORT, dbname=DB, user=user, password=password,
        autocommit=autocommit, connect_timeout=5, row_factory=tuple_row,
    )


def issue(authorizer: psycopg.Connection, request_id: str, expires_sql: str) -> tuple[str, str]:
    row = authorizer.execute(
        f"""
        select grant_id::text, outcome from auth.issue_memory_grant(
            gen_random_uuid(), %s, %s, %s, 'memory_create_user', 'memory', null, 'user',
            false, false, null, null, null, {expires_sql}, %s)
        """,
        (request_id, TA, UA, PROOF),
    ).fetchone()
    return row[0], row[1]


def consume(app: psycopg.Connection, grant_id: str, proof: str = PROOF) -> str:
    try:
        app.execute("select auth.consume_grant(%s, %s)", (grant_id, proof))
        app.commit()
        return "ok"
    except psycopg.Error as exc:
        app.rollback()
        return exc.sqlstate or "error"


def http(method: str, url: str, body: object | None = None, headers: dict[str, str] | None = None) -> tuple[int, object]:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method=method)
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    if body is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        status = exc.code
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
        return 0, None
    if not raw:
        return status, None
    try:
        return status, json.loads(raw.decode())
    except json.JSONDecodeError:
        return status, None


def socket_open(port: int) -> bool:
    import socket
    with socket.socket() as sock:
        sock.settimeout(0.2)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def bootstrap_shadow() -> dict[str, str]:
    if PG_PORT == 5432 or REDIS_PORT == 6379:
        raise RuntimeError("refusing production ports")
    import secrets
    passwords = {
        "agent_authorizer": secrets.token_urlsafe(24),
        "agent_app": secrets.token_urlsafe(18),
        "agent_migrator": secrets.token_urlsafe(18),
        "business_app": secrets.token_urlsafe(18),
        "business_migrator": secrets.token_urlsafe(18),
    }
    statements = [
        f"ALTER ROLE {role} PASSWORD '{password}'" for role, password in passwords.items()
    ]
    completed = subprocess.run(
        ["docker", "exec", "enterprise-agent-day83-auth-shadow", "psql", "-U", "day83_admin", "-d", DB, "-v", "ON_ERROR_STOP=1", "-c", "; ".join(statements)],
        capture_output=True, text=True,
    )
    if completed.returncode != 0:
        raise RuntimeError("shadow role password rotation failed")
    inspected = subprocess.run(
        ["docker", "inspect", "enterprise-agent-day83-redis-shadow"],
        capture_output=True, text=True, check=True,
    )
    command = json.loads(inspected.stdout)[0]["Config"]["Cmd"]
    redis_password = ""
    for index, item in enumerate(command):
        if item == "--requirepass" and index + 1 < len(command):
            redis_password = command[index + 1]
    if not redis_password:
        raise RuntimeError("shadow redis password is missing")
    passwords["redis"] = redis_password
    return passwords


def concurrent_consume(authorizer: psycopg.Connection, app_password: str) -> None:
    grant_id, outcome = issue(authorizer, "day84-concurrent", "clock_timestamp() + interval '180 seconds'")
    results: list[str] = []
    lock = threading.Lock()

    def worker() -> None:
        local = connect("agent_app", app_password, autocommit=False)
        try:
            result = consume(local, grant_id)
        finally:
            local.close()
        with lock:
            results.append(result)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    record(
        "concurrent-consume",
        outcome == "issued" and results.count("ok") == 1 and results.count("28000") == 7
        and status_of("day84-concurrent") == "consumed",
        {"wins": results.count("ok"), "rejected": results.count("28000")},
        "direct-function",
    )


def reset_day84_rows() -> None:
    psql(
        "delete from auth.transaction_context where grant_id in "
        "(select grant_id from auth.authorization_request where request_id like 'day84-%'); "
        "delete from auth.authorization_grant where request_id like 'day84-%'; "
        "delete from auth.authorization_request where request_id like 'day84-%'"
    )


def lifecycle(authorizer_password: str, app_password: str) -> None:
    reset_day84_rows()
    authorizer = connect("agent_authorizer", authorizer_password, autocommit=True)
    app = connect("agent_app", app_password, autocommit=False)
    try:
        boundary = authorizer.execute(
            """
            select outcome from auth.issue_memory_grant(
                gen_random_uuid(), 'day84-three-minutes', %s, %s, 'memory_create_user', 'memory', null,
                'user', false, false, null, null, null, clock_timestamp() + interval '3 minutes', %s)
            """,
            (TA, UA, PROOF),
        ).fetchone()[0]
        over = None
        try:
            authorizer.execute(
                """
                select outcome from auth.issue_memory_grant(
                    gen_random_uuid(), 'day84-over-three', %s, %s, 'memory_create_user', 'memory', null,
                    'user', false, false, null, null, null, clock_timestamp() + interval '3 minutes 1 second', %s)
                """,
                (TA, UA, PROOF),
            )
            over = "accepted"
        except psycopg.Error as exc:
            over = exc.sqlstate
        record("sql-three-minute-cap", boundary == "issued" and over == "22023",
               {"at_3_minutes": boundary, "past_3_minutes": over}, "direct-function")

        for elapsed, remaining, expect in (
            (119, 61, "ok"),
            (120, 60, "ok"),
            (121, 59, "ok"),
            (179, 1, "ok"),
            (180, 0, "28000"),
            (181, -1, "28000"),
        ):
            request_id = f"day84-elapsed-{elapsed}"
            grant_id, outcome = issue(authorizer, request_id, "clock_timestamp() + interval '180 seconds'")
            if remaining >= 0:
                psql(
                    "update auth.authorization_grant set expires_at = clock_timestamp() + "
                    f"make_interval(secs => {remaining}) where grant_id = '{grant_id}'"
                )
            else:
                psql(
                    "update auth.authorization_grant set expires_at = clock_timestamp() - interval '1 second' "
                    f"where grant_id = '{grant_id}'"
                )
            result = consume(app, grant_id)
            record(
                f"elapsed-{elapsed}",
                outcome == "issued" and result == expect and status_of(request_id) == ("consumed" if expect == "ok" else "issued"),
                {"consume": result, "grant": status_of(request_id)},
                "direct-function",
            )

        alive_id, _outcome = issue(authorizer, "day84-alive-reuse", "clock_timestamp() + interval '180 seconds'")
        before = psql(f"select expires_at::text from auth.authorization_grant where grant_id = '{alive_id}'")
        reused_id, reused = issue(authorizer, "day84-alive-reuse", "clock_timestamp() + interval '180 seconds'")
        after = psql(f"select expires_at::text from auth.authorization_grant where grant_id = '{alive_id}'")
        record("reused-live-grant-does-not-extend", reused == "reused" and reused_id == alive_id and before == after,
               {"outcome": reused, "same_expiry": before == after}, "direct-function")

        expired_id, _outcome = issue(authorizer, "day84-expired-reuse", "clock_timestamp() + interval '180 seconds'")
        psql(f"update auth.authorization_grant set expires_at = clock_timestamp() - interval '1 second' where grant_id = '{expired_id}'")
        refreshed_id, refreshed = issue(authorizer, "day84-expired-reuse", "clock_timestamp() + interval '60 seconds'")
        refreshed_future = psql(
            f"select expires_at > clock_timestamp() from auth.authorization_grant where grant_id = '{expired_id}'"
        )
        record("reused-expired-grant-refreshes-inside-retry-window",
               refreshed == "reused" and refreshed_id == expired_id and refreshed_future == "t",
               {"outcome": refreshed, "future": refreshed_future}, "direct-function")

        window_id, _outcome = issue(authorizer, "day84-fifteen", "clock_timestamp() + interval '60 seconds'")
        psql("update auth.authorization_request set created_at = clock_timestamp() - interval '15 minutes' where request_id = 'day84-fifteen'")
        try:
            _ignored, fifteen = issue(authorizer, "day84-fifteen", "clock_timestamp() + interval '60 seconds'")
        except psycopg.Error as exc:
            fifteen = exc.sqlstate or "error"
        record("retry-window-15-minutes", fifteen == "terminated" and status_of("day84-fifteen") == "terminated" and window_id == window_id,
               {"outcome": fifteen, "grant": status_of("day84-fifteen")}, "direct-function")

        revoked_id, _outcome = issue(authorizer, "day84-revoked", "clock_timestamp() + interval '60 seconds'")
        authorizer.execute("select auth.revoke_unconsumed_grant(%s)", (revoked_id,))
        revoked_again_id, revoked_again = issue(authorizer, "day84-revoked", "clock_timestamp() + interval '60 seconds'")
        record("revoked-keeps-request", revoked_again == "revoked" and revoked_again_id == revoked_id,
               {"outcome": revoked_again}, "direct-function")

        consumed_id, _outcome = issue(authorizer, "day84-consumed", "clock_timestamp() + interval '60 seconds'")
        consumed = consume(app, consumed_id)
        consumed_again_id, consumed_again = issue(authorizer, "day84-consumed", "clock_timestamp() + interval '60 seconds'")
        record("consumed-does-not-reissue", consumed == "ok" and consumed_again == "consumed" and consumed_again_id == consumed_id,
               {"outcome": consumed_again}, "direct-function")
        concurrent_consume(authorizer, app_password)
    finally:
        authorizer.close()
        app.close()


def fail_closed(app_password: str, authorizer_password: str) -> None:
    authorizer = connect("agent_authorizer", authorizer_password, autocommit=True)
    grant_id, _outcome = issue(authorizer, "day84-fail-closed", "clock_timestamp() + interval '60 seconds'")
    authorizer.close()
    pool = ConnectionPool(
        f"host=127.0.0.1 port={PG_PORT} dbname={DB} user=agent_app password={app_password} connect_timeout=5",
        connection_class=FailClosedConnection, reset=release_authorization_failure,
        min_size=1, max_size=1, timeout=10, open=True, kwargs={"row_factory": tuple_row, "autocommit": False},
    )
    sqlstate = None
    followed = None
    checkout_closed = None
    try:
        try:
            with pool.connection() as connection:
                try:
                    with connection.transaction():
                        connection.execute("select auth.consume_grant(%s, %s)", (grant_id, "b" * 43))
                except psycopg.Error as exc:
                    sqlstate = exc.sqlstate
                try:
                    connection.execute("select current_setting('app.tenant_id', true)")
                    followed = "continued"
                except AuthorizationTransactionFailed:
                    followed = "AuthorizationTransactionFailed"
        except AuthorizationTransactionFailed:
            checkout_closed = "commit-rejected"
        with pool.connection() as fresh:
            fresh.execute("select set_config('app.tenant_id', 'stale', true)")
            fresh.rollback()
            value = fresh.execute("select current_setting('app.tenant_id', true)").fetchone()[0]
            record(
                "savepoint-and-pool-reset",
                sqlstate == "28000" and followed == "AuthorizationTransactionFailed"
                and checkout_closed == "commit-rejected" and not value
                and status_of("day84-fail-closed") == "issued",
                {"sqlstate": sqlstate, "follow": followed, "checkout": checkout_closed, "next_guc": value},
                "direct-function",
            )
    finally:
        pool.close()


def production_snapshot() -> dict[str, object]:
    env = {}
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
    assert int(connection.info.port) == 5432 and connection.info.dbname == "enterprise"
    connection.execute("set default_transaction_read_only = on")
    tables = (
        "agent.memory_item", "agent.memory_audit", "agent.checkpoints", "agent.checkpoint_blobs",
        "agent.checkpoint_writes", "agent.thread_run", "agent.knowledge_document", "agent.knowledge_chunk",
        "agent.schema_migrations", "business.contract", "business.flyway_schema_history",
    )
    counts = {table: connection.execute(f"select count(*) from {table}").fetchone()[0] for table in tables}
    identity = connection.execute("select system_identifier::text from pg_control_system()").fetchone()[0]
    policies = connection.execute(
        "select count(*) from pg_policy p join pg_class c on c.oid=p.polrelid join pg_namespace n on n.oid=c.relnamespace where n.nspname in ('agent','business')"
    ).fetchone()[0]
    auth = connection.execute("select to_regnamespace('auth')").fetchone()[0]
    connection.close()
    return {"system_identifier": identity, "counts": counts, "policy_count": policies, "auth": auth}


def main() -> int:
    if os.environ.get("POSTGRES_DB") not in {None, "", DB} or os.environ.get("POSTGRES_PORT") not in {None, "", str(PG_PORT)}:
        if os.environ.get("POSTGRES_PORT") == "5432" or os.environ.get("POSTGRES_DB") == "enterprise":
            raise RuntimeError("day84 runner is not pointed at the day83 shadow")
    shadow = bootstrap_shadow()
    internal_token = __import__("secrets").token_urlsafe(32)
    before = production_snapshot()
    lifecycle(shadow["agent_authorizer"], shadow["agent_app"])
    fail_closed(shadow["agent_app"], shadow["agent_authorizer"])
    java_env = os.environ.copy()
    java_env.update({
        "JAVA_HOME": r"D:\Program Files\Java\jdk-25.0.4.1+1",
        "ENTERPRISE_MEMORY_AUTHORIZATION_MODE": "grant",
        "POSTGRES_HOST": "127.0.0.1",
        "POSTGRES_PORT": str(PG_PORT),
        "POSTGRES_DB": DB,
        "BUSINESS_APP_PASSWORD": shadow["business_app"],
        "BUSINESS_MIGRATOR_PASSWORD": shadow["business_migrator"],
        "REDIS_HOST": "127.0.0.1",
        "REDIS_PORT": str(REDIS_PORT),
        "REDIS_PASSWORD": shadow["redis"],
        "JWT_SECRET": "day84-jwt-secret-must-be-at-least-32b",
        "JWT_ISSUER": "enterprise-agent",
        "AGENT_INTERNAL_TOKEN": internal_token,
        "ENTERPRISE_AUTH_DB_URL": f"jdbc:postgresql://127.0.0.1:{PG_PORT}/{DB}",
        "ENTERPRISE_AUTH_DB_USERNAME": "agent_authorizer",
        "ENTERPRISE_AUTH_DB_PASSWORD": shadow["agent_authorizer"],
        "ENTERPRISE_AUTH_DB_SCHEMA": "auth",
        "SERVER_PORT": JAVA,
        "AGENT_SERVICE_BASE_URL": f"http://127.0.0.1:{PYTHON}",
    })
    java_env["Path"] = r"D:\Program Files\Java\jdk-25.0.4.1+1\bin;D:\Programs\maven\apache-maven-3.9.11\bin;" + java_env.get("Path", "")
    denied = java_env.copy()
    for key in ("ENTERPRISE_AUTH_DB_URL", "ENTERPRISE_AUTH_DB_USERNAME", "ENTERPRISE_AUTH_DB_PASSWORD", "ENTERPRISE_AUTH_DB_SCHEMA"):
        denied.pop(key, None)
    denied_log = open(HERE / "day84_denied.log", "w", encoding="utf-8")
    denied_proc = subprocess.Popen(
        [r"D:\Programs\maven\apache-maven-3.9.11\bin\mvn.cmd", "-q", "spring-boot:run", "-Dspring-boot.run.profiles=dev"],
        cwd=ROOT / "backend-java", env=denied, stdout=denied_log, stderr=subprocess.STDOUT,
    )
    denied_text = ""
    deadline = time.time() + 90
    while time.time() < deadline and denied_proc.poll() is None:
        time.sleep(1)
        denied_text = (HERE / "day84_denied.log").read_text(encoding="utf-8", errors="replace")
        if "不能回退旧授权" in denied_text or "授权数据库配置不完整" in denied_text:
            break
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(denied_proc.pid)], capture_output=True)
    denied_log.close()
    deadline = time.time() + 20
    while time.time() < deadline:
        probe = socket_open(int(JAVA))
        if not probe:
            break
        time.sleep(0.2)
    record("grant-mode-missing-writer-fails-startup", "不能回退旧授权" in denied_text or "授权数据库配置不完整" in denied_text,
           {"saw_failure": "不能回退旧授权" in denied_text or "授权数据库配置不完整" in denied_text}, "real-process")

    java_log = open(HERE / "day84_java.log", "w", encoding="utf-8")
    python_log = open(HERE / "day84_python.log", "w", encoding="utf-8")
    app_log = HERE / "day84_java_app.log"
    if app_log.exists():
        app_log.unlink()
    java_env["LOGGING_FILE_NAME"] = str(app_log)
    java = subprocess.Popen(
        [r"D:\Programs\maven\apache-maven-3.9.11\bin\mvn.cmd", "-q", "spring-boot:run", "-Dspring-boot.run.profiles=dev"],
        cwd=ROOT / "backend-java", env=java_env, stdout=java_log, stderr=subprocess.STDOUT,
    )
    python_env = os.environ.copy()
    python_env.update({
        "APP_ENV": "dev", "ENTERPRISE_INFRA_ENABLED": "true", "MEMORY_AUTHORIZATION_MODE": "grant",
        "JAVA_BASE_URL": f"http://127.0.0.1:{JAVA}", "POSTGRES_HOST": "127.0.0.1", "POSTGRES_PORT": str(PG_PORT),
        "POSTGRES_DB": DB, "AGENT_APP_USER": "agent_app", "AGENT_APP_PASSWORD": shadow["agent_app"],
        "AGENT_MIGRATOR_USER": "agent_migrator", "AGENT_MIGRATOR_PASSWORD": shadow["agent_migrator"],
        "REDIS_HOST": "127.0.0.1", "REDIS_PORT": str(REDIS_PORT), "REDIS_PASSWORD": shadow["redis"],
        "AGENT_INTERNAL_TOKEN": internal_token,
    })
    python = subprocess.Popen(
        [str(ROOT / "agent-python" / ".venv" / "Scripts" / "python.exe"), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", PYTHON],
        cwd=ROOT / "agent-python", env=python_env, stdout=python_log, stderr=subprocess.STDOUT,
    )
    try:
        java_up = False
        python_up = False
        for _ in range(180):
            if java.poll() is not None:
                break
            java_text = ""
            for path in (HERE / "day84_java_app.log", HERE / "day84_java.log"):
                if path.exists():
                    java_text += path.read_text(encoding="utf-8", errors="replace")
            python_text = (HERE / "day84_python.log").read_text(encoding="utf-8", errors="replace") if (HERE / "day84_python.log").exists() else ""
            if "memory authorization mode=grant" in java_text and http("GET", f"http://127.0.0.1:{JAVA}/api/auth/login")[0] in {200, 401, 403, 404, 405}:
                java_up = True
            if "memory authorization mode=grant" in python_text and http("GET", f"http://127.0.0.1:{PYTHON}/api/v1/health")[0] == 200:
                python_up = True
            if java_up and python_up:
                break
            time.sleep(1)
        java_text = ""
        for path in (HERE / "day84_java_app.log", HERE / "day84_java.log"):
            if path.exists():
                java_text += path.read_text(encoding="utf-8", errors="replace")
        python_text = (HERE / "day84_python.log").read_text(encoding="utf-8", errors="replace")
        record("processes-started-in-grant-mode", java_up and python_up and java.poll() is None and "memory authorization mode=grant" in java_text and "memory authorization mode=grant" in python_text,
               {"java": java_up, "python": python_up, "java_exit": java.poll()}, "real-process")
        if not (java_up and python_up):
            raise RuntimeError("grant mode processes did not start")
        status, payload = http("POST", f"http://127.0.0.1:{JAVA}/api/auth/login",
                               {"tenantCode": "day83a", "username": "ada", "password": "day83-password"})
        token = payload["data"]["token"]
        bob_status, bob_payload = http("POST", f"http://127.0.0.1:{JAVA}/api/auth/login",
                                       {"tenantCode": "day83a", "username": "bob", "password": "day83-password"})
        cara_status, cara_payload = http("POST", f"http://127.0.0.1:{JAVA}/api/auth/login",
                                         {"tenantCode": "day83a", "username": "cara", "password": "day83-password"})
        dave_status, dave_payload = http("POST", f"http://127.0.0.1:{JAVA}/api/auth/login",
                                         {"tenantCode": "day83b", "username": "dave", "password": "day83-password"})
        ada = token
        bob = bob_payload["data"]["token"]
        cara = cara_payload["data"]["token"]
        dave = dave_payload["data"]["token"]

        def api(method: str, path: str, bearer: str, body: object | None = None, request_id: str | None = None) -> tuple[int, object]:
            headers = {"Authorization": f"Bearer {bearer}"}
            if request_id:
                headers["X-Request-ID"] = request_id
            return http(method, f"http://127.0.0.1:{JAVA}{path}", body, headers)

        created, created_body = api("POST", "/api/v1/agent/memories", ada, {
            "scope": "user", "memoryType": "preference", "content": "day84 memory",
        }, "day84-create")
        memory_id = created_body.get("data", {}).get("id") if isinstance(created_body, dict) else None
        record("http-create", created == 200 and status_of("day84-create") == "consumed",
               {"http": created, "grant": status_of("day84-create")}, "real-http")
        read_status, read_body = api("GET", f"/api/v1/agent/memories/{memory_id}", ada, request_id="day84-read")
        record("http-read", read_status == 200 and isinstance(read_body, dict) and read_body.get("data", {}).get("content") == "day84 memory",
               {"http": read_status}, "real-http")
        updated, updated_body = api("PUT", f"/api/v1/agent/memories/{memory_id}", ada, {
            "expectedVersion": 1, "content": "day84 memory updated",
        }, "day84-update")
        record("http-update", updated == 200 and isinstance(updated_body, dict) and updated_body.get("data", {}).get("version") == 2,
               {"http": updated}, "real-http")
        cross_user, _body = api("GET", f"/api/v1/agent/memories/{memory_id}", bob, request_id="day84-cross-user")
        record("http-cross-user", cross_user == 404, {"http": cross_user, "grant": status_of("day84-cross-user")}, "real-http")
        shared, shared_body = api("POST", "/api/v1/agent/memories", ada, {
            "scope": "tenant", "memoryType": "organization_practice", "content": "day84 shared",
        }, "day84-shared")
        shared_id = shared_body.get("data", {}).get("id") if isinstance(shared_body, dict) else None
        foreign, _body = api("GET", f"/api/v1/agent/memories/{shared_id}", dave, request_id="day84-cross-tenant")
        ordinary, _body = api("GET", "/api/v1/agent/memories?scope=tenant", cara, request_id="day84-ordinary")
        record("http-cross-tenant", shared == 200 and foreign == 404 and ordinary == 403 and status_of("day84-ordinary") == "absent",
               {"shared": shared, "foreign": foreign, "ordinary": ordinary}, "real-http")
        denied_manage, _body = api("POST", "/api/v1/agent/memories", cara, {
            "scope": "tenant", "memoryType": "organization_practice", "content": "nope",
        }, "day84-no-permission")
        record("http-no-permission", denied_manage == 403 and status_of("day84-no-permission") == "absent",
               {"http": denied_manage}, "real-http")
        version = psql(f"select version from agent.memory_item where id = '{memory_id}'")
        conflict, _body = api("PUT", f"/api/v1/agent/memories/{memory_id}", ada, {
            "expectedVersion": 99, "content": "rollback",
        }, "day84-rollback")
        record("http-rollback", conflict == 409 and psql(f"select version from agent.memory_item where id = '{memory_id}'") == version
               and status_of("day84-rollback") == "issued",
               {"http": conflict, "grant": status_of("day84-rollback")}, "real-http")
        rows = psql("select count(*) from agent.memory_item")
        again, again_body = api("POST", "/api/v1/agent/memories", ada, {
            "scope": "user", "memoryType": "preference", "content": "again",
        }, "day84-create")
        record("http-consumed-does-not-rewrite", again == 409 and psql("select count(*) from agent.memory_item") == rows
               and status_of("day84-create") == "consumed",
               {"http": again, "message": None if not isinstance(again_body, dict) else again_body.get("message")}, "real-http")
        replay = consume(connect("agent_app", shadow["agent_app"], autocommit=True),
                         psql("select grant_id::text from auth.authorization_request where request_id = 'day84-create'"),
                         PROOF)
        record("http-grant-replay", replay == "28000" and status_of("day84-create") == "consumed",
               {"sqlstate": replay}, "direct-function-after-real-http")
        record("login-tokens", status == 200 and bob_status == 200 and cara_status == 200 and dave_status == 200,
               {"ada": status}, "real-http")
    except Exception as exc:
        record("http-run-error", False, {"error": type(exc).__name__}, "real-http")
    finally:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(java.pid)], capture_output=True)
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(python.pid)], capture_output=True)
        java_log.close()
        python_log.close()
    after = production_snapshot()
    report = {
        "shadow_postgres": {"container": "enterprise-agent-day83-auth-shadow", "port": PG_PORT, "database": DB},
        "shadow_redis": {"container": "enterprise-agent-day83-redis-shadow", "port": REDIS_PORT},
        "production_before": before,
        "production_after": after,
        "production_unchanged": before == after,
        "results": RESULTS,
    }
    (HERE / "day84_results.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(json.dumps({
        "passed": sum(1 for item in RESULTS if item["passed"]),
        "failed": [item["id"] for item in RESULTS if not item["passed"]],
        "production_unchanged": before == after,
    }))
    return 0 if before == after and all(item["passed"] for item in RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
