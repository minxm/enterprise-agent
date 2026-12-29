"""Memory uses its own pool. These tests do not open a real database."""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.base import BaseCheckpointSaver
from psycopg import OperationalError

from app.agents.knowledge_qa.runtime import build_knowledge_qa_runtime
from app.api.routes.health import _memory_database_state, _postgres_state, inspect_readiness
from app.core.config import Settings
from app.main import _cancel_database_work_and_wait, create_app
from app.memory.service import MemoryService
from app.persistence import InfraResources, infra
from app.persistence import migrate
from app.persistence.authorization_transaction import FailClosedConnection, release_authorization_failure
from app.persistence.checkpoint import CheckpointResources
from app.persistence.postgres import (
    PostgresResources,
    build_agent_conninfo,
    build_memory_conninfo,
    memory_database_name,
)
from app.persistence.redis_client import RedisResources


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "app_env": "dev",
        "postgres_host": "127.0.0.1",
        "postgres_port": 5432,
        "postgres_db": "enterprise",
        "agent_app_user": "agent_app",
        "agent_app_password": "app-secret",
        "redis_host": "127.0.0.1",
        "redis_password": "redis-secret",
        "memory_authorization_mode": "legacy",
    }
    values.update(overrides)
    return Settings(**values)


def _dbname(conninfo: str) -> str:
    for part in conninfo.split():
        if part.startswith("dbname="):
            return part.split("=", 1)[1]
    raise AssertionError("连接串没有数据库名")


def test_unset_memory_database_uses_the_business_database(monkeypatch):
    monkeypatch.delenv("POSTGRES_MEMORY_DB", raising=False)
    current = _settings()
    assert current.postgres_memory_db == ""
    assert memory_database_name(current) == "enterprise"
    assert _dbname(build_memory_conninfo(current)) == "enterprise"
    assert _dbname(build_agent_conninfo(current)) == "enterprise"


def test_blank_memory_database_uses_the_business_database():
    current = _settings(postgres_memory_db="   ")
    assert current.postgres_memory_db == ""
    assert _dbname(build_memory_conninfo(current)) == "enterprise"
    assert "dbname= " not in build_memory_conninfo(current)


def test_explicit_memory_database_does_not_change_the_business_database():
    current = _settings(postgres_memory_db=" memorydb ")
    assert current.postgres_memory_db == "memorydb"
    assert current.postgres_db == "enterprise"
    assert _dbname(build_memory_conninfo(current)) == "memorydb"
    assert _dbname(build_agent_conninfo(current)) == "enterprise"
    assert "app-secret" not in "memorydb"


class _Result:
    def __init__(self, row: object) -> None:
        self.row = row

    def fetchone(self):
        return self.row


class _Connection:
    autocommit = False
    closed = False

    def execute(self, query, params=None):
        text = " ".join(str(query).split())
        if "rolsuper" in text:
            return _Result((False,))
        if "current_setting" in text:
            return _Result(("10000ms", "3000ms", "10000ms"))
        return _Result((True, True, True, True, True))

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class _Checkout:
    def __init__(self) -> None:
        self.connection = _Connection()

    def __enter__(self):
        return self.connection

    def __exit__(self, exc_type, exc, traceback) -> bool:
        return False


class _Pool:
    fail_memory = False
    fail_checkpoint = False
    created: list[_Pool] = []

    def __init__(self, conninfo, **kwargs) -> None:
        self.conninfo = conninfo
        self.connection_class = kwargs.get("connection_class")
        self.reset = kwargs.get("reset")
        self.min_size = kwargs.get("min_size")
        self.max_size = kwargs.get("max_size")
        self.timeout = kwargs.get("timeout")
        nested = kwargs.get("kwargs")
        self.session_kwargs = nested if isinstance(nested, dict) else {}
        self.closed = False
        self.opened = False
        _Pool.created.append(self)

    def open(self, wait: bool = True, timeout: float = 5) -> None:
        if _Pool.fail_memory and "dbname=memorydb" in self.conninfo:
            raise RuntimeError("memory open failed")
        if _Pool.fail_checkpoint and self.session_kwargs.get("autocommit") is True:
            raise RuntimeError("checkpoint open failed")
        self.opened = True

    def close(self) -> None:
        self.closed = True

    def connection(self):
        return _Checkout()


def _install_pools(monkeypatch) -> None:
    _Pool.fail_memory = False
    _Pool.fail_checkpoint = False
    _Pool.created = []
    monkeypatch.setattr("app.persistence.postgres.ConnectionPool", _Pool)
    monkeypatch.setattr("app.persistence.checkpoint.ConnectionPool", _Pool)
    monkeypatch.setattr("app.persistence.connection_identity._process_identity", None)

    async def open_redis(self) -> None:
        self.opened = True

    async def close_redis(self) -> None:
        self.opened = False

    monkeypatch.setattr(RedisResources, "open", open_redis)
    monkeypatch.setattr(RedisResources, "close", close_redis)


