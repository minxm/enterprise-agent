"""Day103: one wall-clock deadline per Knowledge QA request, and a shutdown wait that covers it."""

from __future__ import annotations

import itertools
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from pydantic import ValidationError

from app.agents.knowledge_qa import workers
from app.agents.knowledge_qa.service import KnowledgeQAService, history_wall_ms, request_wall_ms
from app.api.routes import internal_knowledge_qa
from app.core import runtime_budget
from app.core.config import EMBEDDING_MODEL_NAME, Settings
from app.core.runtime_budget import (
    CLEANUP_SECONDS,
    MAX_GRAPH_WALL_SECONDS,
    MAX_WORKER_WAIT_SECONDS,
    WAIT_ALLOWANCE_SECONDS,
    compute_runtime_budget,
    validate_runtime_budget,
)
from app.knowledge.embeddings import EmbeddingClient
from app.knowledge.reranker import SiliconFlowReranker
from app.models.chat import ChatClient
from app.models.http_budget import CallBudget
from app.persistence.db_budget import (
    DbBudgetExhausted,
    RuntimeDeadlineExceeded,
    clamp_checkout_seconds,
    clamp_model_seconds,
    current_request_budget,
    open_request_budget,
)
from app.persistence.fenced_saver import FencedPostgresSaver
from app.persistence.redis_client import build_redis_client


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **overrides)


def test_defaults_compute_wall_and_required_wait() -> None:
    budget = compute_runtime_budget(_settings())
    assert budget.embedding_seconds == 30
    assert budget.rerank_seconds == 0
    assert budget.chat_seconds == 60
    assert budget.sql_seconds == 10
    assert budget.graph_wall_seconds == 30 + 60 + 10 + WAIT_ALLOWANCE_SECONDS
    assert budget.required_wait_seconds == budget.graph_wall_seconds + CLEANUP_SECONDS
    assert budget.effective_wait_seconds == 125


def test_rerank_is_counted_only_when_enabled() -> None:
    off = compute_runtime_budget(_settings(reranker_timeout_seconds=40))
    on = compute_runtime_budget(_settings(reranker_enabled=True, reranker_timeout_seconds=40))
    assert off.rerank_seconds == 0
    assert on.rerank_seconds == 40
    assert on.graph_wall_seconds - off.graph_wall_seconds == 40
    assert on.effective_wait_seconds > off.effective_wait_seconds


def test_rerank_default_needs_more_than_the_old_130_second_wait() -> None:
    budget = compute_runtime_budget(_settings(reranker_enabled=True))
    assert budget.required_wait_seconds == 155
    assert budget.required_wait_seconds > 130


@pytest.mark.parametrize(
    "overrides",
    [
        {"embedding_timeout_seconds": 120, "chat_timeout_seconds": 120},
        {"embedding_timeout_seconds": 120, "chat_timeout_seconds": 60},
        {"embedding_timeout_seconds": 60, "chat_timeout_seconds": 90, "reranker_enabled": True, "reranker_timeout_seconds": 30},
        {"chat_timeout_seconds": 120, "postgres_request_budget_ms": 30_000, "postgres_statement_timeout_ms": 10_000},
    ],
)
def test_illegal_total_is_refused_when_settings_are_built(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError, match="总时限"):
        _settings(**overrides)


def test_the_largest_legal_total_equals_the_stream_cap_and_fits_the_wait() -> None:
    # 40 + 30 + 60 + 30 + 10 = 170 <= 180
    settings = _settings(
        embedding_timeout_seconds=40,
        reranker_enabled=True,
        reranker_timeout_seconds=30,
        chat_timeout_seconds=60,
        postgres_request_budget_ms=30_000,
    )
    budget = compute_runtime_budget(settings)
    assert budget.graph_wall_seconds == 170
    assert budget.required_wait_seconds == 185
    assert budget.effective_wait_seconds >= budget.graph_wall_seconds + CLEANUP_SECONDS
    exact = _settings(
        embedding_timeout_seconds=45,
        reranker_enabled=True,
        reranker_timeout_seconds=30,
        chat_timeout_seconds=65,
        postgres_request_budget_ms=30_000,
    )
    assert compute_runtime_budget(exact).graph_wall_seconds == MAX_GRAPH_WALL_SECONDS
    with pytest.raises(ValidationError):
        _settings(
            embedding_timeout_seconds=45,
            reranker_enabled=True,
            reranker_timeout_seconds=30,
            chat_timeout_seconds=65.5,
            postgres_request_budget_ms=30_000,
        )


