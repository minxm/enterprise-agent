# 正式授权迁移草案

这些文件是 Day73 的正式迁移草案。它们还没有获准在生产执行。

Flyway 只读取 `backend-java/src/main/resources/db/migration`。Python 迁移器只读取 `agent-python/migrations`。本目录不在这两条自动链上。`database/postgres/drafts/008_auth_context.sql` 仍是 Day66 草稿，不能替代这里的脚本。

每个正向脚本都拒绝数据库名 `enterprise`、`day71_auth_shadow` 和 `day72_auth_shadow`，并且要求当前会话先执行：

```sql
SELECT set_config('auth.migration_confirm', 'formal-authorization-draft', false);
```

这个确认值只表示“正在检查草案”。它不是生产批准。

## 文件

| 文件 | 职责 | 事务 |
| --- | --- | --- |
| `001_create_authorization_roles.sql` | 四个 NOLOGIN 属主和 LOGIN 的 `agent_authorizer`。用 psql 变量传入口令，重复执行不改口令，除非 `rotate_authorizer_password` 为 `yes` | 不能放进事务。`CREATE ROLE` 在事务里会失败 |
| `apply_phase1.sql` | 在一个事务里执行 002 到 005 | 文件自己 `BEGIN`/`COMMIT` |
| `002_create_auth_schema.sql` | `auth` schema，以及表约束需要的 `maintenance_actor()` | 必须和 003–005 同一事务 |
| `003_create_authorization_tables.sql` | 版本、台账、三种凭证、Run 和事务上下文。Run 对象在这里创建，不在 008 再做一套 | 同上 |
| `004_create_authorization_functions.sql` | Day72 生命周期函数，不采用 Day71 的清理实现 | 同上 |
| `005_grant_authorization_privileges.sql` | Day72 权限矩阵，并在同一事务里检查 PUBLIC、登录角色和 `business_app` | 同上 |
| `apply_memory_phase_a.sql` | 在一个事务里执行 006 | 文件自己 `BEGIN`/`COMMIT` |
| `006_add_memory_context_policies.sql` | Memory 兼容阶段。重写五条 GUC 策略，使它们只在没有 `auth.current_context()` 时生效，并增加 2.3 上下文策略。update、archive、delete、expire 各有一张 SELECT 策略，分别接受该动作的旧行和新行。过期批次由写保护触发器逐行调用 `claim_expire_slot()`。maintainer 策略和审计触发器不改。确认值 `auth.memory_policy_basis` 为 `plan-2.3-dispatch` | 必须用上一行的包装，避免自动提交留下一半策略 |
| `007_replace_memory_guc_policies.sql` | Memory 收敛阶段。删除指定的 GUC 策略，增加限制性策略 | 单个 `DO` 块，本身是一个事务。执行前必须先排空旧连接 |
| `008_run_authorization_boundary.sql` | 只检查 Run 函数仍在，且 Knowledge 策略没有引用 `auth` | 只读检查，不授权 |
| `009_add_checkpoint_context_policies.sql` | Checkpoint 和 `thread_run` 的 permissive 或 restrictive 草案 | 单个 `DO` 块 |
| `rollback_memory_policies.sql` | 恢复 005 的 Memory GUC 策略，删除上下文策略。不删记忆行 | psql，确认值是 `restore-guc` |
| `rollback_checkpoint_policies.sql` | 恢复 Checkpoint 和 `thread_run` 的 GUC 策略。不删 checkpoint 行 | psql，确认值是 `restore-guc` |
| `rollback_phase1.sql` | 仅当 `auth` 没有业务行、且没有策略引用它时，删除 schema 和五个正式角色 | psql，确认值是 `formal-authorization-rollback` |

`008` 没有做成第二套 Run 表。Day72 和 Phase 1 使用同一本台账，Run 表已经在 `003` 里。

`maintenance_actor()` 放在 `002`，因为 `expire_grant` 的 CHECK 在建表时就要调用它。

## 角色

四个属主都是 `NOLOGIN NOINHERIT`，不是超级用户，没有 `BYPASSRLS`，没有 `CREATEROLE`。`agent_authorizer` 可以登录，属性同样没有这些特权。

`001` 不修改 `agent_app`、`agent_migrator`、`business_app`、`business_migrator`，也不删除 `agent_auth_proto_*` 或 `agent_auth_shadow_*`。