def _open(settings: Settings) -> InfraResources:
    resources = InfraResources()
    asyncio.run(resources.open(settings))
    return resources


def test_three_pools_stay_independent_when_the_database_name_matches(monkeypatch):
    _install_pools(monkeypatch)
    resources = _open(_settings())
    try:
        assert isinstance(resources.postgres, PostgresResources)
        assert isinstance(resources.memory, PostgresResources)
        assert isinstance(resources.checkpoints, CheckpointResources)
        assert resources.postgres is not resources.memory
        assert resources.postgres.pool is not resources.memory.pool
        assert resources.memory.pool is not resources.checkpoints.pool
        assert _dbname(resources.memory.conninfo) == "enterprise"
        assert _dbname(resources.postgres.conninfo) == "enterprise"
        assert _dbname(resources.checkpoints.conninfo) == "enterprise"
        memory_pool = resources.memory.pool
        agent_pool = resources.postgres.pool
        checkpoint_pool = resources.checkpoints.pool
        assert isinstance(memory_pool, _Pool)
        assert isinstance(agent_pool, _Pool)
        assert isinstance(checkpoint_pool, _Pool)
        assert memory_pool.connection_class is FailClosedConnection
        assert memory_pool.reset is release_authorization_failure
        assert memory_pool.session_kwargs.get("autocommit") is not True
        assert checkpoint_pool.session_kwargs.get("autocommit") is True
        assert memory_pool.min_size == agent_pool.min_size == 1
        assert memory_pool.max_size == agent_pool.max_size == 4
        assert memory_pool.timeout == 3
        assert checkpoint_pool.timeout == 10
        assert "pool=memory" in str(resources.memory.application_name)
        assert "pool=agent" in str(resources.postgres.application_name)
        assert "pool=checkpoint" in str(resources.checkpoints.application_name)
    finally:
        asyncio.run(resources.close())
        assert all(pool.closed for pool in _Pool.created)


def test_memory_pool_uses_its_own_database_name(monkeypatch):
    _install_pools(monkeypatch)
    resources = _open(_settings(postgres_memory_db="memorydb"))
    try:
        assert _dbname(resources.memory.conninfo) == "memorydb"
        assert _dbname(resources.postgres.conninfo) == "enterprise"
        assert _dbname(resources.checkpoints.conninfo) == "enterprise"
        assert resources.memory.pool is not resources.postgres.pool
    finally:
        asyncio.run(resources.close())


def test_memory_open_failure_closes_the_agent_pool(monkeypatch):
    _install_pools(monkeypatch)
    _Pool.fail_memory = True
    with pytest.raises(RuntimeError, match="PostgreSQL 连接失败"):
        _open(_settings(postgres_memory_db="memorydb"))
    assert len(_Pool.created) == 2
    assert all(pool.closed for pool in _Pool.created)


def test_checkpoint_open_failure_closes_both_business_pools(monkeypatch):
    _install_pools(monkeypatch)
    _Pool.fail_checkpoint = True
    with pytest.raises(RuntimeError, match="工作流状态存储连接失败"):
        _open(_settings(postgres_memory_db="memorydb"))
    assert len(_Pool.created) == 3
    assert all(pool.closed for pool in _Pool.created)


def test_cancel_covers_the_memory_pool(monkeypatch):
    agent = object()
    memory = object()
    checkpoint = object()
    seen: list[tuple[object, str]] = []

    class Resource:
        def __init__(self, pool: object, name: str) -> None:
            self.pool = pool
            self.application_name = name

    monkeypatch.setattr(infra, "postgres", Resource(agent, "pool=agent"))
    monkeypatch.setattr(infra, "memory", Resource(memory, "pool=memory"))
    monkeypatch.setattr(infra, "checkpoints", Resource(checkpoint, "pool=checkpoint"))

    def cancel(pool: object, name: str) -> list[int]:
        seen.append((pool, name))
        return []

    async def no_workers() -> int:
        return 0

    monkeypatch.setattr("app.main.cancel_active_queries", cancel)
    monkeypatch.setattr("app.main.wait_for_workers", no_workers)
    asyncio.run(_cancel_database_work_and_wait())
    assert seen == [(agent, "pool=agent"), (memory, "pool=memory"), (checkpoint, "pool=checkpoint")]


