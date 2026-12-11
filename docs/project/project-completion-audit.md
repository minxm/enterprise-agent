# Enterprise Agent 项目整体进度与剩余工作清单

审计日：2026-12-09。只读，没有改代码、没有迁移、没有重启容器。

证据分成四类：真实集成（连 PostgreSQL、Redis 或 MinIO）、单元或 Mock、静态核对（读源码、镜像清单或运行容器只读信息）、历史验收（`docs/delivery/final-acceptance.md`，2026-12-07，当日没有重跑）。本审计没有重跑完整测试套件。没有当场结果的，不写成通过。

`day119accept` 是隔离验收环境，不是生产。生产本地编排是 `deploy/docker-compose.yml`、项目名 `enterprise-agent`、库名 `enterprise`。两者不要混写。

## 1. 当前总体状态

仓库已经具备合同登记、文件、审批、知识入库代码、LangGraph 问答与审查、Memory、Grant、内部 Token 轮换和 JWT 撤销的实现。隔离环境上，合同到审批的主路径在 2026-12-07 有真实验收。模型调用在 `day119accept` 上没有成功验收。

2026-12-07 的《第一阶段最终验收》写的是：核心业务通过，隔离基础设施通过，真实模型未验收，项目部分通过并冻结。该文还写 Memory 为 legacy、JWT 不能撤销、没有内部 Token 轮换。这些句子已经落后于当前仓库和后续隔离验收：

- 当前 `deploy/docker-compose.stack.yml` 把 Memory 授权写成 `grant`。后续隔离验收做过 Grant 联合切换和故障恢复。不能据此说 `enterprise` 已经切换。
- JWT `token_version`、`ver` 和登出已在源码中实现，并在临时库 `phase54_jwt_v9` 上验收。`day119_accept` 与 `enterprise` 的 Flyway 仍是 1–8，运行中的 Java 镜像没有 V9。发布方案已写，未执行。
- 内部 Token 双密钥代码和 `docs/operations/internal-token-rotation.md` 在当前仓库。运行中的 2026-12-08 Java 镜像是否包含这份未提交改动，本审计没有拆包核对。

工作台页面仍把合同、审核、审批标成「开发中」，与已有真实页面不符。这是展示缺陷，不是功能缺失。

第一阶段没有以「全部通过」结束。

## 2. 已完成模块

下列各项有实现，并且有真实集成测试或隔离环境端到端记录。历史验收没有在本审计重跑。

