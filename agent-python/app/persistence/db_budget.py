"""One database deadline for a single Knowledge QA request.

PostgreSQL restarts statement_timeout at every statement. The session value
from the pool is only the cap for one statement. This budget is shared by
the business pool and the checkpoint pool. It counts time spent inside SQL,
not ticket, embedding, or chat HTTP. Each statement receives the time still
left, and never more than that cap.

LangGraph copies the current context when it submits a node or checkpoint
task (langgraph/pregel/_executor.py, BackgroundExecutor.submit). The deadline
is one mutable object, so a copied task spends the same budget. A checkpoint
write can still run on a pool thread that only has the runnable config. That
config already carries the execution token used for fencing. The service
registers this same object under that token, and the saver installs it before
SQL when the context variable is absent.

The same object also carries the whole-request wall clock (wall_ms, never
paused, created with the request). It is the only limit that covers model
HTTP, SQL, pool checkout and lock waits together. check_wall() runs before
every statement and before every model call, and the statement timeout and
pool wait are cut to what it leaves. After it expires nothing new starts.
core.runtime_budget derives wall_ms from the enabled timeouts.
"""

from __future__ import annotations

import contextvars
import logging
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

_MIN_STATEMENT_MS = 50
_EXECUTION_TOKEN_KEY = "__agent_execution_token"
_CURRENT: contextvars.ContextVar[RequestDbBudget | None] = contextvars.ContextVar(
    "knowledge_qa_db_budget",
    default=None,
)
_BY_TOKEN: dict[str, RequestDbBudget] = {}
_BY_TOKEN_GUARD = threading.Lock()


class DbBudgetExhausted(Exception):
    """No time remains for another statement."""


class RuntimeDeadlineExceeded(DbBudgetExhausted):
    """The whole-request wall clock ran out. No new model call or statement may start.

    It subclasses DbBudgetExhausted so every place that already lets the
    database budget error through (graph node, checkpoint saver, fence) lets
    this one through too.
    """


class DbBudgetUnavailable(Exception):
    """A write required this request's deadline and the thread does not have it."""


@dataclass
class RequestDbBudget:
    request_id: str
    budget_ms: int
    statement_cap_ms: int
    token: str
    created_monotonic: float
    created_wall: float
    wall_ms: int | None = None
    _lock: threading.Lock = field(init=False, repr=False)
    _consumed: float = field(init=False, default=0.0, repr=False)
    _running: int = field(init=False, default=0, repr=False)
    _slice_started: float | None = field(init=False, default=None, repr=False)

    def __post_init__(self) -> None:
        self._lock = threading.Lock()

    @property
    def deadline_wall(self) -> float:
        """Wall time only if SQL ran continuously from creation.

        HTTP and other gaps pause the clock, so this is the budget length
        added to the creation time, not the instant the budget must expire.
        """
        return self.created_wall + self.budget_ms / 1000

    def remaining_ms(self) -> int:
        with self._lock:
            consumed = self._consumed
            if self._slice_started is not None:
                consumed += time.monotonic() - self._slice_started
        return max(0, self.budget_ms - int(consumed * 1000))

    def attach(self) -> None:
        """Start or join the SQL clock. Overlapping statements share one slice."""
        with self._lock:
            if self._running == 0:
                self._slice_started = time.monotonic()
            self._running += 1

    def detach(self) -> None:
        with self._lock:
            if self._running <= 0:
                return
            self._running -= 1
            if self._running == 0 and self._slice_started is not None:
                self._consumed += time.monotonic() - self._slice_started
                self._slice_started = None

    def wall_remaining_ms(self) -> int | None:
        """Time left on the whole-request clock, or None when the request has no wall limit."""
        if self.wall_ms is None:
            return None
        spent = int((time.monotonic() - self.created_monotonic) * 1000)
        return max(0, self.wall_ms - spent)

    @property
    def wall_deadline(self) -> float | None:
        """Real wall-clock expiry. Unlike the SQL clock this never pauses."""
        if self.wall_ms is None:
            return None
        return self.created_wall + self.wall_ms / 1000

    def check_wall(self, what: str, *, minimum_ms: int = _MIN_STATEMENT_MS) -> int | None:
        """Raise before starting work when the request deadline has passed."""
        left = self.wall_remaining_ms()
        if left is not None and left < minimum_ms:
            logger.error(
                "run deadline refused what=%s request=%s token=%s thread=%s wall_ms=%s",
                what,
                self.request_id,
                self.token,
                threading.get_ident(),
                self.wall_ms,
            )
            raise RuntimeDeadlineExceeded("知识问答总时限已用完")
        return left

    def statement_timeout_ms(self) -> int:
        wall_left = self.check_wall("sql")
        remaining = self.remaining_ms()
        if remaining < _MIN_STATEMENT_MS:
            raise DbBudgetExhausted("数据库时间预算已用完")
        limit = min(self.statement_cap_ms, remaining)
        if wall_left is not None:
            limit = min(limit, wall_left)
        return limit


