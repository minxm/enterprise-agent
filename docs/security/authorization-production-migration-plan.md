# 正式授权 Schema 迁移与分阶段切换方案

状态：设计文档。Day72 修订了授权请求和凭证的生命周期。仍然没有创建生产 `auth`，没有创建正式 `agent_authorizer`，没有执行 `database/postgres/drafts/008_auth_context.sql`，也没有修改生产 RLS、应用代码或数据库数据。

本文以 2026-11-27 的代码和 Day72 影子为准。`008` 草稿停留在 Day66 的 Memory 与 Run 结构，不能当作统一模型的实施脚本。Day71 影子保留为修订前的记录；它的 `cleanup_expired_grants` 会删除尚未消费的过期凭证，不能抄进正式脚本。

## 1. 当前架构和风险

生产库是同一个 PostgreSQL 16 实例上的两个 schema：

- `business` 由 Flyway、`business_migrator` 和 `business_app` 使用。Java 主数据源强制用户名为 `business_app`，`search_path` 为 `business`，事务管理器标记为 `@Primary`。
- `agent` 由 Python 独立迁移、`agent_migrator` 和 `agent_app` 使用。Python 连接池 `search_path=agent`，最大 4 个连接。生产环境只核对 `agent.schema_migrations`，不在启动时执行迁移 SQL。

当前授权边界是应用先验证身份，再在事务内写入 GUC。RLS 读取这些 GUC。GUC 不是凭证。`agent_app` 自己可以 `set_config`，所以数据库不区分“Java 已经批准”和“Python 进程自己声明”。

已上线的身份和并发机制：

| 机制 | 代码位置 | 职责 | 不能替代的对象 |
| --- | --- | --- | --- |
| Memory Ticket | `MemoryTicketStore`，前缀 `memory-ticket:v1:` | Java 把已核对的 tenant、actor、动作和读写标志放入 Redis；Python 一次性兑换 | 数据库 RLS |
| Knowledge QA Ticket | `KnowledgeQaTicketStore`，前缀 `knowledge-qa-ticket:v1:` | 流式和历史查询的一次性身份 | Run 授权、Redis 锁 |
| Actor Ticket | `ActorTicketStore`，前缀 `actor-ticket:v1:` | 合同等业务调用 | Knowledge QA |
| Redis 线程锁 | `RedisThreadLock` | 同一 tenant+thread 的互斥租约 | 数据库授权和 fencing |
| Fencing | `agent.thread_run.fence`，`FencedPostgresSaver` | 同一事务内先更新 fence，再写 checkpoint | Redis 锁、授权表 |
| Memory RLS | `005_memory.sql` | 按 `app.tenant_id`、`app.actor_id`、`app.tenant_memory_read`、`app.tenant_memory_write` 过滤 | Ticket 本身 |
| Checkpoint RLS | `007_checkpoint_rls.sql` | 只比较 `app.tenant_id` 与 `thread_id` 的租户段 | actor、Run 授权 |
| Knowledge RLS | `001_knowledge.sql` | 文档和 chunk 只比较 `app.tenant_id` | QA Run 授权 |
| `thread_run` RLS | `006_thread_run.sql` | fence 行只比较 `app.tenant_id` | checkpoint 内容 |

`MemoryService.expire_due` 存在，但内部 HTTP 路由不调用它。`tests/test_internal_memory.py` 明确要求路由源码中不出现 `expire_due`。当前实现没有批次上限，`updated_by` 使用调用方 actor。Day69 影子契约使用固定系统维护者，并限制批次。两者还不是同一行为。

Java 授权池已经存在，但是可选的。`AuthorizationDataSourceCondition` 在四个配置都为空时不创建 bean；部分配置会启动失败。Writer 不是 `@Component`。`issueMemory`、`issueRun`、`issueExpire` 都走这个池，自动提交，不加入业务事务。没有任何生产客户端调用它们。

主要风险：

1. 直接把 Day69 的限制性 RLS 加到生产表上，旧 Python 只设置 GUC，限制性策略会把这些事务全部滤成空结果。
2. `008` 允许授权角色直接 `INSERT` 凭证表，也没有 `expire_grant`。按它执行会偏离已验证模型。
3. `agent_migrator` 不是超级用户，也没有 `CREATEROLE`。Python 迁移器不能创建正式角色，不能把 schema 交给另一个属主。
4. Knowledge 检索、入库、向量化和评测都调用 `tenant_transaction`。QA 切换不能单独改 `knowledge_document` 的 RLS。
5. Checkpoint 写入、历史读取、删除和 prune 都在 `FencedPostgresSaver` 的事务里只设置 `app.tenant_id`。授权上下文必须进入同一个事务，不能先提交再写 checkpoint。
6. `transaction_context` 在提交后仍保留行。Day69 没有验证清理函数。正式运行会持续增长。
7. 凭证超过 3 分钟只表示当前不能消费。重试窗口内它仍可刷新。若清理任务先删掉这行，签发又把“台账还在、凭证行不在”读成 `consumed`，同一次请求就无法重试，从未执行的操作也会被记成已消费。Day71 影子已经出现这个结果。正式契约改由第 4.1 节的请求状态判断，不以凭证行是否存在判断消费。

## 2. 正式 Schema 结构

正式 schema 名称使用 `auth`。对象以 Day69 的 `auth_unified_shadow` 为行为基线，不复制影子里的 `memory_item` 和 `memory_audit`。生产记忆表继续留在 `agent`。

授权表不开启 RLS。这些表没有面向租户的行，保护方式是收回 PUBLIC、`agent_app`、`agent_authorizer` 和 `business_app` 的表权限。函数使用 `SECURITY DEFINER` 并且 `search_path = pg_catalog`。如果在这些表上打开 `FORCE ROW LEVEL SECURITY`，属主也会被策略约束；Day69 没有验证这条路径，正式建表时不要打开。

### 2.1 表

| 对象 | 属主 | 生命周期 | 约束和索引 | 直接读写者 |
| --- | --- | --- | --- | --- |
| `auth.schema_version` | `agent_auth_owner` | 永久，一行版本号 | 主键 `singleton` | `agent_app`、`agent_authorizer` 只可 `SELECT` |
| `auth.authorization_request` | `agent_auth_grant_owner` | 见第 4.1 节。`issued` 行一直保留到被终止；`consumed`、`revoked`、`terminated` 至少保留到 `created_at` 之后 30 天 | 主键 `request_id`；`grant_id` 唯一；`kind IN ('memory','run','expire')`；`status IN ('issued','consumed','revoked','terminated')`；终止必须有 `terminated_at`，撤销必须有 `revoked_at`；过期种类必须有 1–100 的 `batch_limit`、系统 actor、写标志 false；其他种类 `batch_limit` 为空；索引 `(status, created_at)` | 只有属主函数 |
| `auth.authorization_grant` | `agent_auth_grant_owner` | 请求仍为 `issued` 且未超过重试窗口时保留。`expires_at` 不超过 3 分钟，刷新不能晚于重试截止时间 | 主键 `grant_id`；`request_id` 唯一；`resource_type = 'memory'`；索引 `(expires_at)` | 签发插入，消费或终止时删除 |
| `auth.run_grant` | `agent_auth_grant_owner` | 与 Memory 凭证相同，领取前保留在重试窗口内 | 主键 `grant_id`；`request_id` 唯一；thread 非空；`allow_tenant_write` 生成为 false；索引 `(expires_at)` | 签发插入，领取或终止时删除 |
| `auth.expire_grant` | `agent_auth_grant_owner` | 与 Memory 凭证相同 | 动作、actor、批次、读和写都有 CHECK；索引 `(expires_at)` | 签发插入，消费或终止时删除 |
| `auth.run_authorization` | `agent_auth_run_owner` | 领取后 15 分钟，撤销后保留到清理窗口 | 主键 `run_id`；`request_id` 唯一；写标志生成为 false；索引 `(expires_at)`、`(tenant_id, thread_id)` | 领取插入，撤销只更新 `revoked_at` |
| `auth.transaction_context` | `agent_auth_context_owner` | 当前事务；提交后的行等待已验证的清理任务 | 主键 `xact_id`；`run_id` 外键指向 `run_authorization`，`ON DELETE RESTRICT`；过期动作必须有批次，其他动作批次为空；索引 `(run_id)`、`(consumed_at)` | 消费和 attach 插入 |

