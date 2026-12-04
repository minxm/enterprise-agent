"""Hold two labeled Python pools against the day83 shadow and read them back.

This does not apply a migration, write memory rows, or connect the pools to
the production database. application_name is checked as an operations label.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

import psycopg

import shadow_budget

ROOT = Path(__file__).resolve().parents[2]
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
        "(select system_identifier::text from pg_control_system())"
    ).split("|")
    if identity[0] != DB or identity[1] != "day83_admin" or identity[2] != EXPECTED_SYSTEM:
        raise RuntimeError("shadow identity does not match the day83 database")
    if identity[2] == PRODUCTION_SYSTEM:
        raise RuntimeError("refusing the production system identifier")
    return {"database": identity[0], "system_identifier": identity[2], "host_port": host_ports[0]}


def counts() -> dict[str, int]:
    memory, audit, versions = psql(
        "select (select count(*) from agent.memory_item), "
        "(select count(*) from agent.memory_audit), "
        "(select count(*) from agent.schema_migrations)"
    ).split("|")
    return {"memory_item": int(memory), "memory_audit": int(audit), "schema_migrations": int(versions)}


def activity() -> list[dict[str, str]]:
    text = psql(
        "select pid::text || '|' || usename || '|' || datname || '|' || application_name "
        "from pg_stat_activity where application_name like 'ea.py;%' order by application_name, pid"
    )
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        pid, user, database, name = line.split("|", 3)
        rows.append({"pid": pid, "usename": user, "datname": database, "application_name": name})
    return rows


def production_snapshot() -> dict[str, object]:
    """Container identity only. The production database is not opened."""
    return shadow_budget.production_container_observation()


def hold() -> None:
    from app.persistence.checkpoint import CheckpointResources
    from app.persistence.connection_identity import POOL_AGENT, POOL_CHECKPOINT, ConnectionIdentity
    from app.persistence.postgres import PostgresResources

    mode = os.environ["DAY93_MODE"]
    password = os.environ["DAY93_PASSWORD"]
    label = ConnectionIdentity(mode, os.environ.get("DAY93_BUILD", ""))
    agent_name = label.application_name(POOL_AGENT)
    checkpoint_name = label.application_name(POOL_CHECKPOINT)
    kwargs = {
        "host": "127.0.0.1",
        "port": PORT,
        "dbname": DB,
        "user": "agent_app",
        "password": password,
        "connect_timeout": 5,
    }
    probe = psycopg.connect(**kwargs)
    try:
        if probe.info.dbname != DB or int(probe.info.port) != PORT:
            raise RuntimeError("refusing a connection that is not the shadow")
        schema = probe.execute("select current_schema()").fetchone()[0]
    finally:
        probe.close()
    conninfo = (
        f"host=127.0.0.1 port={PORT} dbname={DB} user=agent_app "
        f"password={password} connect_timeout=3"
    )
    postgres = PostgresResources(conninfo, password, agent_name)
    checkpoints = CheckpointResources(conninfo, password, checkpoint_name)

    async def open_postgres() -> dict[str, object]:
        await postgres.open()
        assert postgres.pool is not None

        def inspect_pool() -> dict[str, object]:
            assert postgres.pool is not None
            with postgres.pool.connection() as first:
                with postgres.pool.connection() as second:
                    first_name = first.execute("select current_setting('application_name')").fetchone()[0]
                    second_name = second.execute("select current_setting('application_name')").fetchone()[0]
                    first_pid = first.execute("select pg_backend_pid()").fetchone()[0]
                    second_pid = second.execute("select pg_backend_pid()").fetchone()[0]
                    first_schema = first.execute("select current_schema()").fetchone()[0]
            with postgres.pool.connection() as reused:
                reused_name = reused.execute("select current_setting('application_name')").fetchone()[0]
            return {
                "names": [first_name, second_name, reused_name],
                "pids_distinct": first_pid != second_pid,
                "schema": first_schema,
            }

        return await asyncio.to_thread(inspect_pool)

    try:
        agent_check = asyncio.run(open_postgres())
        checkpoints.open()
        assert checkpoints.pool is not None
        with checkpoints.pool.connection() as first:
            with checkpoints.pool.connection() as second:
                checkpoint_names = [
                    first.execute("select current_setting('application_name') as application_name").fetchone()["application_name"],
                    second.execute("select current_setting('application_name') as application_name").fetchone()["application_name"],
                ]
                checkpoint_pids_distinct = (
                    first.execute("select pg_backend_pid()").fetchone()["pg_backend_pid"]
                    != second.execute("select pg_backend_pid()").fetchone()["pg_backend_pid"]
                )
        with checkpoints.pool.connection() as reused:
            checkpoint_names.append(
                reused.execute("select current_setting('application_name') as application_name").fetchone()["application_name"]
            )
        ready = {
            "instance_id": label.instance_id,
            "authorization_mode": label.authorization_mode,
            "build_version": label.build_version,
            "agent_name": agent_name,
            "checkpoint_name": checkpoint_name,
            "agent_names": agent_check["names"],
            "agent_pids_distinct": agent_check["pids_distinct"],
            "agent_schema": agent_check["schema"],
            "probe_schema": schema,
            "checkpoint_names": checkpoint_names,
            "checkpoint_pids_distinct": checkpoint_pids_distinct,
        }
        Path(sys.argv[2]).write_text(json.dumps(ready), encoding="utf-8")
        stop = Path(sys.argv[3])
        deadline = time.time() + 30
        while time.time() < deadline and not stop.exists():
            time.sleep(0.1)
    finally:
        checkpoints.close()
        asyncio.run(postgres.close())


def start_holder(mode: str, password: str, directory: Path) -> tuple[subprocess.Popen[str], Path, Path]:
    ready = directory / f"{mode}.json"
    stop = directory / f"{mode}.stop"
    env = os.environ.copy()
    env.update({"DAY93_MODE": mode, "DAY93_BUILD": "day93", "DAY93_PASSWORD": password})
    shadow_budget.finalize_env(env)
    process = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), "hold", str(ready), str(stop)],
        cwd=str(ROOT / "agent-python"),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return process, ready, stop


def wait_ready(process: subprocess.Popen[str], ready: Path) -> dict[str, object]:
    deadline = time.time() + 20
    while time.time() < deadline:
        if ready.exists():
            return json.loads(ready.read_text(encoding="utf-8"))
        if process.poll() is not None:
            _stdout, stderr = process.communicate()
            detail = (stderr or "").strip().splitlines()[-1:] or ["holder exited"]
            raise RuntimeError(detail[0][:240])
        time.sleep(0.1)
    process.kill()
    raise RuntimeError("holder did not open its pools")


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "hold":
        hold()
        return
    identity = assert_shadow_target()
    before = counts()
    production_before = production_snapshot()
    password = secrets.token_urlsafe(18)
    psql(f"ALTER ROLE agent_app PASSWORD '{password}'")
    directory = Path(__file__).resolve().parent / "_day93_runtime"
    if directory.exists():
        shutil.rmtree(directory)
    directory.mkdir()
    holders = [start_holder(mode, password, directory) for mode in ("legacy", "grant")]
    try:
        reports = [wait_ready(process, ready) for process, ready, _stop in holders]
        rows = activity()
        expected = {str(item["agent_name"]) for item in reports} | {str(item["checkpoint_name"]) for item in reports}
        seen = {row["application_name"] for row in rows}
        checks = {
            "holders_labeled": all(
                item["agent_names"] == [item["agent_name"], item["agent_name"], item["agent_name"]]
                and item["checkpoint_names"] == [item["checkpoint_name"], item["checkpoint_name"], item["checkpoint_name"]]
                and item["agent_pids_distinct"] is True
                and item["checkpoint_pids_distinct"] is True
                and item["agent_schema"] == "agent"
                for item in reports
            ),
            "instances_differ": reports[0]["instance_id"] != reports[1]["instance_id"],
            "modes": sorted(str(item["authorization_mode"]) for item in reports),
            "activity_covers_labels": expected <= seen,
            "activity_roles": sorted({row["usename"] for row in rows if row["application_name"] in expected}),
            "activity_databases": sorted({row["datname"] for row in rows if row["application_name"] in expected}),
            "activity_count": sum(1 for row in rows if row["application_name"] in expected),
        }
    finally:
        for _process, _ready, stop in holders:
            stop.write_text("stop", encoding="utf-8")
        for mode, (process, _ready, _stop) in zip(("legacy", "grant"), holders):
            try:
                shadow_budget.await_exit(process, 15, mode)
            except subprocess.TimeoutExpired:
                process.kill()
        shutil.rmtree(directory, ignore_errors=True)
    leftover = activity()
    leftover_names = {row["application_name"] for row in leftover}
    checks["holders_left_activity"] = expected.isdisjoint(leftover_names)
    after = counts()
    production_after = production_snapshot()
    checks["memory_unchanged"] = before == after
    checks["production_container_stable"] = shadow_budget.apply_production_observation(
        checks, production_before, production_after
    )
    checks["shutdown_exits"] = shadow_budget.take_exits()
    result = {
        "identity": identity,
        "before": before,
        "after": after,
        "reports": reports,
        "activity": [row for row in rows if row["application_name"] in expected],
        "production_before": production_before,
        "production_after": production_after,
        "checks": checks,
        "migrations_executed": [],
    }
    (ROOT / "database" / "postgres" / "migrations" / "authorization" / "day93_results.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    required = [
        checks["holders_labeled"] is True,
        checks["instances_differ"] is True,
        checks["modes"] == ["grant", "legacy"],
        checks["activity_covers_labels"] is True,
        checks["activity_roles"] == ["agent_app"],
        checks["activity_databases"] == [DB],
        checks["activity_count"] >= 4,
        checks["holders_left_activity"] is True,
        checks["memory_unchanged"] is True,
        checks["production_container_stable"] is True,
        checks["production_database_observation"] == "unknown",
    ]
    if not all(required):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
