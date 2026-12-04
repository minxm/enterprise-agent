# Day91：Legacy GUC 授权依赖盘点与旧实例排空方案

状态：只读审查和方案设计。没有修改生产代码、配置或 `.env`，没有执行 006、授权 007、009 或 `rollback_memory_policies.sql`，没有批准生产切换。

证据标记：

- 已由代码确认：当前仓库里的调用链或配置默认值。
- 已由测试确认：已有定向测试覆盖的行为。本次没有新跑测试，也没有把“测试存在”写成生产已切换。
- 仅为设计：排空门槛和建议顺序。尚未执行。
- 缺乏证据：仓库里没有生产进程清单、发布平台或运行中的会话观测。

Shadow 上 Day89 的 006 正向验证和 Day90 的回滚演练不在本文重复。那两次都只针对 `day83_auth_shadow`。生产库 `enterprise` 仍使用 `005_memory.sql` 的 GUC policy。

## 1. Python Legacy GUC 依赖清单

生产 Memory SQL 都在 `MemoryService`。它通过 `memory_transaction` 在同一事务里写入四个 transaction-local GUC：`app.tenant_id`、`app.actor_id`、`app.tenant_memory_read`、`app.tenant_memory_write`。已由代码确认，位置是 `agent-python/app/persistence/postgres.py` 的 `memory_transaction`。

`MemoryService._authorized_transaction` 的规则也已由代码确认：

- `authorization_mode=legacy` 且上下文没有 `grant_id`：只设置 GUC，不调用 `auth.consume_grant`。
- `authorization_mode=grant` 且没有 `grant_id`：在取连接之前抛出 `MemoryAccessError`，不执行 Memory SQL。
- 上下文带有 `grant_id`：无论模式是 legacy 还是 grant，都会在同一事务里调用 `auth.consume_grant`。legacy 并不禁止消费；它只允许“没有 Grant”继续走 GUC。

因此，授权 007 删除 GUC policy 之后，真正会失效的是“不消费 Grant 的 Memory 事务”。已经消费并建立 `auth.current_context()` 的事务仍走 context policy。

### 1.1 HTTP Memory 路由

已由代码确认。装配点是 `agent-python/app/main.py` 的 `lifespan`：`MemoryService(pool, authorization_mode=current.memory_authorization_mode)`。默认模式来自 `Settings.memory_authorization_mode`，代码默认值是 `legacy`。

路由在 `agent-python/app/api/routes/internal_memory.py`。浏览器不直连。Java 携带内部令牌和一次性票据，`_grant` 向 Java 兑换，`_context` 只采用兑换结果。

| 路由函数 | Service 方法 | 读写 | 是否消费 Grant |
| --- | --- | --- | --- |
| `create_memory` | `MemoryService.create` | 写 `memory_item` 和 audit | 仅当票据含 `grant_id` |
| `list_memories` | `MemoryService.list` | 读 | 同上 |
| `get_memory` | `MemoryService.get` | 读 | 同上 |
| `update_memory` | `MemoryService.update` | 写 | 同上 |
| `archive_memory` | `MemoryService.archive` | 写 | 同上 |
| `delete_memory` | `MemoryService.delete` | 写，SQL 是 `UPDATE` 成 deleted，不是 `DELETE` | 同上 |

当前默认 legacy 票据没有 `grant_id`，所以上表在生产默认配置下全部只走 GUC。已由代码确认。

`FailClosedConnection` 包住这个进程的业务连接池，见 `PostgresResources.open`。它阻止同一次消费失败之后继续执行 SQL 和提交。它不把 legacy 请求变成 Grant 请求。已由代码确认。定向测试 `tests/test_grant_consume_status.py` 覆盖过失败后的拒绝，已由测试确认；那不是生产观测。

### 1.2 直接 SQL

`agent-python/app` 里对 `agent.memory_item` 的 SQL 只出现在 `MemoryService` 及其模块内的 `_recall_scope`、`_visible`、`_audit`。没有第二条生产服务绕过 `MemoryService` 读写 Memory。已由代码确认。

`tenant_transaction` 只设置 `app.tenant_id`。调用方是知识检索、入库、向量化、关键词检索、评测读取和 `ThreadFenceStore`。这些语句不访问 `memory_item`。授权 007 不删除它们依赖的 checkpoint、knowledge、thread_run policy。不能把这些连接算成 Memory GUC 客户端，也不能因为它们仍在设置 `app.tenant_id` 就认为 Memory 旧实例还在。已由代码确认。

### 1.3 测试和人工脚本

测试里多处 `MemoryService(pool)` 使用默认 legacy，例如 `tests/test_memory_postgres.py`、`tests/test_memory_recall_postgres.py`。它们不是常驻进程。已由代码确认。