| 功能 | 状态 | 代码 | 证据 |
| --- | --- | --- | --- |
| 登录、JWT、动态权限、租户隔离 | A | `AuthController`、`JwtService`、`IdentityService`、`TenantContextFilter` | 历史：Day121 登录 200、错误密码 401、无权限 403、跨租户 404。`AuthIntegrationTest`、`IdentityIntegrationTest`、`ProdProfileIntegrationTest` 是带数据库的 Spring 测试。本审计未重跑后两组 |
| 合同创建、查询、版本与并发 | A | `ContractController`、`ContractService` | 历史 Day121。`ContractIntegrationTest`、`ContractVersionIntegrationTest`、`ContractVersionConcurrencyTest` |
| 文件上传、下载、MinIO、类型限制 | A | `StoredFileController`、`MinioObjectStorage` | 历史 Day119/121：SHA256 与对象存在。`FileIntegrationTest` 使用真实存储测试支持；`StoredFileServiceTest` 是 Mock |
| PDF、DOCX 解析与分块 | A | `agent-python/app/knowledge/pipeline.py`，抽取在知识模块 | `test_extract.py`、`test_chunking.py`、`test_knowledge_pipeline.py`。历史 Day121：解析和分块完成，向量步骤失败 |
| 审批创建、批准、驳回、重复决定 | A | `ApprovalController`、`ApprovalService` | 历史 Day120/121。`ApprovalPersistenceTest` 为数据库测试。`ApprovalControllerTest` 是 Mock |
| 审查图 run / resume，决定与恢复分两阶段 | A | `ContractReviewController`、`agent-python/app/agents/contract_review/` | 历史：先 run 再决定，`applied` 为 1；Python 停止时 502 且决定不重复。`test_contract_review_graph.py` |
| Checkpoint 持久化与 RLS | A | `migrations/004_langgraph_checkpoint.sql`、`007_checkpoint_rls.sql`、`fenced_saver.py` | `test_knowledge_qa_checkpoint_postgres.py`、`test_checkpoint_rls_postgres.py`、`test_fenced_saver_postgres.py`。历史：重启后可重放 |
| Memory CRUD、审计、RLS | A | `app/memory/service.py`、`migrations/005_memory.sql`、`MemoryController` | `test_memory_postgres.py`、`test_memory_recall_postgres.py`。隔离环境有创建与查询记录 |
| Redis 租约、线程锁、PostgreSQL fence | A | `lease.py`、`redis_thread_lock.py`、`thread_fence.py` | `test_knowledge_qa_lease_redis.py`、`test_redis_thread_lock_redis.py`、`test_thread_fence_postgres.py` |
| Memory Grant 签发、消费、独立连接池 | A（仅隔离环境） | `AuthorizationGrantWriter`、`authorization_transaction.py`、`InternalMemoryTicketController` | `test_grant_recall_integration_postgres.py`、`AuthorizationDataSourceSpringTest`。隔离栈故障恢复已做过。`enterprise` 未核对 |
| 内部接口票据与 Java↔Python 调用 | A | `internal/*Controller`、`clients/java_backend/` | 多个 `Internal*Test` 与 Python `test_internal_*.py`。浏览器不调用 Python，由架构和 Nginx 配置约束 |
| 业务库与 Agent 库迁移分离 | A | `BusinessFlyway`、`BusinessSchemaGuard`、`app/persistence/migrate.py` | `BusinessSchemaMigrationTest`、`test_migration_command.py`。prod 不持有 migrator 口令，见 `application-prod.yml` 与 Compose |
| 健康检查 | A | Java Actuator、`/api/v1/health`、前端首页检查 | 部署文档中的检查命令。没有告警系统 |

JWT 撤销见第 4 节，不列入「已经在目标环境完成」。

## 3. 已实现但待验证

| 功能 | 状态 | 代码 | 已有证据 | 不足 |
| --- | --- | --- | --- | --- |
| Hybrid 检索 | B | `knowledge/hybrid.py`、`keyword_retrieval.py` | `test_hybrid_search_postgres.py`、`test_hybrid_search.py` | `day119accept` 上没有完成真实 Embedding，不能证明线上混合检索 |
| Reranker | B | `knowledge/reranker.py`、`reranking.py` | `test_rerank.py` | 同上，且未在隔离 Compose 里用真实模型打分 |
| RAG Prompt 与拒答 | B | `knowledge/prompts.py`、`rag.py`；问答节点可返回 `refused` | `test_rag.py`、`test_answer_quality.py`、`test_knowledge_qa_graph.py` | 拒答有单元和假数据评估。隔离环境最近一次问答停在 Embedding 错误，没有真实拒答样本 |
| Knowledge QA、SSE、会话历史 | B | `KnowledgeQaController`、`internal_knowledge_qa.py`、前端 `knowledgeQa.ts` | 历史：无密钥时 SSE 以 `run_failed` 结束，重启后历史仍在。`test_knowledge_qa_sse.py`、`KnowledgeQaLiveStreamTest` | 完整检索回答只在更早的进程级环境做过，不能代表当前镜像 |
| 向量入库与 pgvector | B | `embeddings.py`、`migrations/002_chunk_embedding.sql` | `test_vectorization.py`、`test_pgvector_eval_postgres.py` 需要数据库；历史 Day114/115 在另一套环境写入过 1024 维 | `day119accept` 停在「向量生成失败」。评估文档里「还没有实现混合检索」已过时 |
| 合同审查的模型与证据 | B | `model_review.py`、`contract_review/service.py` | `test_contract_review_model.py`。无知识时接口 409 已在 Day121 看到 | 带证据的真实模型审查未在当前 Compose 验收 |
| 知识入库任务状态机 | B | `ingestion_job.py`、`ContractKnowledgeController` | 历史：失败后重试不新增 document。前端有入库按钮 | 成功到 `ready` 的路径未在 `day119accept` 验收 |
| 前端主流程 | B | `pages/contracts`、`reviews`、`approvals`、`knowledge`、`memory` | Vitest 用 Mock 断言路径，例如 `contracts.test.ts`、`approvals.test.ts`。本审计未重跑 | 没有浏览器端到端。工作台文案仍写「开发中」 |
| 内部 Token 轮换 | B | `internal_tokens.py`、`InternalTokenAuthenticator`、`docs/operations/internal-token-rotation.md` | `test_internal_tokens.py`、`InternalTokenAuthenticatorTest`（含 MockWebServer） | 未核对运行镜像是否已包含；未在本审计做轮换演练 |
| LangSmith | E，见第 6 节 | 无 `app/observability` 包 | 架构写明默认关闭。`day41_live_acceptance.py` 记为 `not_verified` | 没有客户端接入 |
| 日志与监控 | B | `request_middleware.py`、`log_safety.py`、Actuator `health,info` | 历史做过日志脱敏扫描。健康检查是容器探针 | 没有 Prometheus、告警或错误预算。监控方案只存在于授权文档，没有落地 |