`agent_authorizer` 只有 `issue_memory_grant`、`issue_run_grant`、`issue_expire_grant`、`revoke_run`、`revoke_unconsumed_grant`，外加矩阵里的 `maintenance_actor()`。它没有授权表 DML。

`agent_app` 只有带调用证明的 `consume_grant`、`consume_run_grant`、`consume_expire_grant`，以及 `attach_run`、`current_context`、`claim_expire_slot` 和 `maintenance_actor()`。证明由签发方生成，数据库只保存 SHA-256。`grant_id` 单独不能消费。

`agent_migrator` 只有 `current_context()` 和 `maintenance_actor()`。

`business_app` 没有 `auth` 的 USAGE。PUBLIC 没有这些函数的 EXECUTE。

## 生命周期

`004` 保留 Day72 的 issued、consumed、revoked、terminated。签发和消费额外要求调用证明；证明不匹配不改变状态。该证明是持有者凭证。Day81 的影子攻击确认：另一条连接只要同时持有 `grant_id` 和证明，就可以消费一次。数据库没有把凭证绑定到 HTTP 请求或业务调用者。

- 消费事实是 `authorization_request.status`。
- 重试窗口从 `created_at` 起 15 分钟，由 `auth.retry_window()` 固定。
- 消费期限仍是 3 分钟。刷新只改 `expires_at`。
- `cleanup_expired_grants` 每次最多 500 行，`FOR UPDATE SKIP LOCKED`，先锁台账再删凭证。
- `cleanup_retired_requests` 只删除超过 30 天且没有引用的 `consumed`、`revoked`、`terminated`。不删除 `issued`，不删除审计行。
- 已消费请求不会被清理改回可消费。

## Memory 切换

阶段 A 是兼容阶段，对应 `006`。它只增加策略。旧 Python 继续靠 GUC 策略访问；新路径靠上下文策略访问。新策略安装成功，不等于旧 GUC 路径已经失效。

这一步是一个事务，不需要停机。正在运行的语句仍使用它开始时能看到的策略；提交后的下一条语句立刻看到新策略。旧连接不用排空。

阶段 B 是收敛阶段，对应 `007`。它不是滚动兼容的。顺序必须是：

1. 停止旧 Python 进程。
2. 等旧连接池里的事务结束。这是操作步骤，不是这条 SQL 能完成的。
3. 在会话里设置 `auth.confirm_old_python_drained = yes`。
4. 执行 `007`。策略替换本身是一个事务：删除 `memory_item_user`、`memory_item_tenant_read`、`memory_item_tenant_insert`、`memory_item_tenant_update`、`memory_audit_tenant`，保留 maintainer 策略和阶段 A 的上下文策略，再增加限制性策略。
5. 限制性策略允许 `agent_migrator`。否则 `FORCE RLS` 会挡住维护角色。

阶段 B 之后，只设置 GUC、没有授权上下文的事务不再匹配 permissive 策略。合法上下文仍要同时通过阶段 A 的动作条件和限制性策略。

`006` 按迁移方案 2.3 节限制行：`memory_get`、更新、归档和删除都要匹配 memory id，更新还要匹配期望版本。Day72 影子的 SELECT 策略没有按 memory id 过滤这些动作。正式草案没有抄那条更宽的影子策略。这条生产策略文本还没有作为 Day72 的测试对象跑过。

`006` 和 `007` 都不替换 `agent.memory_audit_immutable`。生产触发器允许 `agent_migrator` 修改审计，Day72 影子触发器拒绝所有更新。正式草案保持生产触发器不动。

过期动作的内容冻结触发器还没有写入这些文件。策略只能限制可见行和更新后的状态，不能代替那个触发器。

## Knowledge QA、Run 和 Checkpoint

这三件事不是同一次授权。

| 事务 | 现有代码 | 需要的授权 | 本草案 |
| --- | --- | --- | --- |
| Memory 召回 | `memory_transaction`，只写 GUC | 单独的 memory grant，在该事务里 `consume_grant` | 阶段 A/B 只准备策略。Python 还没调用消费 |
| Knowledge 检索 | `tenant_transaction` | 继续使用现有 Knowledge RLS | `008` 确认策略没有引用 `auth` |
| fence 分配 | `tenant_transaction` | 这个事务自己的 `attach_run` | 现有代码没有 attach |
| Checkpoint 写入 | `_fenced_transaction`，同一事务里更新 fence 再写 checkpoint | 同一个事务里的 `attach_run`，不能用 Memory 凭证代替 | `009` 的策略要求 knowledge Run 上下文 |
| 历史读取、删除、prune | `_cursor`，只设置租户 GUC | 还没有对应的只读 Run 设计 | 未设计。不能靠扩大表权限解决 |