`database/postgres/migrations/authorization/run_day*.py` 和 `database/postgres/prototypes/**` 会在人工执行时设置 GUC。仓库里没有调度器调用它们。仓库外是否有人把它们挂成定时任务，缺乏证据。排空窗口内禁止把这些脚本指向生产库。仅为设计。

## 2. Java 授权模式清单

已由代码确认：

- `application.yml` 和 `application-prod.yml` 都是 `authorization-mode: ${ENTERPRISE_MEMORY_AUTHORIZATION_MODE:legacy}`。
- 仓库 `.env` 没有 `ENTERPRISE_MEMORY_AUTHORIZATION_MODE`。未设置该变量时，Java 默认 legacy。
- 生产主机或密钥系统是否另有覆盖，缺乏证据。不能从仓库默认值宣布某台已部署机器的实际值。

`MemoryAuthorizationConfiguration.memoryAuthorizationGuard`：

- 模式为空：启动失败。
- `GRANT` 但缺少 `AuthorizationGrantWriter` 或 `MemoryTicketStore`：启动失败，不回退 legacy。
- `LEGACY`：记录日志后启动，不要求授权数据源。

`MemoryAgentClient` 是 `@Component`。构造函数读取 `MemoryAuthorizationProperties`。`openTicket` 在 `LEGACY` 调用 `MemoryTicketStore.issue`，在 `GRANT` 调用 `MemoryGrantIssuer.open`。Grant 构造时如果 writer 为空，启动失败。已由代码确认。

Grant 模式还需要授权数据源。`AuthorizationDataSourceConfig` 只有 URL、用户名、密码、schema 四项都存在时才创建 bean。Grant 模式还要求用户名正好是 `agent_authorizer`。缺任何一项，对应的启动检查会失败，而不是悄悄使用 `business_app` 或 `agent_app`。已由代码确认。

同一 Java 进程不会同时走两条签发路径：`mode` 是构造时的一个枚举。两个进程可以一个 legacy、一个 grant，只要它们的环境变量不同。仓库没有禁止这种混跑的运行时锁。已由代码确认。

Java 不能确认 Python 正在使用的协议。Python 健康检查 `inspect_readiness` 只返回 memory 是否装配，不返回 `memory_authorization_mode`。两边只在各自启动日志里写模式。已由代码确认。代码支持 Grant 不等于生产已经启用 Grant。

`AgentClient` 签发 Knowledge QA 票据，不经过 `MemoryGrantIssuer`。QA 和 Memory CRUD 是两条客户端。已由代码确认。

## 3. Knowledge QA Memory 调用链

已由代码确认，这条链在进程配置成 grant 时仍然是 legacy：

1. `lifespan` 调用 `build_knowledge_qa_runtime`。
2. `build_knowledge_qa_runtime` 执行 `MemoryService(pool)`，没有传入 `authorization_mode`，因此固定是默认 `legacy`。
3. `internal_knowledge_qa.stream_knowledge_qa` 兑换 QA 票据，取出 tenant、actor、`allow_tenant_read`。
4. `KnowledgeQAService.stream_events` 或 `_ask` 调用 `_recall_context`。
5. `_recall_context` 用 `MemoryAccessContext.for_trusted_caller` 构造上下文，不设置 `grant_id` 或 `caller_proof`，并且 `allow_tenant_write=False`。
6. `MemoryService.recall` 只读 `memory_item`。意图不在召回集合、身份不完整或召回抛错时，返回空上下文并继续问答。日志是 `memory recall skipped`。

历史读取 `read_history` 不调用 Memory。已由代码确认。

后果：把 `MEMORY_AUTHORIZATION_MODE=grant` 配到 Python，只能改变 `app.state.memory` 这条 HTTP CRUD 链。QA 召回仍只设置 GUC。授权 007 之后，这条召回不再匹配 Memory policy；异常被吞掉，问答继续，只是没有记忆。这是功能回退，不是越权。排空不能把“CRUD 已切到 Grant”当成 QA 已排空。

召回是读。写入仍只来自第 1.1 节的 HTTP 路由。`expire_due` 会写，但生产路由和 QA 都不调用它；仓库内唯一调用在测试。仓库外是否另有调用方，缺乏证据。

## 4. 后台任务和独立进程

已由代码确认，当前仓库的运行形态是：

- `deploy/docker-compose.yml` 只编排 PostgreSQL、Redis、MinIO。注释写明应用进程各自启动。没有 Java 或 Python 服务，没有副本数。
- 本地文档启动一条 `uvicorn app.main:app`，示例是 `--workers 1`。代码没有 Celery、APScheduler 或 cron。
- 每个 Python 进程在 `InfraResources.open` 里打开自己的两个 `agent_app` 池：业务池最多 4 条连接，checkpoint 池另有最多 4 条。Java 业务池和可选的 `authorization-grant` 池是另外的进程、另外的角色。
- `MemoryService.expire_due` 没有生产调度入口。

