import asyncio
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.agents.knowledge_qa.runtime import build_knowledge_qa_runtime
from app.agents.knowledge_qa.workers import cancel_active_queries, wait_for_workers
from app.api.routes.health import router as health_router
from app.api.routes.internal_contract_review import router as internal_contract_review_router
from app.api.routes.internal_knowledge_ingestion import router as internal_knowledge_ingestion_router
from app.api.routes.internal_knowledge_qa import router as internal_knowledge_qa_router
from app.api.routes.internal_memory import router as internal_memory_router
from app.clients.java_backend.client import JavaBackendClient
from app.memory.service import MemoryService
from app.core.config import settings
from app.core.errors import install_exception_handlers
from app.core.internal_tokens import outbound_internal_token
from app.core.logging_config import configure_logging
from app.core.runtime_budget import validate_runtime_budget
from app.core.request_middleware import RequestIdMiddleware
from app.persistence import infra
from app.persistence.migrate import prepare_database
from app.persistence.redis_thread_lock import RedisThreadLock
from app.persistence.thread_fence import ThreadFenceStore

configure_logging()
logger = logging.getLogger(__name__)


async def _cancel_database_work_and_wait() -> int:
    """Ask PostgreSQL to cancel this process's active statements, then wait again.

    Cancelling a statement does not cancel the worker thread. The thread has
    to observe the error and return the connection. Non-SQL blocking work is
    not interrupted here.
    """
    pools = []
    if infra.postgres is not None and infra.postgres.pool is not None and infra.postgres.application_name:
        pools.append((infra.postgres.pool, infra.postgres.application_name))
    if infra.memory is not None and infra.memory.pool is not None and infra.memory.application_name:
        pools.append((infra.memory.pool, infra.memory.application_name))
    if infra.checkpoints is not None and infra.checkpoints.pool is not None and infra.checkpoints.application_name:
        pools.append((infra.checkpoints.pool, infra.checkpoints.application_name))
    for pool, name in pools:
        try:
            await asyncio.to_thread(cancel_active_queries, pool, name)
        except Exception as exc:
            logger.error("取消活动语句失败 error=%s", exc.__class__.__name__)
    return await wait_for_workers()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    current = getattr(_app.state, "runtime_settings", settings)
    logger.info("memory authorization mode=%s", current.memory_authorization_mode)
    # Settings already refused an unusable combination. Checking again here
    # covers settings objects changed after construction, and prints the
    # budget the shutdown wait is based on.
    budget = validate_runtime_budget(current, current.knowledge_qa_worker_join_seconds)
    logger.info("knowledge qa runtime budget %s", budget.summary())
    memory_grants = None
    if current.enterprise_infra_enabled:
        await asyncio.to_thread(prepare_database, current)
        await infra.open(current)
        pool = None if infra.postgres is None else infra.postgres.pool
        memory_pool = None if infra.memory is None else infra.memory.pool
        saver = None if infra.checkpoints is None else infra.checkpoints.saver
        if current.java_base_url and current.agent_internal_token:
            memory_grants = JavaBackendClient(
                current.java_base_url,
                outbound_internal_token(current.agent_internal_token),
                timeout=float(current.java_timeout_seconds),
            )
            _app.state.memory_grants = memory_grants
        if memory_pool is not None and memory_pool is not pool:
            _app.state.memory = MemoryService(memory_pool, authorization_mode=current.memory_authorization_mode)
            try:
                from app.models.chat import ChatClient

                _app.state.memory_chat = ChatClient.from_settings(current)
            except Exception as exc:
                _app.state.memory_chat = None
                logger.warning("记忆提取模型未装配 error=%s", exc.__class__.__name__)
        elif memory_pool is None or memory_pool is pool:
            logger.error("Memory 连接池未独立打开，拒绝装配 Memory API")
        redis = None if infra.redis is None or not infra.redis.opened else infra.redis.client
        if pool is not None and memory_pool is not None and memory_pool is not pool and saver is not None and redis is not None:
            try:
                runtime = build_knowledge_qa_runtime(
                    current,
                    pool,
                    saver,
                    memory_pool=memory_pool,
                    thread_lock=RedisThreadLock(redis),
                    fence_store=ThreadFenceStore(pool),
                    lease_loop=asyncio.get_running_loop(),
                )
            except Exception as exc:
                logger.warning("知识问答运行时未装配 error=%s", exc.__class__.__name__)
            else:
                _app.state.knowledge_qa = runtime.service
                _app.state.knowledge_qa_runtime = runtime
                _app.state.knowledge_qa_grants = runtime.grants
        if saver is not None:
            _attach_contract_review(_app, current, saver)
        _attach_knowledge_ingestion(_app, current)
    try:
        yield
    finally:
        logger.info("开始执行 lifespan shutdown")
        pending_workers = await wait_for_workers()
        if pending_workers:
            pending_workers = await _cancel_database_work_and_wait()
        runtime = getattr(_app.state, "knowledge_qa_runtime", None)
        if pending_workers:
            logger.error("知识问答工作线程仍未结束，跳过运行时和连接池关闭 count=%s", pending_workers)
        elif runtime is not None:
            try:
                await asyncio.to_thread(runtime.close)
            except Exception as exc:
                logger.warning("知识问答运行时关闭失败 error=%s", exc.__class__.__name__)
        if runtime is not None:
            _app.state.knowledge_qa = None
            _app.state.knowledge_qa_runtime = None
            _app.state.knowledge_qa_grants = None
        review = getattr(_app.state, "contract_review", None)
        if review is not None and not pending_workers:
            try:
                await asyncio.to_thread(review.close)
            except Exception as exc:
                logger.warning("合同审批运行时关闭失败 error=%s", exc.__class__.__name__)
            _app.state.contract_review = None
        elif review is not None:
            _app.state.contract_review = None
        if memory_grants is not None and not pending_workers:
            try:
                await asyncio.to_thread(memory_grants.close)
            except Exception as exc:
                logger.warning("授权客户端关闭失败 error=%s", exc.__class__.__name__)
            _app.state.memory_grants = None
        elif memory_grants is not None:
            _app.state.memory_grants = None
        _app.state.knowledge_ingestion = None
        _app.state.memory = None
        _app.state.memory_chat = None
        if pending_workers:
            logger.error("连接池未关闭，工作线程可能仍持有连接 count=%s", pending_workers)
        else:
            await infra.close()