`ComingSoon.tsx` 没有被路由引用。不是半成品页面，只是未使用组件。

## 4. 仅待发布和部署

状态 D。代码和隔离验收已经做完，不要再开发一套。

| 事项 | 代码 | 证据 | 未做 |
| --- | --- | --- | --- |
| JWT `ver`、`token_version`、`POST /api/auth/logout` | `JwtService`、`AuthService`、`AuthRepository`、`V9__add_user_token_version.sql`、`frontend/src/auth/logout.ts` | 本地 JAR 含 V1–V9。临时库上 V9 与 `AuthIntegrationTest` 17 项通过（真实 PostgreSQL，dev profile，事务回滚测试数据）。前端 `logout.test.ts` 为 Mock | 不在 `day119_accept` 或 `enterprise` 执行。运行镜像无 V9、无 `/logout`。方案：`docs/operations/jwt-token-version-release.md` |
| 前端登出与 401 边界 | `request.ts` 的 `isSessionBoundaryRequest`，登录页未确认提示 | 源码核对与 Mock 测试 | 浏览器未走正式环境 |
| 隔离环境 Grant 模式 | `docker-compose.stack.yml` 中 `MEMORY_AUTHORIZATION_MODE=grant` | 隔离栈后续故障恢复记录 | 生产编排 `docker-compose.yml` 不包含该变量。不要把隔离切换写成生产已完成 |

发布时只允许按该方案操作 `day119accept` / `day119_accept`。V9 不反向迁移，不删列，不更换 `JWT_SECRET`。

## 5. 尚未实现或存在缺陷

| 事项 | 状态 | 说明 |
| --- | --- | --- |
| `day119accept` 上的真实 Embedding、问答和模型审查 | C | 代码在。最近隔离验收失败点是缺少可用模型凭证，停在向量生成或审查 409。不是 Mock 冒充成功 |
| 用户、角色的管理界面和写入接口 | C | `IdentityController` 只有查询租户、用户、角色和权限检查。没有创建用户、改密码、分配角色的对外接口，前端也没有对应页面。早期架构写了「用户管理界面」，冻结验收没有把它列为已通过 |
| 工作台状态文案 | C | `pages/dashboard/index.tsx` 把合同管理、智能审核、审批中心标为「开发中」，页面本身已调用真实 API |
| JWT 在运行系统上仍不可撤销 | C（相对运行环境） | 源码已实现，部署未做。在切换完成前，这是运行缺陷，不是待写功能 |
| 已打开的 SSE 不因登出中断 | C | 流在进入控制器前鉴权一次。发布方案已把它列为非阻断，不是未写的接口 |
| Checkpoint 与知识数据没有清理任务 | C | 冻结文档列为后续债务。仓库没有按租户和时间的清理作业 |
| 备份与恢复 | C | 发布方案要求现场备份。仓库没有可执行的恢复演练记录 |
| 告警 | C | 没有告警通道。只有健康检查和日志 |
| 文档与代码不一致 | C（文档） | `final-acceptance.md` 仍写 legacy 与不能撤销。`docs/database/database-design.md` 和 `docs/evaluation/rag-evaluation.md` 仍写混合检索或评估模块未实现。代码里已有 `hybrid.py` 和 `app/evaluation/`。本审计不改这些文档 |