def test_every_accepted_combination_can_drain_inside_its_wait() -> None:
    grid = itertools.product(
        (1, 30, 60, 120),
        (False, True),
        (1, 30, 120),
        (1, 60, 120),
        (3_000, 10_000, 30_000),
    )
    accepted = 0
    for embedding, rerank_on, rerank, chat, sql in grid:
        try:
            settings = _settings(
                embedding_timeout_seconds=embedding,
                reranker_enabled=rerank_on,
                reranker_timeout_seconds=rerank,
                chat_timeout_seconds=chat,
                postgres_request_budget_ms=sql,
                postgres_statement_timeout_ms=min(sql, 10_000),
            )
        except ValidationError:
            # Refused: no accepted configuration can need more than the cap.
            total = embedding + (rerank if rerank_on else 0) + chat + sql / 1000 + WAIT_ALLOWANCE_SECONDS
            assert total > MAX_GRAPH_WALL_SECONDS
            continue
        accepted += 1
        budget = compute_runtime_budget(settings)
        longest_run = embedding + (rerank if rerank_on else 0) + chat + sql / 1000 + WAIT_ALLOWANCE_SECONDS
        assert budget.effective_wait_seconds >= longest_run + CLEANUP_SECONDS
        assert budget.effective_wait_seconds <= MAX_WORKER_WAIT_SECONDS
    assert accepted > 20


def test_explicit_worker_wait_is_checked_against_the_requirement() -> None:
    assert _settings(knowledge_qa_worker_join_seconds=125).knowledge_qa_worker_join_seconds == 125
    with pytest.raises(ValidationError, match="小于所需的停机等待"):
        _settings(knowledge_qa_worker_join_seconds=124.9)
    with pytest.raises(ValidationError, match="小于所需的停机等待"):
        _settings(knowledge_qa_worker_join_seconds=130, reranker_enabled=True, reranker_timeout_seconds=60)
    with pytest.raises(ValidationError, match="不能大于"):
        _settings(knowledge_qa_worker_join_seconds=MAX_WORKER_WAIT_SECONDS + 1)
    for bad in (0, -1, float("nan"), float("inf")):
        with pytest.raises((ValidationError, ValueError)):
            _settings(knowledge_qa_worker_join_seconds=bad)


def test_validate_rejects_non_numbers_without_replacing_them() -> None:
    settings = _settings()
    for bad in (True, "130", [130]):
        with pytest.raises(ValueError):
            validate_runtime_budget(settings, bad)  # type: ignore[arg-type]


def test_worker_join_timeout_is_derived_and_never_falls_back_silently(monkeypatch) -> None:
    monkeypatch.delenv("KNOWLEDGE_QA_WORKER_JOIN_SECONDS", raising=False)
    monkeypatch.setattr(workers.settings, "knowledge_qa_worker_join_seconds", None)
    assert workers.worker_join_timeout() == compute_runtime_budget(workers.settings).effective_wait_seconds
    monkeypatch.setenv("KNOWLEDGE_QA_WORKER_JOIN_SECONDS", "0.3")
    assert workers.worker_join_timeout() == 0.3
    monkeypatch.setenv("KNOWLEDGE_QA_WORKER_JOIN_SECONDS", "not-a-number")
    with pytest.raises(ValueError):
        workers.worker_join_timeout()


def test_platform_minimum_stop_grace_adds_the_stages_that_run_after_the_wait() -> None:
    budget = compute_runtime_budget(_settings())
    assert budget.minimum_platform_stop_seconds(5) == 5 + 125 + runtime_budget.INFRA_CLOSE_SECONDS


# ---- request deadline ------------------------------------------------------


def test_wall_deadline_refuses_new_statements_and_model_calls_after_it_expires() -> None:
    with open_request_budget("wall", budget_ms=10_000, statement_cap_ms=10_000, wall_ms=300) as budget:
        assert budget.statement_timeout_ms() <= 300
        assert clamp_model_seconds(60, "chat") <= 0.3
        assert clamp_checkout_seconds(10, "pool") <= 0.3
        time.sleep(0.35)
        assert budget.wall_remaining_ms() == 0
        with pytest.raises(RuntimeDeadlineExceeded):
            budget.statement_timeout_ms()
        with pytest.raises(RuntimeDeadlineExceeded):
            clamp_model_seconds(60, "chat")
        with pytest.raises(RuntimeDeadlineExceeded):
            clamp_checkout_seconds(10, "pool")
    assert issubclass(RuntimeDeadlineExceeded, DbBudgetExhausted)