`authorization_grant.request_id` 不设指向台账的外键。消费后凭证行消失，台账行必须留下，并由 `status = 'consumed'` 记录这个事实。台账不引用凭证行。凭证行不存在本身不是已消费，只有状态列和同一次消费事务提交才是。

`run_id` 是 15 分钟的持有者能力。正式接口不把它返回给浏览器，不写入普通日志。Python 只在进程内保存它。

### 2.2 函数

所有业务函数都是 `SECURITY DEFINER`，`search_path = pg_catalog`，对象名全部带 schema。`PUBLIC` 没有 `EXECUTE`。

| 函数 | 属主 | 可执行角色 | 作用 |
| --- | --- | --- | --- |
| `maintenance_actor()` | `agent_auth_owner` | 授权角色、应用角色、迁移角色 | 返回固定 UUID `ffffffff-ffff-4fff-8fff-ffffffffff01`，标记为 `IMMUTABLE` |
| `memory_claim_allowed(...)` | `agent_auth_grant_owner` | 属主 | Day69 的九种 Memory 动作校验 |
| `run_claim_allowed(...)` | `agent_auth_grant_owner` | 属主 | 只允许两种 QA 动作，thread 非空 |
| `issue_memory_grant` 14 个参数 | `agent_auth_grant_owner` | `agent_authorizer` | 返回 `issued`、`reused`、`consumed`、`terminated` 或 `revoked` |
| `issue_run_grant` 8 个参数 | `agent_auth_grant_owner` | `agent_authorizer` | 写标志固定 false，结果与 Memory 相同 |
| `issue_expire_grant` 6 个参数 | `agent_auth_grant_owner` | `agent_authorizer` | 无读写参数，结果与 Memory 相同 |
| `retry_window()` | `agent_auth_owner` | 三个属主 | 固定返回 15 分钟，不授予登录角色 |
| `finish_existing_request`、`terminate_issued_request` | `agent_auth_grant_owner` | 属主 | 签发和清理内部使用，不授予 `agent_authorizer` 或 `agent_app` |
| `lock_consumable_request`、`mark_request_consumed` | `agent_auth_grant_owner` | 上下文属主、Run 属主 | 消费前锁定并在同一事务中把状态改为 `consumed` |
| `revoke_unconsumed_grant(grant_id)` | `agent_auth_grant_owner` | `agent_authorizer` | 只撤销仍为 `issued` 的凭证。已消费请求返回 false，状态保持 `consumed` |
| `consume_grant(grant_id)` | `agent_auth_context_owner` | `agent_app` | 只删除 Memory 凭证 |
| `consume_run_grant(grant_id)` | `agent_auth_run_owner` | `agent_app` | 创建 15 分钟 Run，并绑定当前事务 |
| `attach_run(run_id)` | `agent_auth_run_owner` | `agent_app` | 后续事务装入同一个 Run |
| `revoke_run(run_id)` | `agent_auth_run_owner` | `agent_authorizer` | 只设置 `revoked_at`，不使用 `FOR UPDATE` |
| `consume_expire_grant(grant_id)` | `agent_auth_context_owner` | `agent_app` | 只删除过期任务凭证 |
| `current_context()` | `agent_auth_context_owner` | `agent_app`、`agent_migrator` | 只返回当前 `pg_current_xact_id()` 的一行 |
| `claim_expire_slot()` | `agent_auth_context_owner` | `agent_app` | 批次计数，超出返回 `42501` |

`agent_migrator` 只有 `current_context()` 的执行权，用来让维护策略在需要时读取上下文。它不能签发、消费或撤销。

`cleanup_expired_grants`、`cleanup_retired_requests` 归凭证属主。`cleanup_finished_contexts` 归上下文属主。`cleanup_finished_runs` 归 Run 属主。四个函数都不授予 `agent_authorizer` 或 `agent_app`。删除范围、批量和锁在第 4.1 节。Day72 影子已经覆盖打开事务、Run 外键和审计行。正式环境在迁移脚本审查通过前不安排定时任务。

### 2.3 生产表上的策略

正式 RLS 仍建在 `agent` 的现有表上，不建在 `auth` 上。策略调用 `auth.current_context()`。`business` 的策略继续使用自己的 GUC，本方案不改 Flyway 管理的业务表。

切换完成前，旧进程仍然只设置 GUC。Phase 3a 在同一个事务里重写五条 GUC 策略：原有表达式保留，并增加 `NOT EXISTS (SELECT 1 FROM auth.current_context())`。上下文策略仍然是 permissive，并且只在上下文声明匹配时成立。一个事务因此只有一种有效模式。没有上下文时，GUC 路径与生产表达式一致。已经消费出上下文时，GUC 策略不再贡献任何行，声明不匹配时结果为空，不会退回 GUC。这不是再加一条 permissive 策略，也不是“必须有上下文”的限制性策略。限制性策略仍要等旧进程退出后再加。

`agent_migrator` 的 maintainer 策略保留。后续限制性策略要允许 `current_user = 'agent_migrator'`，否则迁移角色在 `FORCE RLS` 下无法维护。

Memory 的上下文策略按动作区分：

- `memory_list_user`：同一租户、`scope = user`、`user_id = actor`，写标志 false。
- `memory_list_tenant` 和 tenant 读写：同一租户、`scope = tenant`，并且上下文中的读或写标志为 true。
- `memory_get`：同一租户，并且 memory id 等于凭证。读取动作不接受写动作的新旧两张图像。
- `memory_update`、`memory_archive`、`memory_delete` 分三张 SELECT 策略。PostgreSQL 会把 SELECT 的 USING 同时用于 UPDATE 的旧行和新行，所以每张策略只接受该动作的两张合法图像：update 是同一资源且 status 仍为 active，version 为 expected 或 expected + 1；archive 是旧行 active 且 version = expected，或新行 archived 且 version = expected + 1；delete 是旧行尚未删除且 version = expected，或新行 deleted 且 version = expected + 1。UPDATE USING 只匹配旧行，WITH CHECK 只匹配新行。用户范围还要 user_id 等于 actor；租户范围还要 user_id 为空且允许租户写。archive 和 delete 不能改身份字段，由 memory_item 上的 BEFORE UPDATE 触发器对照旧行和新行，不替换审计触发器。
- `memory_expire_due`：同一租户中到期的个人行和租户共享行；更新只能把 `active` 改为 `expired`；内容和审计 actor 由触发器限制。
- QA 的 `resource_type = knowledge` 不能通过 Memory 策略看到或修改记忆。

Checkpoint 和 `thread_run` 的上下文策略比较租户，以及 `thread_id` 的租户段。它们不因为同一个租户 id 自动获得 Memory 写权限。

Knowledge 文档和 chunk 的切换单列，因为入库、检索、向量化和评测都依赖 `tenant_transaction`。QA Run 上线本身不修改这两张表的策略。

### 2.4 触发器

生产 `memory_audit` 已有 `memory_audit_immutable`。正式过期切换增加一个只针对过期动作的 `BEFORE UPDATE` 触发器：拒绝修改 content、sha、metadata、到期时间、租户、用户和 scope；`updated_by` 必须等于上下文 actor；版本只能加一。这个触发器不能替代现有审计触发器。

