import os
from urllib.parse import urlparse

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.internal_tokens import utc_now, validate_internal_tokens
from app.core.runtime_budget import validate_runtime_budget

EMBEDDING_MODEL_NAME = "Qwen/Qwen3-Embedding-0.6B"
EMBEDDING_WIDTH = 1024
CHAT_MODEL_NAME = "Qwen/Qwen2.5-7B-Instruct"
RERANKER_MODEL_NAME = "Qwen/Qwen3-Reranker-0.6B"
RERANKER_MODELS = frozenset(
    {
        "Qwen/Qwen3-Reranker-0.6B",
        "Qwen/Qwen3-Reranker-4B",
        "Qwen/Qwen3-Reranker-8B",
    }
)
RERANKER_MAX_CANDIDATES = 20
RAG_RETRIEVAL_STRATEGIES = frozenset({"vector", "hybrid", "hybrid_rerank"})
RAG_FAILURE_POLICIES = frozenset({"strict", "fallback"})


def _dotenv_files() -> tuple[str, ...] | None:
    # 集成测试把它设为 1，保证 Settings 只读进程环境变量，不会顺手读到仓库根目录的真实 .env。
    # 生产启动不设置它，行为不变。
    if os.environ.get("AGENT_DISABLE_DOTENV") == "1":
        return None
    return (".env", "../.env")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_dotenv_files(),
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_name: str = "Enterprise Agent Runtime"
    app_env: str = "dev"
    api_prefix: str = "/api/v1"
    postgres_host: str = ""
    postgres_port: int = 5432
    postgres_db: str = ""
    postgres_memory_db: str = ""
    agent_app_user: str = "agent_app"
    agent_app_password: str = ""
    agent_migrator_user: str = "agent_migrator"
    agent_migrator_password: str = ""
    redis_host: str = ""
    redis_port: int = 6379
    redis_password: str = ""
    enterprise_infra_enabled: bool = False
    memory_authorization_mode: str = "legacy"
    build_version: str = ""
    siliconflow_api_key: str = ""
    siliconflow_base_url: str = "https://api.siliconflow.cn/v1"
    embedding_model: str = EMBEDDING_MODEL_NAME
    embedding_dimensions: int = EMBEDDING_WIDTH
    embedding_timeout_seconds: float = 30
    embedding_batch_size: int = 32
    chat_model: str = CHAT_MODEL_NAME
    chat_timeout_seconds: float = 60
    chat_max_tokens: int = 1024
    reranker_enabled: bool = False
    reranker_model: str = RERANKER_MODEL_NAME
    reranker_base_url: str = ""
    reranker_api_key: str = ""
    reranker_timeout_seconds: float = 30
    reranker_top_n: int = RERANKER_MAX_CANDIDATES
    rag_retrieval_strategy: str = "vector"
    rag_retrieval_top_k: int = 5
    rag_retrieval_candidate_k: int = RERANKER_MAX_CANDIDATES
    rag_reranker_failure_policy: str = "strict"
    rag_eval_judge_enabled: bool = False
    rag_eval_judge_model: str = CHAT_MODEL_NAME
    rag_eval_judge_timeout_seconds: float = 60
    agent_internal_token: str = ""
    agent_internal_token_previous: str = ""
    agent_internal_token_previous_until: str = ""
    java_base_url: str = ""
    java_timeout_seconds: float = 5.0
    postgres_statement_timeout_ms: int = 10_000
    postgres_lock_timeout_ms: int = 3_000
    postgres_idle_in_transaction_timeout_ms: int = 10_000
    postgres_request_budget_ms: int = 10_000
    knowledge_qa_worker_join_seconds: float | None = None
    contract_review_model_enabled: bool = False
    contract_review_batch_chars: int = 6000
    # Keep below Java's agent.service.multi-agent-read-timeout (150s).
    contract_review_multi_agent_budget_seconds: float = 120

    @model_validator(mode="after")
    def _check_embedding_settings(self) -> "Settings":
        if self.embedding_dimensions != EMBEDDING_WIDTH:
            raise ValueError("EMBEDDING_DIMENSIONS 必须是 1024")
        if self.embedding_model != EMBEDDING_MODEL_NAME:
            raise ValueError("EMBEDDING_MODEL 必须是 Qwen/Qwen3-Embedding-0.6B")
        if type(self.embedding_batch_size) is not int or not 1 <= self.embedding_batch_size <= 32:
            raise ValueError("EMBEDDING_BATCH_SIZE 必须在 1 到 32 之间")
        timeout = self.embedding_timeout_seconds
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < float(timeout) <= 120:
            raise ValueError("EMBEDDING_TIMEOUT_SECONDS 必须在 0 到 120 秒之间")
        base_url = self.siliconflow_base_url.strip().rstrip("/")
        if not (base_url.startswith("https://") or base_url.startswith("http://")):
            raise ValueError("SILICONFLOW_BASE_URL 必须是 http 或 https 地址")
        self.siliconflow_base_url = base_url
        self.siliconflow_api_key = self.siliconflow_api_key.strip()
        chat_model = self.chat_model.strip()
        if not chat_model or len(chat_model) > 200:
            raise ValueError("CHAT_MODEL 不能为空")
        if chat_model == EMBEDDING_MODEL_NAME:
            raise ValueError("CHAT_MODEL 不能使用 Embedding 模型")
        chat_timeout = self.chat_timeout_seconds
        if isinstance(chat_timeout, bool) or not isinstance(chat_timeout, (int, float)) or not 0 < float(chat_timeout) <= 120:
            raise ValueError("CHAT_TIMEOUT_SECONDS 必须在 0 到 120 秒之间")
        if type(self.chat_max_tokens) is not int or not 1 <= self.chat_max_tokens <= 4096:
            raise ValueError("CHAT_MAX_TOKENS 必须在 1 到 4096 之间")
        self.chat_model = chat_model
        if self.reranker_model not in RERANKER_MODELS:
            raise ValueError("RERANKER_MODEL 必须是 Qwen/Qwen3-Reranker-0.6B、4B 或 8B")
        if self.reranker_model == EMBEDDING_MODEL_NAME:
            raise ValueError("RERANKER_MODEL 不能使用 Embedding 模型")
        timeout = self.reranker_timeout_seconds
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < float(timeout) <= 120:
            raise ValueError("RERANKER_TIMEOUT_SECONDS 必须在 0 到 120 秒之间")
        if type(self.reranker_top_n) is not int or not 1 <= self.reranker_top_n <= RERANKER_MAX_CANDIDATES:
            raise ValueError("RERANKER_TOP_N 必须在 1 到 20 之间")
        rerank_url = self.reranker_base_url.strip().rstrip("/")
        if rerank_url and not (rerank_url.startswith("https://") or rerank_url.startswith("http://")):
            raise ValueError("RERANKER_BASE_URL 必须是 http 或 https 地址")
        self.reranker_base_url = rerank_url
        self.reranker_api_key = self.reranker_api_key.strip()
        if self.rag_retrieval_strategy not in RAG_RETRIEVAL_STRATEGIES:
            raise ValueError("RAG_RETRIEVAL_STRATEGY 必须是 vector、hybrid 或 hybrid_rerank")
        if self.rag_reranker_failure_policy not in RAG_FAILURE_POLICIES:
            raise ValueError("RAG_RERANKER_FAILURE_POLICY 必须是 strict 或 fallback")
        if type(self.rag_retrieval_top_k) is not int or not 1 <= self.rag_retrieval_top_k <= RERANKER_MAX_CANDIDATES:
            raise ValueError("RAG_RETRIEVAL_TOP_K 必须在 1 到 20 之间")
        if (
            type(self.rag_retrieval_candidate_k) is not int
            or not 1 <= self.rag_retrieval_candidate_k <= RERANKER_MAX_CANDIDATES
        ):
            raise ValueError("RAG_RETRIEVAL_CANDIDATE_K 必须在 1 到 20 之间")
        if self.rag_retrieval_candidate_k < self.rag_retrieval_top_k:
            raise ValueError("RAG_RETRIEVAL_CANDIDATE_K 不能小于 RAG_RETRIEVAL_TOP_K")
        if type(self.rag_eval_judge_enabled) is not bool:
            raise ValueError("RAG_EVAL_JUDGE_ENABLED 必须是布尔值")
        judge_model = self.rag_eval_judge_model.strip()
        if not judge_model or len(judge_model) > 200:
            raise ValueError("RAG_EVAL_JUDGE_MODEL 不能为空")
        if judge_model == EMBEDDING_MODEL_NAME:
            raise ValueError("RAG_EVAL_JUDGE_MODEL 不能使用 Embedding 模型")
        self.rag_eval_judge_model = judge_model
        judge_timeout = self.rag_eval_judge_timeout_seconds
        if isinstance(judge_timeout, bool) or not isinstance(judge_timeout, (int, float)) or not 0 < float(judge_timeout) <= 120:
            raise ValueError("RAG_EVAL_JUDGE_TIMEOUT_SECONDS 必须在 0 到 120 秒之间")
        current, previous, until = validate_internal_tokens(
            self.agent_internal_token,
            self.agent_internal_token_previous,
            self.agent_internal_token_previous_until,
            now=utc_now(),
            production=self.app_env.strip().lower() == "prod",
        )
        self.agent_internal_token = current
        self.agent_internal_token_previous = previous
        self.agent_internal_token_previous_until = until
        java_url = self.java_base_url.strip().rstrip("/")
        if java_url:
            parsed = urlparse(java_url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
                raise ValueError("JAVA_BASE_URL 必须是不含账号的 http 或 https 地址")
        self.java_base_url = java_url
        java_timeout = self.java_timeout_seconds
        if isinstance(java_timeout, bool) or not isinstance(java_timeout, (int, float)) or not 0 < float(java_timeout) <= 30:
            raise ValueError("JAVA_TIMEOUT_SECONDS 必须在 0 到 30 秒之间")
        self._check_postgres_timeouts()
        self._check_memory_database()
        self._check_contract_review()
        self._check_runtime_mode()
        validate_runtime_budget(self, self.knowledge_qa_worker_join_seconds)
        return self

    def _check_postgres_timeouts(self) -> None:
        statement = self.postgres_statement_timeout_ms
        lock = self.postgres_lock_timeout_ms
        idle = self.postgres_idle_in_transaction_timeout_ms
        if type(statement) is not int or not 200 <= statement <= 30_000:
            raise ValueError("POSTGRES_STATEMENT_TIMEOUT_MS 必须在 200 到 30000 毫秒之间")
        if type(lock) is not int or not 200 <= lock <= 10_000:
            raise ValueError("POSTGRES_LOCK_TIMEOUT_MS 必须在 200 到 10000 毫秒之间")
        if type(idle) is not int or not 200 <= idle <= 30_000:
            raise ValueError("POSTGRES_IDLE_IN_TRANSACTION_TIMEOUT_MS 必须在 200 到 30000 毫秒之间")
        if lock > statement:
            raise ValueError("POSTGRES_LOCK_TIMEOUT_MS 不能大于 POSTGRES_STATEMENT_TIMEOUT_MS")
        request_budget = self.postgres_request_budget_ms
        if type(request_budget) is not int or not statement <= request_budget <= 30_000:
            raise ValueError("POSTGRES_REQUEST_BUDGET_MS 不能小于单条 SQL 上限，也不能大于 30000 毫秒")

    def _check_memory_database(self) -> None:
        # 空白表示未单独指定，连接时回退 POSTGRES_DB。不能把空白写成空的 dbname。
        self.postgres_memory_db = str(self.postgres_memory_db).strip()

    def _check_contract_review(self) -> None:
        if type(self.contract_review_model_enabled) is not bool:
            raise ValueError("CONTRACT_REVIEW_MODEL_ENABLED 必须是布尔值")
        batch = self.contract_review_batch_chars
        if type(batch) is not int or not 20 <= batch <= 12_000:
            raise ValueError("CONTRACT_REVIEW_BATCH_CHARS 必须在 20 到 12000 之间")
        if not 5 <= float(self.contract_review_multi_agent_budget_seconds) <= 600:
            raise ValueError("CONTRACT_REVIEW_MULTI_AGENT_BUDGET_SECONDS 必须在 5 到 600 之间")

    def _check_runtime_mode(self) -> None:
        self.build_version = str(self.build_version).strip()
        mode = str(self.memory_authorization_mode).strip().lower()
        if mode not in {"legacy", "grant"}:
            raise ValueError("必须明确配置 memory 授权模式")
        self.memory_authorization_mode = mode
        if mode == "grant" and (not str(self.java_base_url).strip() or not str(self.agent_internal_token).strip()):
            raise ValueError("grant 模式缺少 Java 兑换配置")
        env_name = self.app_env.strip().lower()
        if env_name not in {"dev", "prod"}:
            raise ValueError("APP_ENV 必须是 dev 或 prod")
        self.app_env = env_name
        if env_name != "prod":
            return
        if self.enterprise_infra_enabled is not True:
            raise ValueError("生产环境必须设置 ENTERPRISE_INFRA_ENABLED=true")
        required = (
            ("POSTGRES_HOST", self.postgres_host),
            ("POSTGRES_DB", self.postgres_db),
            ("AGENT_APP_PASSWORD", self.agent_app_password),
            ("REDIS_HOST", self.redis_host),
            ("REDIS_PASSWORD", self.redis_password),
            ("AGENT_INTERNAL_TOKEN", self.agent_internal_token),
            ("JAVA_BASE_URL", self.java_base_url),
        )
        missing = [name for name, value in required if not str(value).strip()]
        if missing:
            raise ValueError("生产配置不完整：" + "、".join(missing))
        if self.agent_app_user == self.agent_migrator_user:
            raise ValueError("迁移账号不能与业务账号相同")
        if self.agent_app_user.lower() in {"postgres", "root"} or self.agent_migrator_user.lower() in {"postgres", "root"}:
            raise ValueError("数据库连接不能使用 PostgreSQL 超级用户")
        if self.agent_app_user != "agent_app":
            raise ValueError("业务连接必须使用 agent_app")
        if self.agent_migrator_user != "agent_migrator":
            raise ValueError("迁移连接必须使用 agent_migrator")


settings = Settings()
