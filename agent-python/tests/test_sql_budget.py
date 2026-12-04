import pytest
from pydantic import ValidationError
from psycopg.errors import QueryCanceled

from app.core.config import Settings
from app.persistence.authorization_transaction import _CONSUME
from app.persistence.sql_budget import SessionBudget, controlled_statement_sleep, timeout_ms


def test_session_options_carry_all_three_limits():
    options = SessionBudget(1000, 800, 1500).options()
    assert "statement_timeout=1000" in options
    assert "lock_timeout=800" in options
    assert "idle_in_transaction_session_timeout=1500" in options
    assert "search_path=agent" in options


def test_timeout_text_parses_milliseconds():
    assert timeout_ms("10000ms") == 10000
    assert timeout_ms("1s") == 1000
    assert timeout_ms("800ms") == 800
    assert timeout_ms("0") == 0


def test_request_budget_cannot_be_shorter_than_one_statement():
    with pytest.raises(ValidationError):
        Settings(postgres_statement_timeout_ms=10_000, postgres_request_budget_ms=1_000)


def test_statement_timeout_rejects_disabled_and_unbounded_values():
    with pytest.raises(ValidationError):
        Settings(postgres_statement_timeout_ms=0)
    with pytest.raises(ValidationError):
        Settings(postgres_statement_timeout_ms=60_000)
    with pytest.raises(ValidationError):
        Settings(postgres_statement_timeout_ms=1000, postgres_lock_timeout_ms=5000)


def test_query_cancel_is_not_an_authorization_consume():
    assert QueryCanceled().sqlstate == "57014"
    assert _CONSUME.search("select pg_sleep(1)") is None
    assert _CONSUME.search("select auth.consume_grant(%s, %s)")


def test_unset_delay_does_not_touch_the_connection(monkeypatch):
    monkeypatch.delenv("DAY101_RETRIEVAL_SLEEP_SECONDS", raising=False)

    class Executor:
        def execute(self, query, params=None):
            raise AssertionError(query)

    controlled_statement_sleep(Executor(), "DAY101_RETRIEVAL_SLEEP_SECONDS")