Day69 的影子触发器建在影子表上。生产触发器必须在 `agent.memory_item` 上另行创建，并先在复制表上重放现有行结构。

### 2.5 回滚依赖

删除顺序只能从没有依赖的一端开始：先停用新增的生产策略和触发器，再停止应用调用，最后才处理 `auth` 中的行。`transaction_context.run_id` 外键会挡住删除仍被引用的 `run_authorization`。通用回滚不使用 `DROP SCHEMA auth CASCADE`。只有 Phase 1 尚未被任何生产策略引用、且台账确认没有需要保留的审计行时，才允许按第 12 节的有限脚本删除空 schema。

## 3. 正式角色权限矩阵

现有角色保持 Day70 审查时的属性：`agent_app`、`agent_migrator`、`business_app`、`business_migrator` 都不是超级用户，没有 `BYPASSRLS`，没有 `CREATEROLE`。本方案不扩大这些属性。

| 角色 | 登录 | SUPERUSER | BYPASSRLS | CREATEROLE | 连接库 | schema USAGE | 表 DML | 函数 | SET ROLE |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `agent_auth_owner` | NOLOGIN | 否 | 否 | 否 | 否 | 拥有 `auth` | 拥有 `schema_version` | 拥有 `maintenance_actor()` | 不授予任何人 |
| `agent_auth_grant_owner` | NOLOGIN | 否 | 否 | 否 | 否 | USAGE | 拥有台账和三张凭证表 | 拥有签发函数和声明校验 | 不授予任何人 |
| `agent_auth_context_owner` | NOLOGIN | 否 | 否 | 否 | 否 | USAGE | 拥有 `transaction_context`；被授予删除 Memory 和过期凭证、读取台账 | 拥有消费、上下文、批次函数 | 不授予任何人 |
| `agent_auth_run_owner` | NOLOGIN | 否 | 否 | 否 | 否 | USAGE | 拥有 `run_authorization`；被授予删除 `run_grant`、更新台账 `run_id`、插入上下文 | 拥有领取、attach、撤销 | 不授予任何人 |
| `agent_authorizer` | LOGIN | 否 | 否 | 否 | CONNECT | USAGE | 无 | 三个 `issue_*` 和 `revoke_run` | 不能变成属主 |
| `agent_app` | LOGIN，已有 | 否 | 否 | 否 | 已有 CONNECT、TEMP | 增加 `auth` 的 USAGE | 不能读写授权表和上下文表；原有 `agent` 表权限不变 | `consume_*`、`attach_run`、`current_context`、`claim_expire_slot` | 不能 `SET ROLE` 到迁移角色或属主 |
| `agent_migrator` | LOGIN，已有 | 否 | 否 | 否 | 已有 | 增加 `auth` 的 USAGE | 不授予授权表 DML | 只有 `current_context()` | 应用角色不是它的成员 |
| `business_app` | LOGIN，已有 | 否 | 否 | 否 | 已有 | 不授予 `auth` | 无 | 无 | 无 |

`NOINHERIT` 用于全部新建授权角色。即使有人误授角色成员，也不会自动继承属主权限。实施时还要检查 `pg_auth_members`，确认应用角色没有这些成员关系。

`agent_authorizer` 不授予 `agent` 或 `business` 的 USAGE。它不能读记忆，也不能读合同。

跨属主写入必须是显式 GRANT，并且只授给函数属主，不授给登录角色。Day66 验证过拆分属主，但那次没有过期表，而且授权角色持有凭证表 `INSERT`。Day69 验证过取消直接 DML 和过期表，但使用了单一属主。正式 ACL 是两者的组合，尚未在影子中整套重跑。这是实施前的阻断项。

## 4. 授权函数契约

签发窗口是 `(clock_timestamp(), clock_timestamp() + interval '3 minutes']`。这是单次消费期限，不是请求的重试期限。Run 领取后的授权窗口是 15 分钟。重试窗口也是 15 分钟，但从台账 `created_at` 起算，两者互不延长。签发结果有五种，都是成功返回的结果列，不是新的 SQLSTATE：

- `issued`：新台账行和新凭证行已经写入，状态为 `issued`。
- `reused`：同一 `request_id` 和同一声明仍可刷新。返回原来的 `grant_id`。凭证行不增加。
- `consumed`：状态已经是 `consumed`。调用方不得再创建业务写操作，也不得更换 `request_id`。
- `terminated`：已超过重试窗口。返回原来的 `grant_id`，不插入新凭证。
- `revoked`：未消费凭证已被 `revoke_unconsumed_grant` 撤销。返回原来的 `grant_id`，不插入新凭证。

`consumed` 只在消费事务提交后出现。凭证超过 3 分钟、凭证行被清掉、或者请求被终止，都不能返回 `consumed`。Run 在领取之后被 `revoke_run` 撤销时，请求状态保持 `consumed`；再次签发仍返回 `consumed`，`attach_run` 返回 `28000`。这两种撤销不是同一个结果。

错误码保持影子契约：

- `22023`：声明不合法，包括用户 actor 签发过期任务、列表权限被放大、窗口越界。
- `23505`：同一 `request_id` 的声明不一致，或种类不一致。
- `28000`：凭证不存在、已过期、种类不匹配、Run 已撤销或已过期。
- `55000`：当前事务已经绑定另一个上下文。
- `42501`：没有执行权、批次超出、过期触发器拒绝。
- `428C9`：试图写入生成列 `allow_tenant_write`。

Memory 动作和标志：

| 动作 | scope | 读 | 写 | memory id | version |
| --- | --- | --- | --- | --- | --- |
| `memory_create_user` | user | false | false | 空 | 空 |
| `memory_create_tenant` | tenant | 按调用方 | true | 空 | 空 |
| `memory_list_user` | user | false | false | 空 | 空 |
| `memory_list_tenant` | tenant | true | false | 空 | 空 |
| `memory_list_visible` | 空 | true | false | 空 | 空 |
| `memory_get` | 空 | 按调用方 | false | 必填 | 空 |
| `memory_update`、`memory_archive`、`memory_delete` | 空 | 按调用方 | 按调用方 | 必填 | 大于等于 1 |

用户不能通过把自己的列表授权改成读 true、写 true 来获得租户管理员权限。租户写权限只来自 Java 已经根据 `memory:manage_tenant` 作出的决定，再写入签发参数。Python 不能在消费后改大这些标志。

QA 动作只有 `knowledge_qa_stream` 和 `knowledge_qa_history`。两者都绑定 tenant、actor、thread，写标志恒为 false。

过期动作只有 `memory_expire_due`。actor 必须是 `maintenance_actor()`，批次 1–100，读写都是 false，只绑定一个 tenant。

调用者绑定不使用 `session_user` 或客户端传入的 `actor_id`。所有 Python 请求共用 `agent_app`。签发方生成至少 43 字符的调用证明，数据库只保存 SHA-256。`consume_*` 必须同时提供 `grant_id` 和这份证明。证明不匹配时凭证保持 issued，不生成上下文。证明本身仍是持有者凭证；拿到证明的人可以在另一条连接上消费一次。这不是按数据库登录角色区分业务用户。

Day81 确认这条边界仍然成立，并且不能把它写成调用者绑定。Java 可信调用者是认证后的 `AuthenticatedUser`：`BearerTokenFilter` 从已验证的用户写入 `TenantContext`，`MemoryController` 用 `user.userId()` 签发 Memory Ticket。Python 只兑换这张票据，请求体和 GUC 不能改身份。`AuthorizationGrantWriter` 仍按 14 个参数调用 `issue_memory_grant`，没有生成或传递 `caller_proof`，也没有被 `MemoryAgentClient` 调用。数据库消费函数只核对 `grant_id` 与证明摘要，不接收当前 HTTP 请求。因此同时持有两者的另一条 `agent_app` 连接可以消费一次；消费上下文仍是签发时的声明。Redis `GETDEL` 与这次数据库消费不在同一个事务里，不能互相充当成功依据。