缺乏证据：生产或预发实际有几个 Java 进程、几个 Uvicorn worker、是否有仓库外的脚本主机。本文不把“本机文档写了一个 worker”当成未来部署只有一个进程。

## 5. 数据库连接池和会话排空能力

已由代码确认：

- 业务池在 `lifespan` 的 `finally` 里调用 `PostgresResources.close`，再 `pool.close()`。checkpoint 池同样在进程关闭时 `close()`。
- 这发生在 ASGI lifespan 退出时。仓库没有配置 Uvicorn `timeout_graceful_shutdown`，也没有进程管理器的停止超时。
- Knowledge QA 的 SSE 在 `stream_events` 整个生成期间持有线程锁。Memory 事务只覆盖 `recall` 那一段，随后连接归还业务池；LangGraph 继续使用 checkpoint 池。
- GUC 是 `set_config(..., true)`，事务结束即消失。空闲池连接上看不到这些 GUC。
- 连接没有设置 `application_name`，没有协议版本 GUC，健康检查也不报告模式。`pg_stat_activity` 里新旧 Python 都是 `agent_app`。

因此：

- 可以确认“这个进程的生命周期结束并且 `pool.close()` 已返回”。这只覆盖被正确停止的那一个进程。
- 不能用“当前 `query` 里没有 `set_config`”证明旧进程已退出。空闲连接本来就没有 GUC。
- 不能用“仍有 `app.tenant_id`”证明它是旧 Memory 客户端。checkpoint、检索和 fence 也会设置它。
- 事务进行中的 `pg_stat_activity.query` 如果包含四个 Memory GUC 且没有 `auth.consume_grant`，可以作为旧 Memory 事务的辅助信号。它只在语句可见的窗口内有效，不能单独作为排空完成条件。仅为设计。

正在执行的请求是否会在停止接流后自然结束，取决于进程管理器是否等待 lifespan。仓库没有这个超时配置。缺乏证据。

## 6. 当前缺少的实例识别能力

已由代码确认，下面这些能力都不存在：

- Python 不向 Java 或健康检查暴露授权模式和版本。
- Java 不读取 Python 的模式。
- 数据库会话不能区分旧 Memory 进程、新 Grant 进程、checkpoint 池和检索连接。
- 没有实例注册表、发布版本或连接代际。

所以“配置已改、健康检查通过、最近没有 Memory 请求”都不是旧实例已退出的证据。

## 7. 授权 007 的执行前检查表

授权 007 文件是 `007_replace_memory_guc_policies.sql`。它在一个 `DO` 块里删除五条 GUC policy，并增加 restrictive policy。它要求 `auth.confirm_old_python_drained=yes`，也要求 006 的 context policy 已经存在。它自己不关闭连接。已由代码确认。

下面每一项都是仅为设计的门槛。任一项不通过就停止，不执行 007。

| 门槛 | 检查对象 | 检查方法 | 通过条件 | 证据 | 不通过时 |
| --- | --- | --- | --- | --- | --- |
| G0 | 目标库身份 | 只读核对库名、端口、`system_identifier` | 与当次变更单一致，且不是未获批准的库 | 会话查询结果 | 停止 |
| G1 | 006 已在目标库生效 | 读取 `pg_policy` | 八条 context policy 和带 `NOT EXISTS current_context` 的五条 GUC policy 都在，RLS 仍 FORCE | `pg_policy` 原文 | 停止，不用 007 代替 006 |
| G2 | QA 代码已不再默认 legacy | 已发布产物里的 `build_knowledge_qa_runtime` | 召回使用与 HTTP 相同的 Grant 模式，并且没有 Grant 时失败关闭，而不是吞掉错误后继续 | 发布版本和代码差异 | 停止。只改环境变量不算通过 |
| G3 | 新进程配置完整 | 新 Java、新 Python 的启动日志和失败注入 | 缺 writer、票据存储、`agent_authorizer`、Java 地址或内部令牌时进程拒绝启动 | 启动日志；缺配置的一次演练记录 | 停止 |
| G4 | 旧产物停止接新请求 | 每个旧进程，不只是负载均衡成员 | 旧监听已关闭或旧进程已收到停止信号 | 进程表和监听端口，不是健康检查 | 停止 |
| G5 | 在途工作结束 | 旧进程上的 HTTP Memory、QA `ask`、QA SSE、LangGraph | 这些请求已结束或已按变更单明确中止 | 应用请求计数降到零，加上进程侧连接借用为零 | 继续等待；超时后停止变更，不把超时当成排空 |
| G6 | 旧池关闭 | 旧 Python 业务池和 checkpoint 池 | `pool.close()` 已返回，或进程 pid 已不存在 | 关闭日志和操作系统进程列表 | 停止 |
| G7 | 数据库会话 | `pg_stat_activity` 中 `usename=agent_app` | 要么没有旧 pid 对应后端，要么在无法区分新旧时，目标库上完全没有应用 `agent_app` 后端 | 查询结果，包含 pid、`application_name`、`backend_start`、`state` | 有无法归属的 `agent_app` 会话就停止。不能宣布排空完成 |
| G8 | 新旧没有混跑 | 全部仍会访问 Memory 的 Python 进程 | 都是通过 G2 的同一产物，模式日志都是 grant | 进程清单加启动日志 | 停止 |
| G9 | 007 的确认值只在目标会话设置 | 迁移会话 | `auth.confirm_old_python_drained=yes` 只存在于这次已核对身份的会话 | 会话参数 | 停止 |