`deploy/docker-compose.yml` 的 Redis 仍把口令变量放在 `redis-server --requirepass` 进程参数中。隔离栈已避开这种写法。这是本地生产编排的暴露面，值未读取。

## 6. 第二阶段，当前不做

状态 E。架构或冻结文档已经明确排除，不要为了收尾把它们做进来。

- 刷新令牌、权限缓存。
- 多级审批、会签、转办、按风险跳过审批、终态后再次审核。
- Agent 自动把合同改为通过或驳回。
- 自定义角色、部门、一名用户多个租户。
- 消息队列、独立向量数据库、Kubernetes、服务网格。
- Prometheus、LangSmith 或其他独立可观测性后端。
- 付款审核，以及合同审查以外的新业务图。
- 新的 Memory 授权设计。Grant 已经在隔离环境验收，缺的是是否以及何时进入 `enterprise`，不是再写一套机制。
- 用删除 `token_version` 或更换 `JWT_SECRET` 处理 JWT 回滚。

修改密码后提升 `token_version` 也没有接口。它是后续能力，不是本阶段登出的缺口。

## 7. 页面对应的业务接口

路由在 `frontend/src/router/index.tsx`。浏览器只访问 Java。

| 页面 | 主要接口 | 实现情况 |
| --- | --- | --- |
| `/login` | `POST /api/auth/login`（`fetch`，不走带 JWT 的 axios） | 真实接口。退出未确认的提示已接上 |
| `/dashboard` | Java 健康检查、`GET /api/v1/integration/agent/health` | 真实接口。模块标签过时 |
| `/contracts`、详情 | `GET/POST /api/v1/contracts`、版本、`/api/v1/files` 上传与列表、知识入库与状态、待审批查询 | 真实接口。入库成功路径未在当前隔离环境验收 |
| `/reviews` | 知识问答流、`/api/v1/approval-tasks/{id}/run` 与 `resume` | 真实接口 |
| `/approvals`、详情 | `/api/v1/approval-tasks` 的查询和决定 | 真实接口 |
| `/knowledge` | `/api/v1/agent/conversations` 与 `knowledge-qa/stream` | 真实接口。无密钥时以失败事件结束 |
| `/memory` | `/api/v1/agent/memories` | 真实接口 |
| 退出按钮 | `POST /api/auth/logout` | 源码已接。运行中的 Java 还没有该路由 |
| `ComingSoon` | 无 | 未被路由使用 |

没有用户管理页。

## 8. 端到端链路

| 链路 | 完成情况 |
| --- | --- |
| 浏览器 → 前端 Nginx → Java → Python 内部接口 | 隔离环境已通。Python 无宿主机端口 |
| 登录 → 合同 → 版本 → MinIO 文件 | 2026-12-07 在 `day119accept` 通过 |
| 文件 → 解析分块 → Embedding → 检索问答 | 前半段在隔离环境完成，Embedding 及之后未通过 |
| 问答 SSE 与历史 | 失败路径和历史读取通过；成功回答未在当前环境通过 |
| 审批 run → 人工决定 → resume → 审计不重复 | 隔离环境通过。无文件时的图可以跑；带模型证据的审查未通过 |
| Memory 写入与 Grant 消费 | 隔离环境有实现和故障恢复。生产库未核对 |
| 登出 → 版本递增 → 旧 Token 401 | 只在临时库和测试进程通过，目标环境未切换 |

## 9. 测试覆盖

| 层 | 规模（文件） | 性质 | 本审计 |
| --- | --- | --- | --- |
| Java | `src/test` 下 54 个测试类 | 混合。合同、文件、身份、审批持久化和 prod profile 有数据库测试；不少控制器测试是 Mockito | 未重跑全套。JWT 集成测试在临时库最近一次为 17 通过、0 跳过 |
| Python | `tests/test_*.py` 66 个 | 文件名带 `postgres` 或 `redis` 的使用真实服务；其余多为单元或假模型 | 未重跑。不能把文件存在写成最近通过 |
| 前端 | 23 个 Vitest 文件 | Mock 请求或路由。没有浏览器驱动 | 未重跑 |
| 端到端 | 无仓库内的浏览器套件 | 靠历史手工验收 | Day121 之后的模型、Grant 生产态和 JWT 部署都没有新的全链路记录 |
| 迁移 | Java V1–V9 源码；Python `001`–`008` | V9 只在临时库执行过 | 目标业务库仍是 V1–V8 |