消费函数不接受 tenant、actor 或 SQL。Python 在同一事务中消费后立即调用 `current_context()`。上下文与已兑换票据的 tenant、actor、动作和 thread 不一致时，回滚整个事务。回滚会恢复刚删除的凭证，并把状态恢复为 `issued`。

### 4.1 授权请求和凭证生命周期

`expired` 不是台账状态。它只表示凭证行还在、`expires_at <= clock_timestamp()`，而请求仍是 `issued` 且还在重试窗口内。

| 状态 | 进入条件 | 凭证行 | 再次用原请求号签发 | 再次消费 |
| --- | --- | --- | --- | --- |
| `issued` | 首次签发提交 | 存在。超过 3 分钟后可以仍在，直到刷新或终止 | 窗口内返回 `reused` | 未过期则成功；已过期返回 `28000`，状态不变 |
| `consumed` | 消费函数在同一事务中删除凭证、写入上下文并提交 | 删除 | `consumed` | `28000` |
| `revoked` | `revoke_unconsumed_grant` 提交，且当时状态为 `issued` | 删除 | `revoked` | `28000` |
| `terminated` | `created_at + 15 minutes <= clock_timestamp()`，由再次签发或 `cleanup_expired_grants` 写入 | 删除 | `terminated` | `28000` |

时间规则：

1. 起算字段是 `authorization_request.created_at`，由数据库在首次插入时写入。刷新只改凭证的 `expires_at`，不改 `created_at`，因此不能把重试窗口无限往后推。
2. 重试窗口固定为 `auth.retry_window()`，即 15 分钟。它不是 GUC，应用不能改。15 分钟覆盖第 5.5 节的超时、断连、进程重启和消费回滚；它短于 30 天台账保留，避免一张未消费凭证被刷新成长期能力。
3. 凭证仍未过期时，再次签发返回 `reused`，不改 `expires_at`。
4. 凭证已过期且 `clock_timestamp() < created_at + 15 minutes` 时，把 `expires_at` 改成 `least(调用方新值, created_at + 15 minutes)`，返回原来的 `grant_id` 和 `reused`。新的截止时间必须晚于当前时间；否则转入 `terminated`。
5. 到达 15 分钟时，把状态改为 `terminated` 并删除凭证行。以后的同声明签发继续返回 `terminated`。
6. 消费必须和后续业务写入处在同一个数据库事务。提交后状态才是 `consumed`。回滚后状态仍是 `issued`，凭证行恢复，再次签发返回 `reused`。
7. 台账保留从同一个 `created_at` 起算 30 天。`cleanup_retired_requests` 只删除 `consumed`、`revoked`、`terminated`，并且没有凭证行、`run_authorization` 或 `transaction_context` 引用的行。`issued` 行即使超过 30 天也不删，避免还没终止就被当成新请求。
8. 终止行在 30 天内被删掉之前，原 `request_id` 不能再得到有效授权。满 30 天且引用都已消失之后，清理可以删除台账行。行删除后主键不复存在，再次签发会得到新的 `grant_id` 和 `issued`。这是幂等保证的终点。调用方不得重试创建时间超过 30 天的请求号。`memory_audit` 不由授权清理函数修改或删除，历史证据留在审计表。

`cleanup_expired_grants` 每次最多处理 500 个请求，按 `created_at, request_id` 排序，对台账使用 `FOR UPDATE SKIP LOCKED`，先锁台账再删凭证。它允许：

- 终止已经超过 15 分钟、状态仍为 `issued`、且没有 `transaction_context` 或 `run_authorization` 引用的请求，并删除对应凭证。
- 删除状态已经是 `terminated`、`revoked` 或 `consumed` 的过期残留凭证，但该 `grant_id` 仍被 `transaction_context` 引用，或该 `request_id` 仍有 `run_authorization` 时跳过。

它不允许：

- 删除仍在 15 分钟重试窗口内的未消费凭证，即使 `expires_at` 已过。
- 把任何请求改成 `consumed`。
- 删除台账、`transaction_context`、`run_authorization` 或审计行。
- 等待一张正在被签发或消费的台账锁。下一轮再处理被跳过的行。

`cleanup_finished_contexts` 只删除事务号已经早于当前快照 `xmin`、且不是当前事务的上下文。`cleanup_finished_runs` 只删除到期超过 1 天且没有上下文引用的 Run；外键 `ON DELETE RESTRICT` 继续挡住仍被引用的行。Run 行删除后，台账状态仍是 `consumed`，原请求号不会因此再签发。

| 场景 | 返回 | SQLSTATE |
| --- | --- | --- |
| 相同请求、相同声明、凭证未过期 | 原 `grant_id`，`reused`，不改 `expires_at` | 成功 |
| 相同请求、相同声明、超过 3 分钟但仍在 15 分钟内 | 原 `grant_id`，`reused`，凭证行数不变 | 成功 |
| 相同请求、不同声明或不同种类 | 原行不变 | `23505` |
| 超过 15 分钟，台账还在 | 原 `grant_id`，`terminated`，凭证行删除 | 成功 |
| 状态已是 `consumed` | 原 `grant_id`，`consumed` | 成功 |
| 未消费凭证已撤销 | 原 `grant_id`，`revoked` | 成功 |
| 再次消费已消费、已撤销、已终止、已过期或不存在的凭证 | 不写上下文 | `28000` |
| 凭证行不在，但状态仍是 `issued` 且还在窗口内 | 用原 `grant_id` 补回一行，`reused` | 成功 |
| 清理了窗口内过期凭证之后再次签发 | 不会发生删除；结果仍是 `reused` | 成功 |
| 清理了已过窗口的请求之后再次签发 | `terminated`，不是 `issued`，也不是 `consumed` | 成功 |
| 清理与签发并发 | 提交后只有一行台账、零行凭证、结果 `terminated`。被锁住的行本轮跳过 | 成功。调用方自己设置 `lock_timeout` 时可能得到 `55P03` |
| 清理与窗口内消费并发 | 未提交的上下文保留。回滚后 `reused`。提交后 `consumed`，重复消费 `28000` | 消费失败时 `28000` |
| 清理与已过窗口的消费并发 | 消费失败，状态最终是 `terminated` | `28000` |
| 消费事务回滚后重试 | `reused`，状态回到 `issued` | 成功 |
| 当前事务已绑定别的上下文 | 不消费第二个凭证 | `55000` |
| 终止时请求仍被上下文或 Run 引用 | 不把引用中的请求标成新的可用凭证 | `55000` |
| 声明不合法或签发窗口越界 | 不写行 | `22023` |

已有 SQLSTATE 不改。`terminated` 和 `revoked` 是新的结果值，原因是它们和 `consumed` 一样属于正常的关闭结果，调用方要拿到原来的 `grant_id` 去做审计核对。当前 Java Writer 只接受 `issued`、`reused`、`consumed`，遇到另外两个值会抛出 `02000`。这是失败关闭，但 Phase 2 前必须改成明确拒绝且不更换请求号。本日不改生产 Writer。

## 5. Day69 五项兼容问题的最终决策

### 5.1 并发首次签发

隔离级别保持 PostgreSQL 默认的 `READ COMMITTED`。不把正式路径改成 `SERIALIZABLE`。

一个 `request_id` 只允许一行台账。函数在同一个子事务中先插入台账，再插入对应凭证。两步一起提交。并发的第二个会话会碰到主键冲突。函数捕获 `unique_violation` 后重新读取胜出的那一行：