G7 是硬门槛。在补上会话身份之前，唯一可证明的做法是：先停掉所有会连接该库的 Python，确认 `agent_app` 应用后端为零，再启动已通过 G2 的新进程。滚动混跑无法用今天的数据库视图证明。

## 8. 生产切换顺序

仅为设计。本文不批准其中任何一步进入生产。

1. 先完成 G2 的代码改造并单独发布到非生产环境。当前 QA 构造是旧依赖，不改代码就不能排空。
2. 生产执行 006 之前：核对库身份，确认 `auth` 角色和 006 前置对象，保留可恢复的备份。当前 006 文件拒绝数据库名 `enterprise`。要在生产执行，必须另有一次批准去修改这个守卫。Day89 的 Shadow 通过不包含这步。
3. 006 之后、007 之前：没有 context 的旧 GUC 事务继续按 Phase A 工作；有 context 时 GUC policy 不再放行。这个窗口允许旧 HTTP Memory 和新 Grant HTTP Memory 同时存在。QA 在代码未改前仍是旧 GUC。
4. Java 和 Python 的 HTTP Memory 一起切到 grant。只切一侧时：Java legacy 加 Python grant 会因为没有 `grant_id` 而失败关闭；Java grant 加 Python legacy 会在 legacy 服务里仍然消费 Grant。两种都不作为长期混跑。
5. 按第 7 节排空所有仍包含旧 QA 构造或旧默认模式的进程。
6. 只有 G0 到 G9 都有证据之后，才允许在该库的单独会话里讨论授权 007。
7. 009 不进入这次切换。它改的是 checkpoint 和 `thread_run`，history 与 prune 仍没有应用设计，permissive 阶段仍保留 GUC policy。Memory 排空不能代替 checkpoint 排空。

## 9. 回滚限制

已由代码确认，并结合 Day90 的 Shadow 结果：

- `rollback_memory_policies.sql` 把 Memory policy 恢复成 `005_memory.sql` 的 GUC 形状，删除 context policy、写保护函数，并 `IF EXISTS` 删除 007 的 restrictive policy。它不恢复“006 的 GUC 加 context”这个中间状态。
- 该文件同样拒绝数据库名 `enterprise`。Shadow 回滚成功没有打开生产回滚。生产回滚仍要另批守卫变更、备份和演练。
- 007 之后，只含 GUC、不消费 Grant 的旧 Python 不能直接启动。要让旧二进制重新工作，需要先恢复 GUC policy，而不是只重启旧进程。
- 从 007 回到 006 的形状，现有回滚文件做不到。它会回到 005。回到 006 还要在恢复之后重新执行 006。这是方案限制，不是本次操作。
- 回滚不删除 Memory 行，也不恢复 checkpoint 授权。009 的问题不能靠这份 Memory 回滚解决。

## 10. 尚未解决的问题

P0：

- `build_knowledge_qa_runtime` 固定 `MemoryService(pool)`。进程级 Grant 配置覆盖不到 QA。授权 007 前必须先改这条链。已由代码确认，尚未修改。
- 数据库会话不能区分新旧 `agent_app`。在补上身份或接受全量停机之前，不能宣布排空。已由代码确认。
- 006、007 和回滚文件都拒绝 `enterprise`。生产执行路径本身还未打开。已由代码确认。

P1：

- Java 与 Python 没有协议版本握手。已由代码确认。
- `expire_due` 没有生产入口，但方法仍走同一套 GUC 事务。若仓库外后来接上调度，会变成新的旧客户端。缺乏仓库外证据。
- 进程停止是否等待 SSE 和 LangGraph，取决于仓库外的进程管理器。缺乏证据。
- 人工授权脚本没有调度，但排空期间仍要禁止它们连接目标库。仅为设计。