def test_wall_clock_runs_while_the_sql_clock_is_paused() -> None:
    with open_request_budget("wall", budget_ms=10_000, statement_cap_ms=10_000, wall_ms=400) as budget:
        time.sleep(0.25)
        assert budget.remaining_ms() == 10_000
        assert budget.wall_remaining_ms() <= 160


def test_without_a_bound_request_nothing_is_clamped() -> None:
    assert current_request_budget() is None
    assert clamp_model_seconds(60, "chat") == 60
    assert clamp_checkout_seconds(10, "pool") == 10
    assert CallBudget(30).seconds == 30


def test_a_request_without_wall_ms_only_has_the_sql_clock() -> None:
    with open_request_budget("sql-only", budget_ms=10_000, statement_cap_ms=1_000) as budget:
        assert budget.wall_remaining_ms() is None
        assert budget.statement_timeout_ms() == 1_000
        assert clamp_model_seconds(60, "chat") == 60


def test_concurrent_requests_have_independent_deadlines() -> None:
    seen: dict[str, tuple[int, str]] = {}
    ready = threading.Barrier(2)

    def run(name: str, wall_ms: int) -> None:
        with open_request_budget(name, budget_ms=10_000, statement_cap_ms=10_000, wall_ms=wall_ms) as budget:
            ready.wait()
            time.sleep(0.2)
            try:
                budget.statement_timeout_ms()
                seen[name] = (budget.wall_remaining_ms() or 0, "ok")
            except RuntimeDeadlineExceeded:
                seen[name] = (0, "expired")

    short = threading.Thread(target=run, args=("short", 100))
    long = threading.Thread(target=run, args=("long", 5_000))
    short.start()
    long.start()
    short.join(5)
    long.join(5)
    assert seen["short"][1] == "expired"
    assert seen["long"][1] == "ok"
    assert current_request_budget() is None


def test_new_requests_do_not_inherit_a_previous_deadline() -> None:
    with open_request_budget("first", budget_ms=10_000, statement_cap_ms=10_000, wall_ms=100):
        time.sleep(0.15)
    with open_request_budget("second", budget_ms=10_000, statement_cap_ms=10_000, wall_ms=5_000) as second:
        assert second.wall_remaining_ms() > 4_000
        assert second.statement_timeout_ms() > 0


def test_call_budget_cannot_be_longer_than_the_request_deadline_and_retries_share_it() -> None:
    with open_request_budget("call", budget_ms=10_000, statement_cap_ms=10_000, wall_ms=500):
        call = CallBudget(60, "chat")
        assert call.seconds <= 0.5
        time.sleep(0.55)
        with pytest.raises(RuntimeDeadlineExceeded):
            CallBudget(60, "chat")


def _model_clients(transport: httpx.MockTransport) -> list[tuple[str, object]]:
    client = httpx.Client(transport=transport)
    embedding = EmbeddingClient(api_key="k", base_url="http://model.test/v1", client=client, timeout_seconds=30)
    chat = ChatClient(api_key="k", base_url="http://model.test/v1", client=client, timeout_seconds=30)
    rerank = SiliconFlowReranker(api_key="k", base_url="http://model.test/v1", client=client, timeout_seconds=30)
    return [
        ("embedding", lambda: embedding.embed_query("q")),
        ("chat", lambda: chat.complete(system="s", user="u")),
        ("rerank", lambda: rerank.score("q", ["a"])),
    ]


def test_no_model_request_starts_after_the_request_deadline() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(500)

    clients = _model_clients(httpx.MockTransport(handler))
    with open_request_budget("late", budget_ms=10_000, statement_cap_ms=10_000, wall_ms=200):
        time.sleep(0.25)
        for _name, call in clients:
            with pytest.raises(RuntimeDeadlineExceeded):
                call()
    assert calls == []


def test_retries_cannot_extend_a_call_past_the_request_deadline() -> None:
    started: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        started.append(time.monotonic())
        return httpx.Response(503)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    chat = ChatClient(
        api_key="k",
        base_url="http://model.test/v1",
        client=client,
        timeout_seconds=60,
        sleeper=lambda seconds: time.sleep(seconds),
    )
    began = time.monotonic()
    with open_request_budget("retry", budget_ms=10_000, statement_cap_ms=10_000, wall_ms=700):
        with pytest.raises(Exception) as caught:
            chat.complete(system="s", user="u")
    assert time.monotonic() - began < 2.0
    assert len(started) <= 3
    assert not isinstance(caught.value, KeyboardInterrupt)


class _ModelServer(ThreadingHTTPServer):
    daemon_threads = True


def _start_server() -> tuple[_ModelServer, str]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args: object) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
            text = json.dumps(body)
            if "HANG" in text:
                time.sleep(3)
                return
            payload = {"model": EMBEDDING_MODEL_NAME, "data": [{"index": 0, "embedding": [0.01] * 1024}]}
            encoded = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = _ModelServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/v1"


