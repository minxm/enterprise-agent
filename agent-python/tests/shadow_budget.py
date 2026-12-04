"""Shadow-runner view of the Day103 runtime budget.

The Day100-102 runners used to write ``KNOWLEDGE_QA_WORKER_JOIN_SECONDS`` as a
fixed 8, 12, 16 or 20 seconds. Day103 made the shutdown wait a function of the
request budget, and the application now refuses a start with a smaller value.
These helpers let a runner reuse the application's own arithmetic instead of
repeating it:

* ``budget_for_env`` reads the same environment variables the application reads,
  takes missing values from the ``Settings`` defaults, and calls
  ``app.core.runtime_budget.validate_runtime_budget``. No formula lives here.
* ``derive_worker_wait`` removes any fixed wait from the environment so the
  application derives it. A runner never needs to choose a number.
* ``explicit_worker_wait`` sets a value only when it passes the same validation.
  A test probe may shorten a deadline through ``DAY103_GRAPH_WALL_MS``; nothing
  in this module can relax the production limits.
* ``shutdown_report`` puts graph_wall, required_wait, worker_wait and the wait
  that actually happened side by side, and checks that the budget the
  application logged at startup is the one computed here.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("AGENT_DISABLE_DOTENV", "1")  # importing app.core.config must not read the real .env
_APP_ROOT = Path(__file__).resolve().parents[1]
if str(_APP_ROOT) not in sys.path:
    sys.path.insert(0, str(_APP_ROOT))

from app.core.config import Settings  # noqa: E402
from app.core.runtime_budget import (  # noqa: E402
    INFRA_CLOSE_SECONDS,
    RuntimeBudget,
    validate_runtime_budget,
)

JOIN_KEY = "KNOWLEDGE_QA_WORKER_JOIN_SECONDS"
_FIELDS = (
    ("embedding_timeout_seconds", "EMBEDDING_TIMEOUT_SECONDS", float),
    ("chat_timeout_seconds", "CHAT_TIMEOUT_SECONDS", float),
    ("reranker_timeout_seconds", "RERANKER_TIMEOUT_SECONDS", float),
    ("postgres_request_budget_ms", "POSTGRES_REQUEST_BUDGET_MS", int),
    ("java_timeout_seconds", "JAVA_TIMEOUT_SECONDS", float),
)
_TRUE = {"1", "true", "yes", "on"}
_LOGGED = re.compile(r"knowledge qa runtime budget (?P<body>.+)")


class IncompatibleWait(RuntimeError):
    """A runner asked for a shutdown wait the Day103 contract refuses."""


def settings_view(env: dict[str, str]) -> SimpleNamespace:
    """The fields the budget needs, with application defaults for anything unset."""
    values: dict[str, object] = {}
    for field, key, kind in _FIELDS:
        raw = (env.get(key) or "").strip()
        values[field] = Settings.model_fields[field].default if not raw else kind(raw)
    raw_enabled = (env.get("RERANKER_ENABLED") or "").strip().lower()
    values["reranker_enabled"] = (
        Settings.model_fields["reranker_enabled"].default if not raw_enabled else raw_enabled in _TRUE
    )
    return SimpleNamespace(**values)


def configured_wait(env: dict[str, str]) -> float | None:
    raw = (env.get(JOIN_KEY) or "").strip()
    return float(raw) if raw else None


def budget_for_env(env: dict[str, str]) -> RuntimeBudget:
    """Validate the environment the way application startup does, or raise IncompatibleWait."""
    try:
        return validate_runtime_budget(settings_view(env), configured_wait(env))
    except ValueError as exc:
        raise IncompatibleWait(str(exc)) from exc


def derive_worker_wait(env: dict[str, str]) -> RuntimeBudget:
    """Drop any fixed wait so the application derives it from the budget."""
    env.pop(JOIN_KEY, None)
    return budget_for_env(env)


def explicit_worker_wait(env: dict[str, str], seconds: float) -> RuntimeBudget:
    """Set an explicit wait. Raises unless the Day103 validation accepts it."""
    env[JOIN_KEY] = f"{seconds:g}"
    return budget_for_env(env)


def logged_budget(log_text: str) -> dict[str, str]:
    """The ``key=value`` pairs of the budget line the application wrote at startup."""
    match = _LOGGED.search(log_text)
    if match is None:
        return {}
    pairs: dict[str, str] = {}
    for item in match.group("body").split():
        if "=" in item:
            key, value = item.split("=", 1)
            pairs[key] = value
    return pairs


def shutdown_report(
    budget: RuntimeBudget,
    *,
    scenario: str,
    log_text: str,
    actual_seconds: float,
    exited: bool,
) -> dict[str, object]:
    logged = logged_budget(log_text)
    expected = {
        "graph_wall": f"{budget.graph_wall_seconds:g}s",
        "required_wait": f"{budget.required_wait_seconds:g}s",
        "worker_wait": f"{budget.effective_wait_seconds:g}s",
    }
    matches = bool(logged) and all(logged.get(key) == value for key, value in expected.items())
    return {
        "scenario": scenario,
        "graph_wall_seconds": budget.graph_wall_seconds,
        "required_wait_seconds": budget.required_wait_seconds,
        "worker_wait_seconds": budget.effective_wait_seconds,
        "worker_wait_source": "explicit" if budget.configured_wait_seconds is not None else "derived",
        "logged_by_application": {key: logged.get(key) for key in expected},
        "application_budget_matches_runner": matches,
        "actual_shutdown_seconds": round(actual_seconds, 3),
        "process_exited": exited,
        "within_worker_wait_plus_close": exited and actual_seconds <= budget.effective_wait_seconds + INFRA_CLOSE_SECONDS,
    }


PRODUCTION_CONTAINERS = ("enterprise-agent-postgres-1", "enterprise-agent-redis-1", "enterprise-agent-minio-1")
_EXITS: list[dict[str, object]] = []


def finalize_env(env: dict[str, str]) -> RuntimeBudget:
    """Disable dotenv, drop any inherited fixed wait, and validate the derived budget.

    The child must not read the repository-root ``.env``. An inherited
    ``KNOWLEDGE_QA_WORKER_JOIN_SECONDS`` is removed so startup derives the wait.
    """
    env["AGENT_DISABLE_DOTENV"] = "1"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return derive_worker_wait(env)


def budget_record(budget: RuntimeBudget) -> dict[str, object]:
    return {
        "graph_wall_seconds": budget.graph_wall_seconds,
        "required_wait_seconds": budget.required_wait_seconds,
        "worker_wait_seconds": budget.effective_wait_seconds,
        "worker_wait_source": "explicit" if budget.configured_wait_seconds is not None else "derived",
        "embedding_seconds": budget.embedding_seconds,
        "chat_seconds": budget.chat_seconds,
        "sql_seconds": budget.sql_seconds,
        "ticket_seconds": budget.ticket_seconds,
    }


def production_container_observation() -> dict[str, object]:
    """Docker identity of the production containers. This does not open a database.

    ``docker inspect`` shows whether a container was restarted or replaced. It
    says nothing about rows inside PostgreSQL, so callers must keep the database
    observation separate and unknown.
    """
    containers: dict[str, object] = {}
    for name in PRODUCTION_CONTAINERS:
        completed = subprocess.run(
            [
                "docker",
                "inspect",
                "-f",
                "{{.Id}}|{{.State.Status}}|{{.State.StartedAt}}|{{.RestartCount}}|{{.Image}}",
                name,
            ],
            capture_output=True,
            text=True,
            errors="replace",
        )
        if completed.returncode != 0:
            containers[name] = {"present": False}
            continue
        identifier, status, started, restarts, image = completed.stdout.strip().split("|")
        containers[name] = {
            "id": identifier[:12],
            "status": status,
            "started_at": started,
            "restart_count": int(restarts),
            "image": image[:19],
        }
    return {"env_file_read": False, "database_connected": False, "containers": containers}


def production_database_observation() -> str:
    """No shadow runner connects to the production database, so this stays unknown."""
    return "unknown"


def apply_production_observation(target: dict[str, object], before: dict[str, object], after: dict[str, object]) -> bool:
    """Record container stability and an explicit unknown for the production database."""
    stable = (
        before.get("containers") == after.get("containers")
        and before.get("database_connected") is False
        and after.get("database_connected") is False
        and before.get("env_file_read") is False
        and after.get("env_file_read") is False
    )
    target["production_container_observation"] = {
        "before": before,
        "after": after,
        "stable": stable,
        "method": "docker inspect",
        "proves": "container id, status, started_at, restart_count and image",
    }
    target["production_database_observation"] = production_database_observation()
    target.pop("production_unchanged", None)
    return stable


def await_exit(process: object, timeout: float, scenario: str) -> int:
    """Wait for a stopped process and keep the actual exit time for the result JSON."""
    started = time.monotonic()
    try:
        code = process.wait(timeout=timeout)  # type: ignore[attr-defined]
        return int(code)
    finally:
        _EXITS.append(
            {
                "scenario": scenario,
                "actual_shutdown_seconds": round(time.monotonic() - started, 3),
                "wait_timeout_seconds": timeout,
            }
        )


def take_exits() -> list[dict[str, object]]:
    items = list(_EXITS)
    _EXITS.clear()
    return items