Mock 测试证明分支和参数，不证明隔离环境的模型、对象存储或当前镜像内容。

## 10. 安全和部署风险

- 运行中的 Java 不能撤销已发出的 JWT。切换前这是实际行为。
- 先重建新 Java、后执行 V9，进程会因 `BusinessSchemaGuard` 失败而起不来，并替换掉仍可用的旧容器。发布方案要求先迁移、再 `--no-deps` 重建。
- 旧应用回滚后不读 `ver`。已经登出的 Token 会在剩余有效期内重新有效。方案要求此时默认不回滚 Java。
- `day119accept` 的 Grant 不能外推到 `enterprise`。授权文档自己也写明生产迁移尚未打开。
- 本地生产 Redis 的口令出现在进程参数中。隔离栈不是这种写法。
- 没有备份演练，也没有告警。健康检查失败不会主动通知。
- 大量安全与 JWT 改动仍在工作区，未形成已发布镜像。审计不提交这些改动。
- Phase 5.4 的临时库和卷仍在，不属于正式数据，也不要删除或拿来当正式库。

## 11. 第一阶段完成标准

同时满足下面四条，才可以宣布第一阶段结束：

1. 隔离环境上，登录、合同、文件、审批 run/resume 仍与 Day121 的结论一致；不把失败的模型调用记成成功。
2. 模型链路二选一：在 `day119accept` 用专用测试密钥完成一次入库到 `ready`、一次问答回答、一次带证据的审查；或者书面规定模型演示不属于第一阶段完成条件，并保持失败路径可解释。
3. JWT 发布方案在选定的 `day119_accept` 执行完毕：Flyway 9 成功，新 Java 通过守卫，退出后旧 Token 为 401，记录中不出现 Token 和口令。
4. 不再把 `day119accept` 写成生产，也不把 Grant、内部 Token 轮换写成 `enterprise` 已切换，除非另有只读核对。

## 12. 剩余任务

按依赖排列。每项是一个任务，不拆成按日计数。

1. 书面确认第一阶段是否包含真实模型验收。若不包含，冻结文档保持「模型未验收」，任务 2 取消。
2. 仅当任务 1 要求验收时：向隔离环境注入测试密钥，重做入库、问答和带证据审查。失败就保持失败。不改业务代码来掩盖错误。
3. 按 `docs/operations/jwt-token-version-release.md` 发布 JWT。这是迁移和切换，不是新功能。依赖任务 1 的范围决定，但不依赖模型是否成功。
4. 可选且单独批准：核对 `enterprise` 是否仍为 legacy，再决定要不要另写生产 Grant 发布。不要和任务 3 混在一次操作里。

不在这张清单里的工作，见第 13 节。

## 13. 不应该再增加的工作

- 新的认证方案、刷新令牌、Redis JWT 黑名单。
- 新的 Memory 授权模型或再改 RLS。
- 用户管理部门、多级审批、LangSmith、Kubernetes、告警平台。这些可以以后单独立项，不属于收尾。
- 为了覆盖率去改登出实现。并发 HTTP 登出和 409 响应体已有源码结论，缺的是测试记录，不是新设计。
- 修改 `JWT_SECRET`、Agent Token，或删除 V9 列。
- 把历史验收文档改成「模型已通过」或「生产已是 grant」。事实不符。

## 结论

第一阶段没有全部完成。2026-12-07 的核心业务和隔离部署可以通过；真实模型没有通过；其后的 JWT 已开发并在临时库验收，但没有正式迁移。

必须完成的最少事项只有两类，都不必再写功能：

- 决定模型验收是补做一次，还是明确排除在完成定义之外。
- 执行已经写好的 JWT 发布方案。

正式发布本身不需要新的开发任务。Grant 与内部 Token 若只服务隔离演示，也不需要再开发。

核心任务数量：2。若书面排除模型验收，则剩下 1 个，即 JWT 发布。生产 Grant 核对是另一项可选任务，不计入这 2 个。

可以宣布第一阶段结束的条件就是第 11 节的四条。在此之前，项目状态保持为：业务闭环已有隔离验收，模型与 JWT 正式切换未完成。