def test_http_and_knowledge_qa_memory_use_the_memory_pool(monkeypatch):
    class Saver(BaseCheckpointSaver):
        pass

    agent_pool = object()
    memory_pool = object()
    checkpoint_pool = object()
    saver = Saver()

    class Postgres:
        def __init__(self, pool: object, name: str) -> None:
            self.pool = pool
            self.application_name = name

        async def close(self) -> None:
            return None

        async def probe(self) -> dict[str, object]:
            return {"ok": True}

    class Checkpoints:
        def __init__(self) -> None:
            self.pool = checkpoint_pool
            self.saver = saver
            self.application_name = "pool=checkpoint"

        def close(self) -> None:
            return None

    class Redis:
        def __init__(self) -> None:
            self.opened = True
            self.client = object()

        async def close(self) -> None:
            self.opened = False

    async def open_infra(_current) -> None:
        infra.postgres = Postgres(agent_pool, "pool=agent")
        infra.memory = Postgres(memory_pool, "pool=memory")
        infra.checkpoints = Checkpoints()
        infra.redis = Redis()

    monkeypatch.setattr(infra, "postgres", None)
    monkeypatch.setattr(infra, "memory", None)
    monkeypatch.setattr(infra, "checkpoints", None)
    monkeypatch.setattr(infra, "redis", None)
    monkeypatch.setattr(infra, "open", open_infra)
    monkeypatch.setattr("app.main.prepare_database", lambda _current: None)
    application = create_app(
        _settings(
            app_env="prod",
            enterprise_infra_enabled=True,
            agent_migrator_user="agent_migrator",
            agent_migrator_password="migrator-secret",
            agent_internal_token="internal-token-value",
            java_base_url="http://127.0.0.1:8080",
            postgres_memory_db="memorydb",
        )
    )
    with TestClient(application) as client:
        assert client is not None
        http_memory = application.state.memory
        runtime = application.state.knowledge_qa_runtime
        assert isinstance(http_memory, MemoryService)
        assert http_memory._pool is memory_pool
        assert runtime.service._memory._pool is memory_pool
        assert runtime.service._memory._pool is not agent_pool
        assert runtime.service._rag._retriever._pool is agent_pool
        assert runtime.service._rag._strategies._vector._pool is agent_pool
        keyword = runtime.service._rag._strategies._hybrid._keyword
        assert keyword._pool is agent_pool
        assert runtime.service._checkpointer is saver
        assert runtime.service._fence_store._pool is agent_pool
        assert application.state.contract_review._reader._pool is agent_pool
        assert application.state.contract_review._reader._pool is not memory_pool


def test_knowledge_qa_refuses_to_reuse_the_agent_pool():
    with pytest.raises(RuntimeError, match="Memory 连接池不能与业务连接池共用"):
        build_knowledge_qa_runtime(_settings(), object(), object(), memory_pool=None)
    shared = object()
    with pytest.raises(RuntimeError, match="Memory 连接池不能与业务连接池共用"):
        build_knowledge_qa_runtime(_settings(), shared, object(), memory_pool=shared)


def test_legacy_startup_does_not_require_the_auth_schema(monkeypatch):
    def connect(*_args, **_kwargs):
        raise AssertionError("legacy 模式不应连接 Memory 授权对象")

    monkeypatch.setattr(migrate.Connection, "connect", connect)
    migrate.assert_memory_authorization_ready(_settings(memory_authorization_mode="legacy"))


def test_grant_startup_checks_the_memory_database_after_business_migrations(monkeypatch):
    order: list[tuple[str, str]] = []

    def schema(current: Settings) -> None:
        order.append(("schema", current.postgres_db))

    def memory(current: Settings) -> None:
        order.append(("memory", memory_database_name(current)))

    monkeypatch.setattr(migrate, "assert_schema_ready", schema)
    monkeypatch.setattr(migrate, "assert_memory_authorization_ready", memory)
    migrate.prepare_database(
        _settings(
            app_env="prod",
            enterprise_infra_enabled=True,
            memory_authorization_mode="grant",
            agent_migrator_user="agent_migrator",
            agent_internal_token="internal-token-value",
            java_base_url="http://127.0.0.1:8080",
            postgres_db="enterprise",
            postgres_memory_db="memorydb",
        )
    )
    assert order == [("schema", "enterprise"), ("memory", "memorydb")]


class _Catalog:
    def __init__(self, row: tuple[object, ...], candidate: tuple[object, ...] = (True, True, True)) -> None:
        self.row = row
        self.candidate = candidate
        self.closed = False
        self.queries: list[str] = []

    def execute(self, query, params=None):
        self.queries.append(" ".join(str(query).split()))
        return self

    def fetchone(self):
        text = self.queries[-1]
        if "rolsuper" in text:
            return (False,)
        if text == "select current_user":
            return ("agent_app",)
        if "memory_candidate" in text:
            return self.candidate
        return self.row

    def close(self) -> None:
        self.closed = True