def _attach_knowledge_ingestion(_app: FastAPI, current) -> None:
    pool = None if infra.postgres is None else infra.postgres.pool
    if pool is None or not current.java_base_url or not current.agent_internal_token:
        return
    from app.clients.java_backend.file_client import JavaFileClient
    from app.knowledge.embeddings import EmbeddingClient
    from app.knowledge.ingest import KnowledgeIngestionService
    from app.knowledge.ingestion_job import SqlIngestionJobStore
    from app.knowledge.pipeline import KnowledgePipeline
    from app.knowledge.vectorization import VectorizationService

    try:
        embedding = EmbeddingClient.from_settings(current)
        _app.state.knowledge_ingestion = KnowledgePipeline(
            files=JavaFileClient(current.java_base_url, outbound_internal_token(current.agent_internal_token), timeout=60),
            jobs=SqlIngestionJobStore(pool),
            ingestion=KnowledgeIngestionService(pool),
            vectorization=VectorizationService(pool, embedding),
        )
    except Exception as exc:
        logger.warning("知识入库未装配 error=%s", exc.__class__.__name__)


def _attach_contract_review(_app: FastAPI, current, saver: object) -> None:
    if not current.java_base_url or not current.agent_internal_token:
        return
    from app.agents.contract_review.service import ContractReviewService
    from app.clients.java_backend.approval_client import ContractApprovalClient

    try:
        client = ContractApprovalClient(
            current.java_base_url,
            outbound_internal_token(current.agent_internal_token),
            timeout=float(current.java_timeout_seconds),
        )
        pool = None if infra.postgres is None else infra.postgres.pool
        reader = None
        fences = None
        if pool is not None:
            from app.agents.contract_review.text import SqlContractText
            from app.persistence.thread_fence import ThreadFenceStore

            reader = SqlContractText(pool)
            fences = ThreadFenceStore(pool)
        chat = None
        if current.contract_review_model_enabled:
            try:
                from app.models.chat import ChatClient

                chat = ChatClient.from_settings(current)
            except Exception as exc:
                logger.warning("合同审查模型未装配 error=%s", exc.__class__.__name__)
        retriever = None
        if chat is not None and pool is not None:
            try:
                from app.knowledge.embeddings import EmbeddingClient
                from app.knowledge.hybrid import HybridRetriever
                from app.knowledge.keyword_retrieval import KeywordRetriever
                from app.knowledge.retrieval import VectorRetriever

                retriever = HybridRetriever(VectorRetriever(pool, EmbeddingClient.from_settings(current)), KeywordRetriever(pool))
            except Exception as exc:
                logger.warning("多 Agent 合同审查检索未装配 error=%s", exc.__class__.__name__)
        _app.state.contract_review = ContractReviewService(
            client,
            saver,
            reader,
            fences,
            chat=chat,
            model_enabled=current.contract_review_model_enabled,
            retriever=retriever,
            multi_agent_budget_seconds=current.contract_review_multi_agent_budget_seconds,
            memory=getattr(_app.state, "memory", None),
            memory_authorization_mode=current.memory_authorization_mode,
        )
    except Exception as exc:
        logger.warning("合同审批运行时未装配 error=%s", exc.__class__.__name__)


def create_app(runtime_settings=None) -> FastAPI:
    current = runtime_settings or settings
    production = current.app_env == "prod"
    application = FastAPI(
        title=current.app_name,
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None if production else "/docs",
        redoc_url=None if production else "/redoc",
        openapi_url=None if production else "/openapi.json",
    )
    application.state.runtime_settings = current
    application.add_middleware(RequestIdMiddleware)
    install_exception_handlers(application)
    application.include_router(health_router, prefix=current.api_prefix)
    application.include_router(internal_knowledge_qa_router, prefix="/internal/v1")
    application.include_router(internal_knowledge_ingestion_router, prefix="/internal/v1")
    application.include_router(internal_contract_review_router, prefix="/internal/v1")
    application.include_router(internal_memory_router, prefix="/internal/v1")
    if os.environ.get("DAY94_DRAIN_PROBE") == "1":
        from app.api.routes.shutdown_probe import router as shutdown_probe_router

        application.include_router(shutdown_probe_router, prefix="/internal/v1")
    if os.environ.get("DAY101_SQL_PROBE") == "1":
        from app.api.routes.sql_budget_probe import router as sql_budget_probe_router

        application.include_router(sql_budget_probe_router, prefix="/internal/v1")
    if os.environ.get("DAY102_DB_PROBE") == "1":
        from app.api.routes.db_budget_probe import router as db_budget_probe_router

        application.include_router(db_budget_probe_router, prefix="/internal/v1")

    @application.get("/", include_in_schema=False)
    def root():
        body = {"service": "agent-runtime"}
        if current.app_env != "prod":
            body["docs"] = "/docs"
        return body

    return application


app = create_app()