def current_request_budget() -> RequestDbBudget | None:
    return _CURRENT.get()


def clamp_model_seconds(seconds: float, what: str) -> float:
    """Limit one model call to what the request deadline still allows.

    Without a bound request (other agents, tools, tests) the value is returned
    unchanged. With one, an expired deadline raises before any socket opens.
    """
    budget = _CURRENT.get()
    if budget is None:
        return seconds
    left = budget.check_wall(what, minimum_ms=1)
    if left is None:
        return seconds
    return min(seconds, left / 1000)


def clamp_checkout_seconds(seconds: float, what: str) -> float:
    """Limit a pool checkout or lock wait to the request deadline."""
    budget = _CURRENT.get()
    if budget is None:
        return seconds
    left = budget.check_wall(what, minimum_ms=_MIN_STATEMENT_MS)
    if left is None:
        return seconds
    return max(0.05, min(seconds, left / 1000))


@contextmanager
def open_request_budget(
    request_id: str,
    *,
    budget_ms: int,
    statement_cap_ms: int,
    wall_ms: int | None = None,
) -> Iterator[RequestDbBudget]:
    """Bind one deadline to this context. Closing it does not create another."""
    budget = RequestDbBudget(
        request_id=request_id,
        budget_ms=budget_ms,
        statement_cap_ms=statement_cap_ms,
        token=uuid.uuid4().hex[:12],
        created_monotonic=time.monotonic(),
        created_wall=time.time(),
        wall_ms=wall_ms,
    )
    token = _CURRENT.set(budget)
    logger.info(
        "db budget open request=%s token=%s thread=%s budget_ms=%s statement_cap_ms=%s created_wall=%.3f deadline_wall=%.3f "
        "run_wall_ms=%s run_deadline_wall=%s",
        budget.request_id,
        budget.token,
        threading.get_ident(),
        budget.budget_ms,
        budget.statement_cap_ms,
        budget.created_wall,
        budget.deadline_wall,
        budget.wall_ms,
        "-" if budget.wall_deadline is None else f"{budget.wall_deadline:.3f}",
    )
    try:
        yield budget
    finally:
        logger.info(
            "db budget close request=%s token=%s thread=%s remaining_ms=%s clock=sql wall_left_ms=%s",
            budget.request_id,
            budget.token,
            threading.get_ident(),
            budget.remaining_ms(),
            budget.wall_remaining_ms(),
        )
        _CURRENT.reset(token)


def reset_budget(token: contextvars.Token[RequestDbBudget | None]) -> None:
    _CURRENT.reset(token)


def remember_budget(execution_token: str, budget: RequestDbBudget) -> None:
    """Keep this request's deadline available to a checkpoint task.

    The task may run without the copied context variable. It still receives
    the execution token on its runnable config, which is the same token the
    fence lookup already trusts.
    """
    if type(execution_token) is not str or not execution_token:
        raise DbBudgetUnavailable("执行令牌不合法")
    with _BY_TOKEN_GUARD:
        _BY_TOKEN[execution_token] = budget