Redis 锁继续只负责同一个 tenant+thread 的互斥。PostgreSQL fencing 继续只负责 `agent.thread_run.fence`。两者都不证明 Java 已经签发了 Run。

每个需要 Run 的数据库事务都要单独 `attach_run`。上一个事务提交后，上下文不会进入下一个事务。

`009` 的 permissive 模式保留 GUC 策略。restrictive 模式才删除 `checkpoint_tenant` 和 `thread_run` 的 `tenant_isolation`，并且同样要求旧进程已经排空。在历史读取和 prune 有明确授权设计之前，不要对生产执行 `009`。

调用链里仍会挡住以后的 Knowledge RLS 切换，但本草案不改它们：`ingest.py`、`retrieval.py`、`keyword_retrieval.py`、`vectorization.py`、`pgvector_eval.py`。

## Java Writer

生产 `AuthorizationGrantWriter` 这次没有修改。它目前只接受 `issued`、`reused`、`consumed`。`revoked` 和 `terminated` 会被写成 SQLSTATE `02000`，再包成 `AuthorizationGrantException`。没有任何生产调用方调用这个 Writer。

后续单独确认前，建议的结果类型是：

| 结果 | 调用方 |
| --- | --- |
| `issued`、`reused` | 使用数据库返回的 `grant_id`，不用调用前临时生成的 UUID |
| `consumed` | 失败关闭。不写业务数据，不更换 `request_id` |
| `revoked`、`terminated` | 失败关闭。保留原 `request_id`。不得为了得到 `issued` 而自动换一个新的 `request_id` |
| `23505` | 声明冲突。不要用不同声明重发同一个 `request_id` |
| `22023` | 声明不合法。函数没有留下台账行。修正声明后仍用原 `request_id`；不要把无效声明自动重试到成功 |
| 连接失败、超时、其他 SQLSTATE | 结果未知。用原 `request_id` 和原声明再查一次。不能把未知报成 `issued` |

业务侧要在调用前保存 `request_id`。超过 30 天后，清理可能已经删除终态台账，同一个号码会变成一次新的签发。客户端不得自动重放创建时间已经超过 30 天的请求。数据库提交后客户端超时，也用原来的 `request_id` 重试，由返回的状态确认结果。

当前异常文案把 `02000` 说成“用同一个 request id 重试”。在正式接入时，这不能被理解成“重试到出现 issued 为止”，也不能理解成“换一个 request id”。

## 旧版本和回滚

Phase 1 和 Phase 2 期间，旧 Java 与旧 Python 可以继续运行。它们不引用 `auth`。

Phase 3a 期间可以滚动：旧进程走 GUC，新进程走上下文。

Phase 3b 和 Checkpoint 的 restrictive 阶段不能滚动。旧进程必须先退出，连接池里的旧事务必须先结束。

回滚时先恢复策略，再启动旧 Python。不要用 `DROP SCHEMA auth CASCADE`。`rollback_phase1.sql` 在还有策略引用 `auth`，或者台账、凭证、Run、上下文还有行时会拒绝。它不删除原型 schema、原型角色、记忆行或 Docker 卷。

`010_freeze_issued_grant_scope.sql` 在 Phase 1 之后冻结已签发凭证的范围列。`expires_at`、状态、撤销时间和 `run_id` 仍可按生命周期函数更新。它不替换 `agent.memory_audit_immutable`，也不冻结记忆正文。

## 影子演练

`review_shadow.py` 只连接独立集群。目标是容器 `enterprise-agent-day73-auth-migration`、数据卷 `day73_auth_migration_data`、主机端口 `127.0.0.1:55489`、数据库 `day73_auth_migration`。

2026-11-27 的一次演练记录在 `review_results.json`。当时的 `system_identifier` 是 `7712685834394865702`。生产库的 `system_identifier` 是 `7706444388902686758`，端口是 `5432`。演练结束时，影子里的 `auth` 和五个正式角色已被回滚脚本删除；容器和数据卷还在。不要把草案指到 `enterprise-agent-postgres-1` 或端口 `5432`。