def test_a_timed_out_call_does_not_break_concurrent_or_later_calls_on_the_same_client() -> None:
    server, base = _start_server()
    try:
        client = EmbeddingClient(api_key="k", base_url=base, timeout_seconds=0.6)
        outcomes: dict[str, str] = {}

        def hang() -> None:
            try:
                client.embed_query("HANG")
                outcomes["hang"] = "ok"
            except Exception as exc:
                outcomes["hang"] = exc.__class__.__name__

        def healthy() -> None:
            time.sleep(0.2)
            try:
                client.embed_query("fine")
                outcomes["healthy"] = "ok"
            except Exception as exc:
                outcomes["healthy"] = exc.__class__.__name__

        first = threading.Thread(target=hang)
        second = threading.Thread(target=healthy)
        first.start()
        second.start()
        first.join(10)
        second.join(10)
        assert outcomes["hang"] == "EmbeddingAPIError"
        assert outcomes["healthy"] == "ok"
        assert len(client.embed_query("after")) == 1024
    finally:
        server.shutdown()
        server.server_close()


# ---- pool, saver lock, redis, history -------------------------------------


class _Pool:
    def connection(self):
        raise AssertionError("not used")


def test_saver_lock_wait_is_cut_to_the_request_deadline() -> None:
    saver = FencedPostgresSaver(_Pool())
    holder = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with saver.lock:
            holder.set()
            release.wait(5)

    thread = threading.Thread(target=hold)
    thread.start()
    holder.wait(2)
    try:
        with open_request_budget("lock", budget_ms=10_000, statement_cap_ms=10_000, wall_ms=400):
            started = time.monotonic()
            with pytest.raises(RuntimeDeadlineExceeded):
                with saver._locked():
                    pass
            assert time.monotonic() - started < 1.5
    finally:
        release.set()
        thread.join(5)


def test_saver_lock_without_a_deadline_wait_is_unchanged() -> None:
    saver = FencedPostgresSaver(_Pool())
    with saver._locked():
        assert saver.lock.locked()
    assert not saver.lock.locked()


def test_redis_client_does_not_retry_so_one_command_stays_inside_the_socket_limits() -> None:
    client = build_redis_client("127.0.0.1", 6399, "secret")
    options = client.connection_pool.connection_kwargs
    assert options["socket_timeout"] == 2
    assert options["socket_connect_timeout"] == 2
    assert options["retry"]._retries == 0


def test_history_runs_on_a_tracked_worker_with_its_own_deadline() -> None:
    seen: dict[str, object] = {}

    class FakeService:
        def read_history(self, *_args: object):
            seen["active"] = workers.active_worker_count()
            return "result"

    before = workers.active_worker_count()
    result = internal_knowledge_qa._history_tracked(FakeService(), "t", "c", None)  # type: ignore[arg-type]
    assert result == "result"
    assert seen["active"] == before + 1
    assert workers.active_worker_count() == before


def test_history_read_opens_a_wall_bounded_budget(monkeypatch) -> None:
    service = object.__new__(KnowledgeQAService)
    captured: dict[str, object] = {}

    def fake_read(self, *_args: object):
        budget = current_request_budget()
        captured["wall_ms"] = None if budget is None else budget.wall_ms
        raise RuntimeDeadlineExceeded("late")

    monkeypatch.setattr(KnowledgeQAService, "_read_history", fake_read)
    result = service.read_history("t", "c", None)
    assert captured["wall_ms"] == history_wall_ms()
    assert result.error_code == "checkpoint_unavailable"


def test_request_wall_follows_settings_and_the_probe_can_only_shorten_it(monkeypatch) -> None:
    monkeypatch.delenv("DAY103_RUNTIME_PROBE", raising=False)
    monkeypatch.setenv("DAY103_GRAPH_WALL_MS", "500")
    full = request_wall_ms()
    assert full == compute_runtime_budget(internal_knowledge_qa_settings()).graph_wall_ms
    monkeypatch.setenv("DAY103_RUNTIME_PROBE", "1")
    assert request_wall_ms() == 500
    monkeypatch.setenv("DAY103_GRAPH_WALL_MS", str(full + 1))
    with pytest.raises(RuntimeError):
        request_wall_ms()
    monkeypatch.setenv("DAY103_GRAPH_WALL_MS", "5")
    with pytest.raises(RuntimeError):
        request_wall_ms()


def internal_knowledge_qa_settings():
    from app.core.config import settings

    return settings