def forget_budget(execution_token: str) -> None:
    with _BY_TOKEN_GUARD:
        _BY_TOKEN.pop(execution_token, None)


@contextmanager
def budget_for_execution(config: object) -> Iterator[None]:
    """Install the registered deadline when this thread did not inherit it."""
    if _CURRENT.get() is not None or not isinstance(config, dict):
        yield
        return
    token = (config.get("configurable") or {}).get(_EXECUTION_TOKEN_KEY)
    if type(token) is not str:
        yield
        return
    with _BY_TOKEN_GUARD:
        budget = _BY_TOKEN.get(token)
    if budget is None:
        yield
        return
    installed = bind_budget(budget)
    logger.info(
        "db budget bound from execution token request=%s token=%s thread=%s",
        budget.request_id,
        budget.token,
        threading.get_ident(),
    )
    try:
        yield
    finally:
        reset_budget(installed)


def bind_budget(budget: RequestDbBudget) -> contextvars.Token[RequestDbBudget | None]:
    """Install a deadline already created for this request.

    Used when a node received the object through graph runtime context but the
    copied context variable is absent. The token must be reset by the caller.
    """
    active = _CURRENT.get()
    if active is not None and active is not budget:
        raise DbBudgetUnavailable("数据库预算与当前请求不一致")
    if active is budget:
        return _CURRENT.set(budget)
    return _CURRENT.set(budget)


def _arm(executor: object, phase: str, *, required: bool) -> None:
    budget = _CURRENT.get()
    if budget is None:
        if required:
            logger.error("db budget missing phase=%s thread=%s", phase, threading.get_ident())
            raise DbBudgetUnavailable("数据库预算缺失")
        return
    timeout_ms = budget.statement_timeout_ms()
    logger.info(
        "db budget sql start request=%s token=%s phase=%s thread=%s remaining_ms=%s timeout_ms=%s wall_left_ms=%s",
        budget.request_id,
        budget.token,
        phase,
        threading.get_ident(),
        budget.remaining_ms(),
        timeout_ms,
        budget.wall_remaining_ms(),
    )
    executor.execute("select set_config('statement_timeout', %s, true)", (str(timeout_ms),))  # type: ignore[attr-defined]


def _log_end(phase: str, started: float, exc: BaseException | None) -> None:
    budget = _CURRENT.get()
    if budget is None:
        return
    logger.info(
        "db budget sql end request=%s token=%s phase=%s thread=%s elapsed_ms=%s remaining_ms=%s sqlstate=%s",
        budget.request_id,
        budget.token,
        phase,
        threading.get_ident(),
        int((time.monotonic() - started) * 1000),
        budget.remaining_ms(),
        getattr(exc, "sqlstate", None) if exc is not None else None,
    )


class Budgeted:
    """Route execute and executemany through the request deadline.

    executemany is one statement per parameter row. PostgreSQL would otherwise
    restart the same timeout for every row in the batch.
    """

    def __init__(self, raw: object, phase: str, *, required: bool = False) -> None:
        self._raw = raw
        self._phase = phase
        self._required = required

    def execute(self, *args: object, **kwargs: object) -> object:
        _arm(self._raw, self._phase, required=self._required)
        budget = _CURRENT.get()
        if budget is not None:
            budget.attach()
        started = time.monotonic()
        try:
            try:
                result = self._raw.execute(*args, **kwargs)  # type: ignore[attr-defined]
            except BaseException as exc:
                _log_end(self._phase, started, exc)
                raise
            _log_end(self._phase, started, None)
            return result
        finally:
            if budget is not None:
                budget.detach()

    def executemany(self, query: object, params_seq: object) -> object:
        last = None
        for params in params_seq:  # type: ignore[operator]
            last = self.execute(query, params)
        return last

    def __getattr__(self, name: str) -> object:
        return getattr(self._raw, name)


def budgeted(raw: object, phase: str, *, required: bool = False) -> object:
    if _CURRENT.get() is None and not required:
        return raw
    return Budgeted(raw, phase, required=required)