def test_grant_check_rejects_a_database_without_consume_grant(monkeypatch):
    catalog = _Catalog((False, False, False, False, False))
    seen: list[str] = []

    def connect(conninfo, **_kwargs):
        seen.append(conninfo)
        return catalog

    monkeypatch.setattr(migrate.Connection, "connect", connect)
    current = _settings(
        memory_authorization_mode="grant",
        java_base_url="http://127.0.0.1:8080",
        agent_internal_token="internal-token-value",
        postgres_memory_db="memorydb",
    )
    with pytest.raises(RuntimeError, match="Memory 授权库未就绪") as failure:
        migrate.assert_memory_authorization_ready(current)
    assert catalog.closed is True
    assert seen and _dbname(seen[0]) == "memorydb"
    assert _dbname(seen[0]) != "enterprise"
    assert "app-secret" not in str(failure.value)


def test_grant_check_accepts_the_required_objects_without_printing_the_secret(monkeypatch):
    catalog = _Catalog((True, True, True, True, True, True))

    def connect(conninfo, **_kwargs):
        assert _dbname(conninfo) == "memorydb"
        return catalog

    monkeypatch.setattr(migrate.Connection, "connect", connect)
    migrate.assert_memory_authorization_ready(
        _settings(
            memory_authorization_mode="grant",
            java_base_url="http://127.0.0.1:8080",
            agent_internal_token="internal-token-value",
            postgres_memory_db="memorydb",
        )
    )
    assert catalog.closed is True
    assert any("auth.consume_grant" in query and "auth.current_context" in query for query in catalog.queries)
    assert any("memory_candidate_context_select" in query for query in catalog.queries)


def test_grant_check_rejects_a_database_without_candidate_context_policies(monkeypatch):
    catalog = _Catalog((True, True, True, True, True, True), candidate=(True, False, False))

    def connect(conninfo, **_kwargs):
        assert _dbname(conninfo) == "memorydb"
        return catalog

    monkeypatch.setattr(migrate.Connection, "connect", connect)
    with pytest.raises(RuntimeError, match="Memory 授权库未就绪"):
        migrate.assert_memory_authorization_ready(
            _settings(
                memory_authorization_mode="grant",
                java_base_url="http://127.0.0.1:8080",
                agent_internal_token="internal-token-value",
                postgres_memory_db="memorydb",
            )
        )
    assert catalog.closed is True


def test_grant_connection_failure_hides_the_password(monkeypatch):
    def connect(_conninfo, **_kwargs):
        raise OperationalError("password=app-secret")

    monkeypatch.setattr(migrate.Connection, "connect", connect)
    with pytest.raises(RuntimeError, match="Memory 授权库未就绪") as failure:
        migrate.assert_memory_authorization_ready(
            _settings(
                memory_authorization_mode="grant",
                java_base_url="http://127.0.0.1:8080",
                agent_internal_token="internal-token-value",
                postgres_memory_db="memorydb",
            )
        )
    assert "app-secret" not in str(failure.value)


def test_readiness_probes_the_memory_pool_separately(monkeypatch):
    class Ready:
        def __init__(self) -> None:
            self.pool = object()

        async def probe(self) -> dict[str, object]:
            return {"ok": True}

    class Broken:
        def __init__(self) -> None:
            self.pool = object()

        async def probe(self) -> dict[str, object]:
            raise RuntimeError("password=app-secret")

    monkeypatch.setattr(infra, "postgres", Ready())
    monkeypatch.setattr(infra, "memory", Broken())

    async def read() -> tuple[str, str]:
        return await _postgres_state(), await _memory_database_state()

    postgres, memory = asyncio.run(read())
    assert postgres == "ok"
    assert memory == "unavailable"

    class App:
        class state:
            memory = MemoryService(object(), authorization_mode="legacy")
            runtime_settings = _settings(enterprise_infra_enabled=True)

    class Redis:
        opened = True

        async def ping(self) -> str:
            return "PONG"

    class Checkpoints:
        saver = object()
        pool = object()

    monkeypatch.setattr(infra, "redis", Redis())
    monkeypatch.setattr(infra, "checkpoints", Checkpoints())
    monkeypatch.setattr(
        "app.api.routes.health._checkpointer_state",
        lambda: _ready(),
    )

    async def _ready() -> str:
        return "ok"

    report = asyncio.run(inspect_readiness(App()))
    assert report["postgres"] == "ok"
    assert report["memory"] == "unavailable"
    assert report["status"] == "not_ready"
    assert "app-secret" not in str(report)