- 声明完全相同：按第 4.1 节返回胜出者的 `grant_id` 和 `reused`、`consumed`、`terminated` 或 `revoked`。状态仍是 `issued` 时，凭证行不在也返回 `reused` 并补回原来的 `grant_id`，不返回 `consumed`。第二个会话自己生成的 `grant_id` 丢弃。
- 声明或种类不同：返回 `23505`，不更新胜出行。
- 冲突发生在 `grant_id` 而台账中没有这个 `request_id`：返回 `23505`，文案固定为 grant id 已被使用。不把这个冲突解释成成功。

Java 在网络重试时继续使用原来的 `request_id` 和原来的声明。超时、连接重置和进程重启都不得生成新的请求号。

这个分支来自 Day66 的 `EXCEPTION WHEN unique_violation`。Day69 的签发函数没有该分支，也没有并发测试。实施 SQL 前要在独立影子中跑两个并发会话。

测试场景：

1. 两个会话同时首次签发同一 `request_id`、同一声明。结果都是同一个 `grant_id`，一个 `issued`，一个 `reused`，凭证表只有一行。
2. 一个会话提交后，另一个会话用不同 tenant、actor、动作、资源或批次签发。后者得到 `23505`，原行不变。
3. 一个会话用 Memory 请求号调用 Run 或过期签发。得到 `23505`。
4. 胜出事务在插入台账后、插入凭证前回滚。失败者随后可以正常 `issued`，仍然只有一行。
5. Java 侧用同一个 `request_id` 连续调用两次。第二次不是新的 UUID。

### 5.2 同一 Run 重复 attach

正式行为恢复 Day66，不采用 Day69 的“第二次一律 `55000`”。

| 情况 | 结果 |
| --- | --- |
| 当前事务没有上下文，Run 未撤销、未过期、写标志为 false | 插入上下文，返回 `run_id` 和原 thread |
| 当前事务已经绑定同一个 `run_id` | 幂等返回原 thread，不插入第二行 |
| 当前事务已经绑定另一个 `run_id` 或另一种授权 | `55000` |
| Run 已撤销、已过期或不存在 | `28000` |
| 跨租户或跨用户 | 函数不接收客户端传来的 tenant。调用方若拿着别人的 `run_id`，会装入那个 Run 自己的租户。Python 必须用票据核对 `current_context()`，不一致就回滚 |

选择幂等的原因：QA 的检索、记忆召回和 checkpoint 可能在不同层重复进入同一事务。Day69 的严格拒绝会把合法的第二次调用变成故障。不同 Run 仍然拒绝，避免一个事务混用两个租户。

`run_id` 被视为密钥。正式设计不增加客户端可伪造的 tenant 参数，因为那会让调用方自己声明身份。核对放在 Python，在同一事务内完成。

### 5.3 过期凭证约束

数据库约束和函数约束同时生效。Java 的 `validateExpire` 只是提前拒绝，不能代替数据库。

`expire_grant` 增加：

- `action = 'memory_expire_due'`
- `actor_id = auth.maintenance_actor()`
- `batch_limit BETWEEN 1 AND 100`
- `allow_tenant_read = false`
- `allow_tenant_write` 为生成列且恒为 false

台账对 `kind = 'expire'` 重复这些约束。消费函数再次检查写标志、actor、种类、批次和租户与台账一致。上下文中的批次写入 `transaction_context.batch_limit`。现有 `MemoryService.expire_due` 是一条集合 UPDATE，不会逐行调用 `claim_expire_slot()`。因此 `memory_context_write_guard` 在过期动作的每一行上调用它；达到上限返回 `42501`，整句回滚，不留下部分过期。应用代码不要在同一条 UPDATE 里再调用一次，否则同一行会扣两次批次。

触发器要求旧状态为 `active`，新状态为 `expired`，旧到期时间非空且已经到达，内容字段不变，`updated_by` 等于上下文 actor。审计插入要求 `action = 'expire'` 且 actor 等于系统维护者。

过期任务不进入内部 HTTP 路由。执行者是独立作业：授权池签发，应用池在另一个事务中消费和更新。作业失败时用原 `request_id` 重试。15 分钟内得到 `reused`；超过之后得到 `terminated`，不得更换请求号再签一张。它不能改成普通用户可调用的接口。

这个契约比当前 `expire_due` 更宽：可以处理该租户内其他用户的到期个人记忆和租户共享记忆，同时批次和审计 actor 更严。切换前要单独做行为差异验收，不能把现有函数直接指到新策略上。

### 5.4 request_id 全局语义

`request_id` 在 `auth.authorization_request` 中全局唯一。同一个值不能先做 Memory 再做 Run 或过期任务。跨种类返回 `23505`。

相同声明的重试按第 4.1 节返回 `reused`、`consumed`、`terminated` 或 `revoked`。凭证已消费但客户端没收到响应时，台账状态仍是 `consumed`，再次签发返回 `consumed`。调用方用 `memory_audit.request_id` 或尚未清理的 `run_authorization.request_id` 判断业务是否已经提交；Run 行按第 4.1 节清理后，以台账状态为准。审计表已经有 1 到 128 字符的 `request_id` 列，正式 Memory 写操作要把同一个请求号写进去。

未消费但已经超过 3 分钟、并且 `created_at` 仍在 15 分钟内的凭证，返回原来的 `grant_id` 和 `reused`，并按第 4.1 节刷新 `expires_at`。消费函数在刷新前返回 `28000`，状态保持 `issued`。已消费、已撤销和已终止的请求都不恢复凭证。Day72 影子已验证刷新、终止和清理。

台账按第 4.1 节保留。提前删除一条尚未终止或尚未满 30 天的台账，会让同一个 `request_id` 再签发一张新凭证。清理任务不得删除仍有凭证、Run 或未结束上下文引用的台账，也不得删除状态仍为 `issued` 的台账。

### 5.5 未知提交结果

| 情况 | 调用方行为 |
| --- | --- |
| Java 超时，PostgreSQL 已提交签发 | 用原请求号和原声明重试。得到 `reused` 后继续把同一个 `grant_id` 交给 Python |
| 连接在执行中断开，SQLSTATE 不是明确的声明错误 | 视为结果未知。不返回 `issued`。原请求号重试 |
| Java 进程重启 | 请求号必须来自调用方已经持久化的操作号，不能只放在进程内存。丢失操作号时失败关闭，不生成新号去猜 |
| Redis 可用、PostgreSQL 不可用 | 记忆和 QA 失败关闭。Redis 锁不代表授权已签发 |
| 签发成功，业务事务还没开始 | 凭证还在。业务事务内消费。消费和业务写入必须是同一个 Python 事务 |
| 消费和业务写入一起回滚 | 凭证和 `issued` 状态一起恢复。重试得到 `reused` |
| 消费和业务写入一起提交，客户端没看到响应 | 重试得到 `consumed`。用审计或台账状态确认，不发第二张凭证 |
| 未消费凭证超过 3 分钟，仍在 15 分钟内 | 原请求号和原声明重试，得到 `reused` 和原 `grant_id` |
| 超过 15 分钟，台账还在 | 得到 `terminated`。不得换一个请求号把同一次操作再签一张 |
| 清理之后，请求仍在 15 分钟内 | 得到 `reused`。清理不得把它变成 `consumed` |
| 清理之后，请求已过 15 分钟且台账还在 | 得到 `terminated` |
| 台账已按 30 天规则删除 | 数据库会把它当作新请求并返回 `issued`。调用方不得再使用这个请求号 |
| 授权库连接失败 | `AuthorizationGrantException`。现有文案要求用原请求号重试。禁止把异常当成 `issued` |

签发事务保持自动提交，不加入 Java 的业务 `@Transactional`。Python 侧禁止在一个已提交的事务里消费、又在下一个事务里做业务写入。那样一次成功的消费会把凭证用掉，随后的业务回滚无法恢复凭证。

## 6. Java 接入设计

