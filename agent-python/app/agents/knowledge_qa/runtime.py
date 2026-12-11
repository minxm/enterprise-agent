"""Assemble the production Knowledge QA service from the existing runtime.

This does not change retrieval or rerank behavior. It only connects the clients
that those modules already use. The checkpointer is the process-wide pool.
"""

from __future__ import annotations

from app.agents.knowledge_qa.service import KnowledgeQAService
from app.memory.service import MemoryService
from app.clients.java_backend.client import JavaBackendClient
from app.core.config import Settings
from app.core.internal_tokens import outbound_internal_token
from app.tools.contract_query import ContractQueryTool
from app.knowledge.embeddings import EmbeddingClient
from app.knowledge.hybrid import HybridRetriever
from app.knowledge.keyword_retrieval import KeywordRetriever
from app.knowledge.rag import RAGService
from app.knowledge.reranker import SiliconFlowReranker
from app.knowledge.reranking import HybridRerankRetriever, RerankService
from app.knowledge.retrieval import VectorRetriever
from app.knowledge.strategies import RetrievalStrategies
from app.models.chat import ChatClient


class KnowledgeQaRuntime:
    def __init__(self, service: KnowledgeQAService, closers: list[object], grants: object | None = None) -> None:
        self.service = service
        self.grants = grants
        self._closers = closers

    def close(self) -> None:
        close_lease = getattr(self.service, "close", None)
        if close_lease is not None:
            try:
                close_lease()
            except Exception:
                pass
        for closer in self._closers:
            close = getattr(closer, "close", None)
            if close is None:
                continue
            try:
                close()
            except Exception:
                continue


def build_knowledge_qa_runtime(
    settings: Settings,
    pool: object,
    checkpointer: object,
    *,
    memory_pool: object,
    thread_lock: object | None = None,
    fence_store: object | None = None,
    lease_loop: object | None = None,
) -> KnowledgeQaRuntime:
    if memory_pool is None or memory_pool is pool:
        raise RuntimeError("Memory 连接池不能与业务连接池共用")
    embedding = EmbeddingClient.from_settings(settings)
    chat = ChatClient.from_settings(settings)
    closers: list[object] = [embedding, chat]
    vector = VectorRetriever(pool, embedding)
    keyword = KeywordRetriever(pool)
    hybrid = HybridRetriever(vector, keyword, embedding_client=embedding)
    hybrid_rerank = None
    if settings.reranker_enabled:
        reranker = SiliconFlowReranker.from_settings(settings)
        closers.append(reranker)
        hybrid_rerank = HybridRerankRetriever(
            hybrid,
            RerankService(reranker, candidate_limit=settings.rag_retrieval_candidate_k),
            candidate_k=settings.rag_retrieval_candidate_k,
        )
    strategies = RetrievalStrategies(
        vector=vector,
        hybrid=hybrid,
        hybrid_rerank=hybrid_rerank,
        failure_policy=settings.rag_reranker_failure_policy,
        candidate_k=settings.rag_retrieval_candidate_k,
    )
    rag = RAGService(
        vector,
        chat,
        strategies=strategies,
        default_strategy=settings.rag_retrieval_strategy,
        default_top_k=settings.rag_retrieval_top_k,
    )
    contract_tool = None
    grants = None
    if settings.java_base_url and settings.agent_internal_token:
        backend = JavaBackendClient(
            settings.java_base_url,
            outbound_internal_token(settings.agent_internal_token),
            timeout=float(settings.java_timeout_seconds),
        )
        closers.append(backend)
        grants = backend
        contract_tool = ContractQueryTool(backend)
    return KnowledgeQaRuntime(
        KnowledgeQAService(
            rag,
            checkpointer=checkpointer,
            contract_tool=contract_tool,
            memory=MemoryService(memory_pool, authorization_mode=settings.memory_authorization_mode),
            authorization_mode=settings.memory_authorization_mode,
            thread_lock=thread_lock,
            fence_store=fence_store,
            lease_loop=lease_loop,
        ),
        closers,
        grants,
    )
