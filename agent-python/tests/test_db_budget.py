import threading
import time
from contextvars import copy_context

import pytest

from app.persistence.db_budget import (
    Budgeted,
    DbBudgetExhausted,
    DbBudgetUnavailable,
    budget_for_execution,
    current_request_budget,
    forget_budget,
    open_request_budget,
    remember_budget,
)


class _Raw:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, statement, params=None):
        self.statements.append(statement)
        if "pg_sleep" in statement and params and params[0] >= 1:
            raise DbBudgetExhausted("slow")
        return self


def test_sql_time_shrinks_the_budget_and_idle_time_does_not():
    raw = _Raw()

    def execute(statement, params=None):
        raw.statements.append(statement)
        if "pg_sleep" in statement:
            time.sleep(0.06)
        return raw

    raw.execute = execute  # type: ignore[method-assign]
    with open_request_budget("req-a", budget_ms=80, statement_cap_ms=50) as budget:
        first = budget.statement_timeout_ms()
        assert first <= 50
        time.sleep(0.09)
        assert budget.remaining_ms() >= 70
        Budgeted(raw, "probe").execute("select pg_sleep(%s)", (0.06,))
        assert budget.remaining_ms() < 30
        with pytest.raises(DbBudgetExhausted):
            budget.statement_timeout_ms()
        assert current_request_budget() is budget
    assert current_request_budget() is None


def test_a_copied_context_shares_the_budget_and_a_bare_thread_does_not():
    seen: dict[str, object] = {}

    def read() -> None:
        budget = current_request_budget()
        seen["token"] = None if budget is None else budget.token

    with open_request_budget("req-b", budget_ms=10_000, statement_cap_ms=1_000) as budget:
        copied = copy_context()
        bare = threading.Thread(target=read)
        bare.start()
        bare.join()
        assert seen["token"] is None
        worker = threading.Thread(target=lambda: copied.run(read))
        worker.start()
        worker.join()
        assert seen["token"] == budget.token


def test_a_second_request_does_not_keep_the_first_deadline():
    with open_request_budget("req-c", budget_ms=10_000, statement_cap_ms=1_000) as first:
        with open_request_budget("req-d", budget_ms=10_000, statement_cap_ms=1_000) as second:
            assert current_request_budget() is second
            assert first.token != second.token
        assert current_request_budget() is first


def test_each_statement_is_armed_with_the_remaining_budget():
    raw = _Raw()
    with open_request_budget("req-e", budget_ms=10_000, statement_cap_ms=1_000):
        wrapped = Budgeted(raw, "probe")
        wrapped.executemany("select pg_sleep(%s)", [(0.1,), (0.1,)])
    timeouts = [item for item in raw.statements if "statement_timeout" in item]
    sleeps = [item for item in raw.statements if "pg_sleep" in item]
    assert len(timeouts) == 2
    assert len(sleeps) == 2


def test_retry_on_the_same_budget_does_not_restore_the_cap():
    raw = _Raw()

    def execute(statement, params=None):
        raw.statements.append(statement)
        if "pg_sleep" in statement:
            time.sleep(0.07)
        return raw

    raw.execute = execute  # type: ignore[method-assign]
    with open_request_budget("req-f", budget_ms=80, statement_cap_ms=50) as budget:
        wrapped = Budgeted(raw, "probe")
        wrapped.execute("select pg_sleep(%s)", (0.07,))
        with pytest.raises(DbBudgetExhausted):
            wrapped.execute("select pg_sleep(%s)", (0.07,))
        assert budget.remaining_ms() < 50
    assert sum("pg_sleep" in item for item in raw.statements) == 1


def test_a_pool_thread_uses_the_budget_registered_for_its_execution_token():
    seen: dict[str, object] = {}
    config = {"configurable": {"__agent_execution_token": "token-a"}}
    other = {"configurable": {"__agent_execution_token": "token-b"}}

    def write(target: dict) -> None:
        with budget_for_execution(target):
            budget = current_request_budget()
            seen["token"] = None if budget is None else budget.token
            seen["request"] = None if budget is None else budget.request_id

    with open_request_budget("req-token", budget_ms=10_000, statement_cap_ms=1_000) as budget:
        remember_budget("token-a", budget)
        try:
            worker = threading.Thread(target=write, args=(config,))
            worker.start()
            worker.join()
            assert seen["token"] == budget.token
            assert seen["request"] == "req-token"
            assert current_request_budget() is budget
            worker = threading.Thread(target=write, args=(other,))
            worker.start()
            worker.join()
            assert seen["token"] is None
        finally:
            forget_budget("token-a")
    worker = threading.Thread(target=write, args=(config,))
    worker.start()
    worker.join()
    assert seen["token"] is None


def test_a_required_write_without_a_budget_is_refused_before_sql():
    raw = _Raw()
    wrapped = Budgeted(raw, "checkpoint_write", required=True)
    with pytest.raises(DbBudgetUnavailable):
        wrapped.execute("insert into checkpoints values (1)")
    assert raw.statements == []
