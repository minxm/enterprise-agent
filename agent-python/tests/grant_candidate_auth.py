"""Apply the isolated candidate confirm Grant draft to it_day105 only."""

from __future__ import annotations

from pathlib import Path

from psycopg import Connection

from app.persistence.migrate import _split_sql

AUTH_SQL = (
    Path(__file__).resolve().parents[2]
    / "database"
    / "postgres"
    / "migrations"
    / "authorization"
    / "013_memory_candidate_confirm_grant.sql"
)


def apply_isolated_candidate_confirm_grant(admin_conninfo: str, database: str, port: int) -> None:
    if database != "it_day105" or port != 55610:
        raise RuntimeError("候选确认 Grant 草案只应用到隔离库 it_day105 的 55610 端口")
    script = AUTH_SQL.read_text(encoding="utf-8")
    with Connection.connect(admin_conninfo, autocommit=True) as admin:
        current = admin.execute("select current_database()").fetchone()
        if current is None or current[0] != "it_day105":
            raise RuntimeError("候选确认 Grant 草案拒绝非隔离库")
        admin.execute("select set_config('auth.migration_confirm', 'formal-authorization-draft', false)")
        for statement in _split_sql(script):
            admin.execute(statement)
