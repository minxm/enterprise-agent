"""The Day100-102 Shadow runners follow the Day103 runtime budget instead of fixed waits."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import run_day100_chat_hold
import run_day100_shutdown as day100
import run_day101_sql_timeout as day101
import run_day102_db_budget as day102
import shadow_budget
from app.core.config import Settings
from app.core.runtime_budget import compute_runtime_budget

TESTS = Path(__file__).resolve().parent
RUNNERS = (
    "run_day100_shutdown.py",
    "run_day100_chat_hold.py",
    "run_day101_sql_timeout.py",
    "run_day102_db_budget.py",
)


def _base_env(**overrides: str) -> dict[str, str]:
    return day100.python_env("app-secret", "redis-secret", java_timeout="5", chat_timeout="8", pre_consume="0", hold="0", **overrides)


def test_runners_do_not_write_a_fixed_worker_wait():
    for name in RUNNERS:
        text = (TESTS / name).read_text(encoding="utf-8")
        assert not re.search(r"KNOWLEDGE_QA_WORKER_JOIN_SECONDS\"\s*:", text), name
        assert not re.search(r"join_seconds\s*=\s*\"\d", text), name
        assert not re.search(r"join_seconds\s*=\s*overrides", text), name


def test_default_runner_environment_leaves_the_wait_to_the_application():
    env = _base_env()
    assert shadow_budget.JOIN_KEY not in env
    assert env["AGENT_DISABLE_DOTENV"] == "1"
    budget = shadow_budget.budget_for_env(env)
    assert budget.configured_wait_seconds is None
    assert budget.effective_wait_seconds == 47
    assert budget.graph_wall_seconds == 32


def test_runner_budget_is_the_application_budget():
    env = _base_env()
    settings = Settings(
        _env_file=None,
        embedding_timeout_seconds=float(env["EMBEDDING_TIMEOUT_SECONDS"]),
        chat_timeout_seconds=float(env["CHAT_TIMEOUT_SECONDS"]),
        java_timeout_seconds=float(env["JAVA_TIMEOUT_SECONDS"]),
    )
    app_budget = compute_runtime_budget(settings, settings.knowledge_qa_worker_join_seconds)
    assert shadow_budget.budget_for_env(env) == app_budget


@pytest.mark.parametrize("legacy", ["8", "12", "16", "20"])
def test_the_old_fixed_waits_are_refused(legacy):
    with pytest.raises(shadow_budget.IncompatibleWait, match="小于所需的停机等待"):
        _base_env(join_seconds=legacy)


def test_an_explicit_wait_at_the_requirement_is_accepted_and_below_it_is_not():
    env = _base_env()
    assert shadow_budget.explicit_worker_wait(env, 47).effective_wait_seconds == 47
    assert shadow_budget.explicit_worker_wait(env, 60).configured_wait_seconds == 60
    with pytest.raises(shadow_budget.IncompatibleWait):
        shadow_budget.explicit_worker_wait(env, 46.9)


def test_a_total_deadline_above_the_stream_cap_is_still_refused():
    env = _base_env()
    env["CHAT_TIMEOUT_SECONDS"] = "170"
    with pytest.raises(shadow_budget.IncompatibleWait, match="超过上限"):
        shadow_budget.budget_for_env(env)


def test_reranker_adds_its_timeout_to_the_wait():
    env = _base_env()
    plain = shadow_budget.budget_for_env(env)
    env.update({"RERANKER_ENABLED": "true", "RERANKER_TIMEOUT_SECONDS": "20"})
    reranked = shadow_budget.budget_for_env(env)
    assert reranked.graph_wall_seconds == plain.graph_wall_seconds + 20
    assert reranked.required_wait_seconds == plain.required_wait_seconds + 20


def test_day101_and_day102_environments_use_the_derived_wait():
    first = day101.env_for("app", "redis", statement="1000", lock="800", idle="1500")
    second = day102.env_for("app", "redis")
    for env in (first, second):
        assert shadow_budget.JOIN_KEY not in env
        assert shadow_budget.budget_for_env(env).effective_wait_seconds == 47


def test_chat_hold_runner_reuses_the_shared_environment():
    assert run_day100_chat_hold.day100 is day100


def test_report_compares_the_logged_budget_with_the_runner_budget():
    budget = shadow_budget.budget_for_env(_base_env())
    log = "INFO knowledge qa runtime budget " + budget.summary() + "\nother line\n"
    report = shadow_budget.shutdown_report(budget, scenario="x", log_text=log, actual_seconds=3.21, exited=True)
    assert report["application_budget_matches_runner"] is True
    assert report["graph_wall_seconds"] == 32
    assert report["required_wait_seconds"] == 47
    assert report["worker_wait_seconds"] == 47
    assert report["worker_wait_source"] == "derived"
    assert report["actual_shutdown_seconds"] == 3.21
    assert report["within_worker_wait_plus_close"] is True


def test_report_flags_a_different_logged_budget_and_a_missing_one():
    budget = shadow_budget.budget_for_env(_base_env())
    other = budget.summary().replace("worker_wait=47s", "worker_wait=12s")
    mismatch = shadow_budget.shutdown_report(
        budget, scenario="x", log_text="knowledge qa runtime budget " + other, actual_seconds=1, exited=True
    )
    assert mismatch["application_budget_matches_runner"] is False
    missing = shadow_budget.shutdown_report(budget, scenario="x", log_text="", actual_seconds=1, exited=True)
    assert missing["application_budget_matches_runner"] is False


def test_report_marks_a_process_that_did_not_exit_in_time():
    budget = shadow_budget.budget_for_env(_base_env())
    still_running = shadow_budget.shutdown_report(budget, scenario="x", log_text="", actual_seconds=500, exited=False)
    assert still_running["within_worker_wait_plus_close"] is False


LEGACY_RUNNERS = (
    "run_day93_shadow.py",
    "run_day94_shutdown.py",
    "run_day95_shutdown.py",
    "run_day96_shutdown.py",
    "run_day97_shutdown.py",
    "run_day98_shutdown.py",
    "run_day99_grant_loss.py",
)


def test_day93_to_day99_do_not_assign_a_fixed_worker_wait():
    for name in LEGACY_RUNNERS:
        text = (TESTS / name).read_text(encoding="utf-8")
        assert "ROOT / \".env\"" not in text, name
        assert not re.search(r"KNOWLEDGE_QA_WORKER_JOIN_SECONDS\"\s*:", text), name


def test_day99_timeouts_derive_the_application_wait():
    env = {
        "EMBEDDING_TIMEOUT_SECONDS": "2",
        "CHAT_TIMEOUT_SECONDS": "2",
        "JAVA_TIMEOUT_SECONDS": "5",
        "RERANKER_ENABLED": "false",
        "KNOWLEDGE_QA_WORKER_JOIN_SECONDS": "20",
    }
    budget = shadow_budget.finalize_env(env)
    assert shadow_budget.JOIN_KEY not in env
    assert env["AGENT_DISABLE_DOTENV"] == "1"
    assert budget.graph_wall_seconds == 24
    assert budget.required_wait_seconds == 39
    assert budget.effective_wait_seconds == 39
    assert budget.configured_wait_seconds is None


def test_production_database_observation_stays_unknown_without_a_connection():
    assert shadow_budget.production_database_observation() == "unknown"
    target: dict[str, object] = {"production_unchanged": True}
    before = {"env_file_read": False, "database_connected": False, "containers": {"a": 1}}
    stable = shadow_budget.apply_production_observation(target, before, dict(before))
    assert stable is True
    assert target["production_database_observation"] == "unknown"
    assert "production_unchanged" not in target