配置继续使用现有四项：

- `ENTERPRISE_AUTH_DB_URL`
- `ENTERPRISE_AUTH_DB_USERNAME`
- `ENTERPRISE_AUTH_DB_PASSWORD`
- `ENTERPRISE_AUTH_DB_SCHEMA`

正式值是用户 `agent_authorizer`、schema `auth`。URL 不携带 `user` 或 `password`。用户名拒绝 `postgres`、`business_app` 和 `agent_app`。池名称保持 `authorization-grant`，大小 1 到 4，连接超时 250 到 10000 毫秒，`statement_timeout` 5 秒，自动提交。

Writer 继续提供三个方法。调用方不能传 SQL。`issueExpire` 不增加写权限参数。当前实现只接受 `issued`、`reused` 和 `consumed`。Phase 2 接入前必须把 `terminated` 和 `revoked` 当成失败关闭：保留原请求号，不签发替代凭证，也不把 `02000` 当成可以重试出一张新凭证的信号。本日不修改生产 Writer。

请求号由业务操作生成一次。Memory 的请求号与票据和随后的 `memory_audit.request_id` 相同。QA 的流式和历史查询各用自己的请求号，并带上 thread。过期作业按租户和计划时间生成稳定请求号，同一轮重试不换号。

Java 仍先完成现有权限判断和票据签发。数据库签发使用票据里已经确定的 tenant、actor、动作和标志，不从浏览器重新读取。票据兑换失败时，已签发但未消费的凭证按第 4.1 节处理：3 分钟后不能直接消费，15 分钟内可以用原请求号刷新，超过 15 分钟变为 `terminated`。

Phase 2 只让 Java 能签发和查询幂等结果。Python 仍走现有 GUC，直到对应阶段切换。因此 Phase 2 不能把 `grant_id` 当成 Python 已经强制执行的证明。

## 7. Python 事务上下文接入设计

`memory_transaction` 今天在事务开始时写四个 GUC。切换后的顺序：

1. 兑换 Memory Ticket，得到 tenant、actor、动作、标志和请求号。
2. 打开 `agent_app` 事务。
3. 调用 `auth.consume_grant(grant_id)`。
4. 读取 `auth.current_context()`，与票据比较。
5. 比较失败则抛错并回滚。
6. 执行现有 Memory SQL。
7. 正常结束由连接池提交。

过渡期可以暂时保留 GUC 写入，因为旧策略还在。限制性策略生效后，GUC 不再决定可见性，代码仍可保留只读断言，但不能再把 GUC 当作授权。

QA 一次请求至少有三个数据库事务，不能共用一张只可消费一次的 Memory 凭证：

1. `ThreadFenceStore.next_fence` 使用 `tenant_transaction` 更新 `thread_run`。
2. `MemoryService.recall` 使用 `memory_transaction`。召回的写标志保持 false。
3. 检索使用 `tenant_transaction` 读取 knowledge 表。
4. `FencedPostgresSaver._fenced_transaction` 在同一个事务里更新 fence 并写 checkpoint。

因此 Java 对一次 QA 请求签发一张 Run 凭证。Python 领取后得到 `run_id`。fence、检索和 checkpoint 各自在自己的事务里 `attach_run`。召回记忆需要单独的 Memory 读凭证，在召回事务里消费。Run 上下文不能代替这张记忆凭证。

`FencedPostgresSaver` 的改造点是 `_fenced_transaction` 的第一条语句：用进程内注册的 `run_id` 调用 `attach_run`，然后才执行 fence 比较和 checkpoint 写入。`run_id` 放在现有 execution token 的服务端登记中，不放进模型可改的 configurable。Redis 锁仍在图执行期间续约。fence 仍在同一事务中递增比对。三者缺一就失败关闭。

过期作业使用独立进程或管理命令，不注册 HTTP 路由。它使用授权池签发、应用池消费。系统 actor 只出现在授权声明和 `updated_by` 中，不作为数据库登录角色。

连接池 `search_path=agent` 保持不变。所有授权调用写成 `auth.函数名`。池复位不能依赖会话级 `SET`；授权只认当前事务号，旧事务提交后上下文自然失效。

## 8. Memory、Knowledge QA、Checkpoint 切换计划

### Phase 1：建立正式授权 Schema

前置条件：

- 影子重跑通过第 13 节中标记为实施阻断的项目。
- 有超级用户窗口和一次基线备份。
- `to_regnamespace('auth')` 为空，`agent_authorizer` 不存在。
- 确认现有数据卷不会因为设置 `AGENT_AUTHORIZER_PASSWORD` 而在空数据目录上提前执行 `02-authorizer.sh`。当前 Compose 没有传入该变量；现有卷也不会重跑 init。

迁移：

1. 超级用户执行角色引导。脚本只创建五个授权角色并授予 `agent_authorizer` CONNECT。不修改四个生产角色。
2. 超级用户创建 `auth` 和本文第 2 节的对象。不把它放进 `agent-python/migrations`，也不放进 Flyway。
3. 写入 `auth.schema_version`。
4. 不创建生产策略，不改 `agent` 表。

Day73 把这一阶段写成了尚未批准的草案：`database/postgres/migrations/authorization/`。这些文件不在 `agent-python/migrations`，也不在 Flyway。草案拒绝在 `enterprise`、`day71_auth_shadow` 和 `day72_auth_shadow` 上执行。`database/postgres/drafts/008_auth_context.sql` 仍然不是实施脚本。删除草案中的数据库拒绝条件，或者在生产执行，都需要单独批准。

部署顺序：数据库对象先于任何应用配置。旧 Java 和旧 Python 不连接新角色。

验收：角色属性、权限矩阵、签发、消费、回滚、跨种类拒绝、`agent_app` 不能签发。生产表的行数、策略名和 RLS 标志与迁移前一致。

监控：`auth` 各表行数、签发函数错误率、`schema_version`。

回滚条件：验收失败，且还没有应用写入需要保留的台账。

回滚：按第 12.1 节删除空 schema 和新建角色。

旧应用：完全兼容。它们不引用 `auth`。

### Phase 2：Java 授权服务接入

前置条件：Phase 1 的版本号符合 Java 期望值。授权密码只存在于部署密钥，不进入镜像和仓库。

迁移：不执行 SQL。设置四个 `ENTERPRISE_AUTH_DB_*` 变量，schema 为 `auth`。

部署顺序：先部署带 Writer 的 Java。配置缺失时进程应拒绝启动，而不是退回 `business_app`。滚动期间未配置的旧实例继续走票据和 GUC。

验收：启动身份是 `agent_authorizer` 且不是超级用户；三种签发和幂等；声明冲突；连接失败不是 `issued`；业务事务管理器仍是 `@Primary`；Python 健康检查和一条记忆读写仍走旧路径。

监控：授权池获取超时、SQLSTATE 计数、签发结果计数。告警包括出现用户名 `postgres`、`business_app`、`agent_app`，以及错误被调用方记成成功。

回滚条件：签发错误率持续升高，或业务池被授权池替换。

回滚：去掉四个环境变量并恢复上一版 Java。数据库对象保留。

旧应用：旧 Java 忽略新 schema。新 Java 在 Python 未切换时不得要求 Python 消费凭证。

### Phase 3：Memory 授权切换

前置条件：Phase 2 已稳定。Python 新版本会在事务内消费并核对上下文。所有 Memory 调用点都能拿到 `grant_id`。过期作业的行为差异已经评审。

分两步：

1. 兼容层。在一个事务里重写 GUC 策略，使它们只在没有授权上下文时生效，并增加按 2.3 限定的 permissive 上下文策略。maintainer 策略不改。没有上下文的旧 Python 仍按 GUC 访问。已经消费上下文的事务不能再靠 GUC 增加可见行。
2. 收敛。把旧 Python 缩容到零，确认连接中没有旧应用。再把 GUC 策略换成限制性上下文策略。这一步不是滚动兼容的。

