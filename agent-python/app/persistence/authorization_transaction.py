"""Fail closed after an authorization consume error.

PostgreSQL undoes SET and set_config when a savepoint rolls back, so the
database cannot remember that this transaction already saw a consume failure.
The marker lives on the connection object. Cursor execution and commit read it.
Returning the connection to the pool clears it, so the next checkout does not
inherit the failed transaction.
"""

from __future__ import annotations

import re

import psycopg
from psycopg import Connection, Cursor

_CONSUME = re.compile(r"\bconsume_(?:grant|run_grant|expire_grant)\s*\(", re.IGNORECASE)
_failures: dict[int, str] = {}

# consume_grant raises this for a grant that cannot be consumed.
# Password authentication is 28P01 and has to stay out of this value.
CONSUME_DENIAL_SQLSTATE = "28000"

# These states mean the session or the server is gone. They are not a prefix
# of class 08: 08007 means the commit outcome is unknown, and 08P01 is a
# protocol error. Authentication failures do not carry one of these states.
UNAVAILABLE_SQLSTATES = frozenset({"08006", "57P01", "57P02", "57P03"})


class AuthorizationTransactionFailed(RuntimeError):
    """The checkout already failed authorization and cannot continue."""

    def __init__(self, sqlstate: str) -> None:
        super().__init__("授权消费失败后，当前业务事务不能继续执行数据库操作")
        self.sqlstate = sqlstate


def authorization_failure(connection: Connection) -> str | None:
    return _failures.get(id(connection))


def release_authorization_failure(connection: Connection) -> None:
    """Pool reset hook. Business code does not call this between statements."""
    _failures.pop(id(connection), None)


def _remember(connection: Connection, exc: psycopg.Error) -> None:
    _failures.setdefault(id(connection), exc.sqlstate or "unknown")


def _reject(connection: Connection) -> None:
    sqlstate = _failures.get(id(connection))
    if sqlstate is not None:
        raise AuthorizationTransactionFailed(sqlstate)


def _query_text(query: object, connection: Connection) -> str:
    if isinstance(query, bytes):
        return query.decode("utf-8", "replace")
    if isinstance(query, str):
        return query
    as_string = getattr(query, "as_string", None)
    if as_string is not None:
        try:
            return str(as_string(connection))
        except Exception:
            return str(query)
    return str(query)


def _note_consume_failure(connection: Connection, query: object, exc: psycopg.Error) -> None:
    if _CONSUME.search(_query_text(query, connection)):
        _remember(connection, exc)


class FailClosedCursor(Cursor):
    def execute(self, query, params=None, **kwargs):
        _reject(self.connection)
        try:
            if params is None:
                return super().execute(query, **kwargs)
            return super().execute(query, params, **kwargs)
        except psycopg.Error as exc:
            _note_consume_failure(self.connection, query, exc)
            raise

    def executemany(self, query, params_seq, **kwargs):
        _reject(self.connection)
        try:
            return super().executemany(query, params_seq, **kwargs)
        except psycopg.Error as exc:
            _note_consume_failure(self.connection, query, exc)
            raise

    def stream(self, query, params=None, **kwargs):
        _reject(self.connection)
        try:
            if params is None:
                yield from super().stream(query, **kwargs)
            else:
                yield from super().stream(query, params, **kwargs)
        except psycopg.Error as exc:
            _note_consume_failure(self.connection, query, exc)
            raise


class FailClosedConnection(Connection):
    cursor_factory = FailClosedCursor

    def cursor(self, *args, **kwargs):
        _reject(self)
        return super().cursor(*args, **kwargs)

    def execute(self, query, params=None, **kwargs):
        _reject(self)
        try:
            if params is None:
                return super().execute(query, **kwargs)
            return super().execute(query, params, **kwargs)
        except psycopg.Error as exc:
            _note_consume_failure(self, query, exc)
            raise

    def commit(self) -> None:
        _reject(self)
        super().commit()

    def close(self) -> None:
        release_authorization_failure(self)
        super().close()
