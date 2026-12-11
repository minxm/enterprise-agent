import asyncio
import logging

from app.core.config import Settings
from app.persistence.checkpoint import CheckpointResources
from app.persistence.connection_identity import (
    POOL_AGENT,
    POOL_CHECKPOINT,
    POOL_MEMORY,
    process_connection_identity,
)
from app.persistence.postgres import PostgresResources, build_agent_conninfo, build_memory_conninfo
from app.persistence.sql_budget import budget_from_settings
from app.persistence.redis_client import RedisResources, build_redis

logger = logging.getLogger(__name__)


def _workers_still_running() -> int:
    from app.agents.knowledge_qa.workers import active_worker_count

    return active_worker_count()


async def _close_named(name: str, closer) -> None:
    try:
        await closer()
    except Exception as exc:
        logger.warning("资源关闭失败 resource=%s error=%s", name, exc.__class__.__name__)


class InfraResources:
    def __init__(self) -> None:
        self.postgres: PostgresResources | None = None
        self.memory: PostgresResources | None = None
        self.redis: RedisResources | None = None
        self.checkpoints: CheckpointResources | None = None

    async def open(self, settings: Settings) -> None:
        identity = process_connection_identity(settings)
        budget = budget_from_settings(settings)
        postgres = PostgresResources(
            build_agent_conninfo(settings),
            settings.agent_app_password,
            identity.application_name(POOL_AGENT),
            budget,
        )
        memory = PostgresResources(
            build_memory_conninfo(settings),
            settings.agent_app_password,
            identity.application_name(POOL_MEMORY),
            budget,
        )
        redis = RedisResources(build_redis(settings), settings.redis_password)
        checkpoints = CheckpointResources(
            build_agent_conninfo(settings),
            settings.agent_app_password,
            identity.application_name(POOL_CHECKPOINT),
            budget,
        )
        try:
            await postgres.open()
            await memory.open()
            if postgres.pool is None or memory.pool is None or postgres.pool is memory.pool:
                raise RuntimeError("Memory 连接池不能与业务连接池共用")
            await redis.open()
            await asyncio.to_thread(checkpoints.open)
        except Exception:
            await _close_named("postgres", postgres.close)
            await _close_named("memory", memory.close)
            await _close_named("redis", redis.close)
            await _close_named("checkpoint", lambda: asyncio.to_thread(checkpoints.close))
            raise
        self.postgres = postgres
        self.memory = memory
        self.redis = redis
        self.checkpoints = checkpoints

    async def close(self) -> None:
        """Close every pool even when one of them raises.

        Checkpoint is closed before the business pools. Memory is closed before
        the agent pool. A failure is logged and does not skip the remaining
        pools. This is process shutdown, not an authorization decision.
        """
        active = _workers_still_running()
        if active:
            logger.error("拒绝关闭连接池，工作线程仍在运行 count=%s", active)
            return
        logger.info("开始关闭基础设施顺序=redis,checkpoint,memory,postgres active_workers=0")
        if self.redis is not None:
            redis = self.redis
            self.redis = None
            await _close_named("redis", redis.close)
        if self.checkpoints is not None:
            checkpoints = self.checkpoints
            self.checkpoints = None
            await _close_named("checkpoint", lambda: asyncio.to_thread(checkpoints.close))
        if self.memory is not None:
            memory = self.memory
            self.memory = None
            await _close_named("memory", memory.close)
        if self.postgres is not None:
            postgres = self.postgres
            self.postgres = None
            await _close_named("postgres", postgres.close)
        logger.info("基础设施关闭调用已结束")


infra = InfraResources()