验收：用户只能读写自己的个人记忆；租户管理员的读写来自票据标志；用户不能放大权限；跨租户为空；版本冲突仍由应用返回；审计不可更新和删除；存在授权上下文时伪造 GUC 不能扩大可见行；没有上下文时旧 GUC 路径保持可用；收敛后 GUC 策略被删除；回滚恢复凭证；过期作业遵守批次、内容和系统 actor。

监控：Memory 请求的 `42501` 和空结果比例、审计插入失败、过期作业更新行数超过批次的次数。

回滚条件：合法用户突然看不到自己的记忆，或审计写入失败。

回滚：恢复上一版策略脚本，保留数据。不删除记忆行。若收敛已经完成，必须先恢复 GUC 策略，再启动旧 Python。

### Phase 4：Knowledge QA 授权切换

前置条件：Memory 召回所需的读凭证已经可签发。Redis 和 fencing 测试仍通过。

第一步只增加 Run 凭证和 `attach_run`。检索、入库、向量化继续使用 `tenant_transaction` 和现有 Knowledge RLS。QA 写 checkpoint 的事务在进入 fence 更新前 attach。SSE 和历史查询使用不同动作。历史查询不领取可写能力。

第二步才评估 Knowledge RLS。调用方至少包括 `ingest.py`、`retrieval.py`、`keyword_retrieval.py`、`vectorization.py` 和 `pgvector_eval.py`。这些路径都改成上下文事务之后，才能用与 Memory 相同的“先 permissive、后限制性”方式切换 `knowledge_document` 和 `knowledge_chunk`。QA 上线不包含这一步。

验收：无 Run 上下文不能写 checkpoint；Run 不能更新记忆；跨租户和跨用户 attach 被票据核对回滚；撤销和过期返回 `28000`；同一事务重复 attach 同一 Run 成功；不同 Run 返回 `55000`；Redis 锁忙和 fence 失效仍按现有错误返回；SSE 中断后续约停止。

监控：QA 失败中授权错误、fence 错误和锁错误要分开计数。

回滚：停止新 Python 的 attach 调用并恢复旧实例。Phase 4 第一步不改 Knowledge RLS，因此不需要恢复文档策略。

### Phase 5：Checkpoint 授权切换

前置条件：Phase 4 的 checkpoint 写入已经在同一事务中 attach，并且有多进程测试。历史读取、删除和 prune 都有对应的 Run 或只读上下文。

切换对象是 `checkpoints`、`checkpoint_blobs`、`checkpoint_writes`。`thread_run` 与 fence 分配使用同一个租户上下文，可在同一窗口切换。maintainer 策略保留。

验收：旧 fence 不能写入；连接池复用不会继承上一个租户；三个表的租户段一致；多进程只有一个成功 fence；Redis 锁丢失后不再续写；历史读取不能借 Memory 凭证访问另一个 thread。

监控：checkpoint 写入行数为零的突增、`FencingViolation`、RLS 过滤导致的空历史。

回滚：恢复 `007` 的 GUC 策略。不删除 checkpoint 行。旧 saver 只在 GUC 策略恢复后启动。

## 9. 迁移顺序

```text
Phase 1 超级用户创建角色和 auth
    -> Phase 2 Java 开始签发，Python 仍用 GUC
        -> Phase 3a Memory permissive 双策略，部署新 Python
            -> Phase 3b 旧 Python 退出后，Memory 改为限制性策略
                -> Phase 4 QA Run、attach、召回凭证；Knowledge RLS 不动
                    -> Phase 5 Checkpoint 和 thread_run
                        -> 以后单独评估 Knowledge 文档 RLS
```

过期作业在 Phase 3b 之后启用。它不插到 Phase 1。

每一阶段的应用版本都读取 `auth.schema_version`。期望版本不匹配时失败关闭，而不是继续用 GUC 假装已经切换。

## 10. 部署和版本兼容策略

| 组合 | 结果 |
| --- | --- |
| 旧 Java，新 schema 已存在但未配置授权池 | 兼容。旧 Java 不连接 `auth` |
| 新 Java，schema 尚不存在 | 不兼容。配置完整时启动或首次签发失败。不得改用 `business_app` |
| 旧 Python，新 schema，生产 RLS 未改 | 兼容。旧代码不调用 `auth` |
| 旧 Python，限制性 RLS 已生效 | 不兼容。数据访问会变空或失败。限制性策略生效前必须退出 |
| 新 Python，旧 RLS，尚未消费凭证 | 不兼容。新代码应在版本不匹配时拒绝启动 |
| 多实例滚动 | 只允许发生在 permissive 双策略期间 |
| 迁移期间仍有请求 | Phase 1 和 Phase 2 可以。Phase 3b 和 Phase 5 的策略替换需要先排空旧实例 |
| 池中的旧连接 | 策略对后续语句立即生效。旧连接上的 GUC 不会变成授权上下文。排空包括等待池中事务结束 |
| 迁移完成后旧实例仍在运行 | Phase 3b 和 Phase 5 禁止。部署系统要有旧版本计数为零的检查 |

向前兼容的变更：新增角色、新增 schema、新增函数、新增 permissive 策略。

需要停机或排空窗口的变更：删除 GUC 策略、启用限制性策略、启用必须先 attach 的 checkpoint 写入。

不假设 SQL 提交后正在运行的进程会自动刷新行为。进程内的代码路径只有重新部署才会改变。

版本核对：

- Python 生产启动已经调用 `assert_schema_ready`。正式版本在此之外增加对 `auth.schema_version` 的只读检查。检查失败的文案沿用现有“数据库未完成迁移”风格，不输出连接串。
- Java 在授权池第一次取连接时读取同一版本。版本不符则拒绝签发。
- `business` 的 Flyway 版本与 `auth` 版本分开。业务迁移不携带授权对象。

## 11. 监控和告警

指标：

- 签发结果 `issued`、`reused`、`consumed`、`terminated`、`revoked` 的计数。
- `cleanup_expired_grants` 每轮删除的凭证数，以及跳过的锁定请求数。
- `22023`、`23505`、`28000`、`55000`、`42501` 的计数。
- 授权池等待时间、活跃连接、获取失败。
- `authorization_request`、三张凭证表、`run_authorization`、`transaction_context` 的行数和最老 `consumed_at`。
- Memory 合法请求的空结果比例。
- QA 的授权失败、锁失败、fence 失败。
- 过期作业实际更新行数和声明批次。
- 运行中的应用版本和 `schema_version`。

告警：

- 重试窗口内的请求在清理之后返回 `consumed`。
- 清理删除了状态仍为 `issued` 且未超过 15 分钟的凭证。
- 授权连接身份不是 `agent_authorizer`。
- 签发异常被记为成功。
- `transaction_context` 行数连续增长且清理任务未启用或失败。
- Memory 或 checkpoint 空结果比例在策略变更后突然上升。
- 过期更新试图修改 content，或审计 actor 不是系统维护者。
- 旧应用版本在限制性策略生效后仍有连接。

日志不记录凭证 id、`run_id`、票据、密码和 SQL 参数。

## 12. 回滚和灾难恢复

所有回滚先保留数据库备份。备份在 Phase 1 之前做一次，在每次策略替换前再做一次。回滚不使用 `DROP CASCADE` 作为通用手段，不截断记忆、checkpoint、knowledge 或台账。

### 12.1 只创建了授权 Schema

条件：没有生产策略引用 `auth`，应用没有依赖台账做审计。

操作：撤销 `agent_app` 和 `agent_migrator` 对 `auth` 的 USAGE，撤销 `agent_authorizer` 的函数执行权，确认外键和视图没有跨 schema 依赖，再按依赖删除新建对象和五个新角色。四个生产角色不动。

如果台账已经有需要留档的行，则停用登录而保留 schema，不删除行。

### 12.2 Java 已接入，Python 未切换

去掉授权环境变量，恢复旧 Java。schema 可以留下。Python 仍使用 GUC，不需要数据恢复。

### 12.3 Memory 已切换

兼容层阶段：旧 Python 仍可运行，因为 GUC 策略还在。

收敛之后：先恢复 `005_memory.sql` 中的 GUC 策略，再启动旧 Python。保留新增的审计行和记忆行。授权台账保留，便于解释哪些请求已经消费。

### 12.4 Knowledge QA 已切换

第一步没有改 Knowledge RLS。回滚是停止 attach 并恢复旧 QA 进程。未过期的 Run 调用 `revoke_run`。不删除 checkpoint。

如果第二步已经修改文档 RLS，先恢复 `001_knowledge.sql` 的策略，再启动旧的入库和检索进程。

### 12.5 Checkpoint 已切换

恢复 `007_checkpoint_rls.sql` 的两条策略，并恢复 `thread_run` 的 GUC 策略。确认旧 saver 会设置 `app.tenant_id` 后再放流量。不删除三张 checkpoint 表的数据，不重置 fence。

### 12.6 授权函数故障

撤销 `agent_app` 对消费函数的执行权，使新路径失败关闭。若 GUC 策略还在，恢复旧应用。若限制性策略已经生效，先恢复旧策略，再恢复旧应用。不在故障期间授予 `agent_app` 表写入权来“临时修数据”。

### 12.7 历史数据不可见

这是策略或上下文绑定错误，不是数据丢失的证据。处理顺序：

1. 停止继续替换策略。
2. 用超级用户统计真实行数，确认行还在。
3. 恢复上一版 permissive 策略。
4. 用固定测试租户验证旧 GUC 路径和新上下文路径。
5. 不执行删除、重建索引或恢复整库，除非备份比对证明行已经丢失。

Phase 3a 同时保留两套策略对象，但 GUC 策略在授权上下文存在时不再生效。收敛后删除 GUC 策略。若把未加上下文守卫的 GUC 策略和上下文策略同时留成 permissive，伪造 GUC 会重新扩大可见行。

## 13. 完整测试矩阵

实施前阻断项必须先在独立影子中通过。生产实施时再按阶段重跑对应行。

| 测试 | 阻断实施 | PostgreSQL | Java Spring | Python 多进程 |
| --- | --- | --- | --- | --- |
| 签发、相同声明重试、消费后 `consumed` | 是 | 是 | 是 | 否 |
| 并发首次签发，相同和不同声明 | 是 | 是 | 是 | 否 |
| 重复消费 | 是 | 是 | 否 | 否 |
| 跨租户、跨用户 | 是 | 是 | 否 | 是 |
| 资源版本不匹配 | 是 | 是 | 否 | 是 |
| 伪造 GUC | 是 | 是 | 否 | 是 |
| 连接池复用 | 是 | 是 | 是 | 是 |
| 事务回滚恢复凭证 | 是 | 是 | 否 | 是 |
| 客户端超时后的原请求号重试 | 是 | 可模拟断开 | 是 | 是 |
| 未消费凭证超过 3 分钟后的刷新，`grant_id` 不变且不增行 | 是 | 是 | 是 | 否 |
| 超过 15 分钟后返回 `terminated`，不能再消费 | 是 | 是 | 否 | 否 |
| 凭证行缺失但状态仍为 `issued` 时恢复原 `grant_id`，不返回 `consumed` | 是 | 是 | 否 | 否 |
| 清理不删除 15 分钟内的未消费凭证 | 是 | 是 | 否 | 否 |
| 清理已过窗口的请求后返回 `terminated`，不签发第二张凭证 | 是 | 是 | 否 | 否 |
| 清理与签发并发、清理与消费并发 | 是 | 是 | 否 | 否 |
| 消费回滚恢复 `issued`，提交后重复消费返回 `28000` | 是 | 是 | 否 | 是 |
| 未消费撤销返回 `revoked`，已消费撤销不重新打开 | 是 | 是 | 否 | 否 |
| 清理不改审计行，不删活动上下文，不破坏 Run 外键 | 是 | 是 | 否 | 否 |
| 30 天内终止台账保持 `terminated`；满 30 天删除后才可能新签发 | 是 | 是 | 否 | 否 |
| Java 对 `terminated` 和 `revoked` 失败关闭且不换请求号 | Phase 2 前 | 否 | 是 | 否 |
| Run 撤销、过期、同 Run 重复 attach、不同 Run 拒绝 | 是 | 是 | 否 | 是 |
| 过期任务越权、批次、内容、审计 actor | 是 | 是 | 是 | 否 |
| 审计不可修改 | 是 | 是 | 否 | 是 |
| 拆分属主 ACL，授权角色没有表 DML | 是 | 是 | 是 | 否 |
| Memory RLS 双策略和收敛 | Phase 3 前 | 是 | 否 | 是 |
| Checkpoint RLS、fence、历史读写和 prune | Phase 5 前 | 是 | 否 | 是 |
| Knowledge RLS 全调用方 | Knowledge 阶段前 | 是 | 否 | 是 |
| Redis 锁与 fencing 同时存在 | Phase 4 前 | 是 | 否 | 是 |
| SSE 和历史查询 | Phase 4 前 | 是 | 是 | 是 |
| 新旧 Java、新旧 Python 组合 | 每个阶段前 | 是 | 是 | 是 |
| 清理函数不删除打开事务的上下文 | 是 | 是 | 否 | 否 |

Day69 覆盖了单一属主影子的一部分。Day71 在拆分属主的影子上验证了权限边界，并发现旧清理函数会把未消费凭证变成 `consumed`。Day72 影子改为第 4.1 节的状态机后，上表里的生命周期行已经在独立 PostgreSQL 上通过。这些证据仍在影子库，不是生产对象。Java 对 `terminated` 和 `revoked` 的失败关闭还没有生产代码，不能视为已经完成。

## 14. 上线前置条件

进入实施阶段之前，全部满足：

1. 用正式角色名和正式函数契约重建一套影子，重跑第 13 节的阻断项。Day65–71 的旧影子保持不动。Day72 影子已经按第 4.1 节跑过生命周期阻断项；正式脚本必须使用这个清理范围，不能使用 Day71 里删除全部过期凭证的函数体。
2. 实施脚本与 `008` 分开。`008` 不进入 `agent-python/migrations` 或 Flyway。
3. 超级用户脚本、应用版本和策略替换分成独立变更，能单独回滚。
4. Phase 3b 和 Phase 5 有旧实例退出的操作检查。
5. 备份和恢复演练至少覆盖一次策略回滚，不覆盖一次数据卷删除。
6. 监控和告警可以区分授权、fence 和 Redis 锁。
7. 过期作业的部署单元没有 HTTP 路由。
8. 日志审查确认 `run_id`、`grant_id` 和票据不会输出。
9. Phase 2 前，Java Writer 把 `terminated` 和 `revoked` 视为失败关闭，保留原请求号，不生成替代凭证。当前生产 Writer 对这两种结果抛出 `02000`。本日没有修改它。
10. 清理任务在迁移脚本审查通过之前不挂定时执行。启用时使用第 4.1 节的批量、`SKIP LOCKED` 和删除条件。

Day72 解除的是清理与刷新互相冲突这一设计阻断。Day73 写了 `database/postgres/migrations/authorization/` 草案，并在独立影子集群上完成了语法、权限和回滚检查。备份演练、监控和旧实例退出检查仍未完成。本文仍然不是实施许可。正式 Schema 迁移和 Memory RLS 切换都还不能在生产执行。草案里的数据库名拒绝条件也不能删。
