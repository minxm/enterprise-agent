# Day82：三层授权架构

状态：设计决策和影子验证。没有批准生产迁移，没有批准 Phase B，没有批准 Checkpoint 009。

本文依据 Day80、Day81 的影子结果和当前代码。Day80 证明调用证明能挡住只有 `grant_id` 的消费，错误证明不销毁凭证。Day81 证明另一条 `agent_app` 连接只要同时持有 `grant_id` 和证明就能消费一次。数据库不把这张凭证绑定到 HTTP 请求或 `session_user`。

## 1. 威胁模型

信任根是 Java 对 JWT 的验证，以及随后从 `AuthenticatedUser` 和 `TenantContext` 作出的授权决定。PostgreSQL 信任 `agent_authorizer` 交给 `issue_*` 的声明。Python 和浏览器都不是声明的来源。

### A. 未认证外部用户

能够做的事：访问公开 HTTP 接口，修改请求体、Header、`tenant_id`、`actor_id`、`request_id`。

不能做的事：读取 Java 进程内存、Redis 和 PostgreSQL。不能通过未验证的 JWT。`BearerTokenFilter` 不会写入 `AuthenticatedUser`。`MemoryController` 在没有 `AuthenticatedUser` 时拒绝请求。因此不会签发 Memory Ticket，也不会调用 `issue_memory_grant`。

挡住这一层的是 Java 身份认证。数据库和 Redis 不参与这个判断。

### B. 已认证普通用户

能够做的事：调用自己有权限的业务接口。可以在请求里填写别人的租户、用户、记忆 id 或 `request_id`。

不能做的事：直接连接 PostgreSQL，不能读取 Redis，不能调用 `/internal/v1/memory/tickets/redeem`（该接口只接受服务间的 `X-Agent-Token`）。请求体里的身份不会进入票据。`MemoryController` 使用 `user.userId()` 和 `TenantContext.require()`，再按权限决定租户读写标志。

同一 `request_id` 配上另一套声明时，`issue_memory_grant` 返回 `23505`，原台账保持不变。消费之后，`auth.current_context()` 使用的是签发声明。伪造的 `app.tenant_id`、`app.actor_id` 不扩大可见行。阶段 A 的策略在上下文存在时不再走 GUC 策略。

挡住越权读取的是两层：Java 在签发前做权限和资源归属检查；PostgreSQL 在消费后按冻结的声明做行过滤。用户碰不到 `agent_authorizer`。

### C. 恶意或被攻破的 Python 业务代码

能够做的事：使用进程里的 `agent_app` 连接和 `X-Agent-Token`。可以读取已经交到进程里的票据、`grant_id` 和 `caller_proof`。可以在任意一条 `agent_app` 连接上消费自己持有的凭证。在 Phase B 执行之前，也可以不消费凭证，只设置 GUC，继续走旧的记忆策略。

不能做的事：使用 `agent_authorizer` 连接。不能 `EXECUTE` `issue_memory_grant`、`issue_run_grant`、`issue_expire_grant`、`revoke_unconsumed_grant` 或 `revoke_run`。不能直接 `INSERT`、`UPDATE` 或 `DELETE` 授权台账、凭证表和审计表。不能把签发声明改成另一个租户或另一个动作。错误证明不会把 `issued` 改成 `consumed`。

这一层要分开看：

- 数据库授权限制的是“这张已经签发的凭证允许哪一种操作”。攻破的 Python 用掉这张凭证时，仍然只能做声明里的那件事。
- 它限制不了“Python 自己再向 Java 正常用户流程之外签发新凭证”。新凭证只有 `agent_authorizer` 能签发。
- 它也限制不了 Phase B 之前的 GUC 路径。Day82 不把“Python 被攻破后所有越权都被挡住”写成事实。旧路径要等旧进程排空之后才能关闭，而那一步就是尚未批准的 Phase B。

### D. 被攻破的 Java 授权服务

能够做的事：用 `agent_authorizer` 对函数接受的任意合法声明调用 `issue_*`，并撤销尚未消费的凭证或 Run。谁以后拿到对应的 `grant_id` 和证明，谁就能消费一次。

不能做的事：读取 `agent` 记忆或 `business` 合同。`agent_authorizer` 没有这两个 schema 的 `USAGE`。不能绕过函数直接改台账。不能把一行改成 `consumed`；`consumed` 只出现在 `agent_app` 消费事务提交之后。不能修改 `memory_audit`。

影响：签发边界本身失守。调用证明、一次性票据和 `request_id` 都挡不住一个已经掌握签发函数的授权服务。缩小影响的办法是单独保存 `agent_authorizer` 口令、短消费期限、签发审计，以及不把这组口令放进 Python。这不是数据库调用者绑定。

## 2. 正式方案

选择方案 B：Java 签发 Memory Ticket，同时用 `agent_authorizer` 签发 PostgreSQL Grant。Python 只兑换票据，并在同一条 `agent_app` 事务里消费 Grant、读写业务数据。

方案比较见第 5 节。当前代码还没有接上这条链。`AuthorizationGrantWriter.issueMemory` 仍调用 14 个参数，没有 `caller_proof`，也没有被 `MemoryAgentClient` 调用。`MemoryTicketStore` 的值只有身份声明。Python 兑换后把声明写进 GUC。下面是要接线的目标流程，不是已经上线的行为。

```mermaid
sequenceDiagram
    participant Browser
    participant Java
    participant Redis
    participant Authorizer as agent_authorizer
    participant Python
    participant App as agent_app
    Browser->>Java: JWT 与业务请求
    Java->>Java: 验证 JWT、权限、资源归属
    Java->>Authorizer: issue_memory_grant(声明, request_id, proof)
    Authorizer-->>Java: issued 或 reused，以及 grant_id
    Java->>Redis: 先写签发记录，再写一次性票据
    Java->>Python: X-Agent-Token 与票据标识
    Python->>Java: 兑换票据
    Java->>Redis: GETDEL 票据，读取签发记录
    Java-->>Python: 声明、grant_id、proof
    Python->>App: BEGIN
    Python->>App: consume_grant
    Python->>App: current_context 必须等于声明
    Python->>App: 同一事务读写记忆
    App-->>Python: COMMIT 或整体 ROLLBACK
```

### 2.1 步骤、身份来源、持有者和失败

| 步骤 | 身份或声明从哪里来 | 谁持有凭证 | 失败时 |
| --- | --- | --- | --- |
| 浏览器请求 Java | JWT。请求体里的租户和用户不是身份 | 浏览器只持有自己的 JWT | 未认证，不签发 |
| Java 验证用户、租户、权限、资源归属 | `AuthenticatedUser`、`TenantContext`、权限服务 | 无数据库凭证 | 拒绝，不写 Redis，不写 Grant |
| 构造授权声明 | 上一步的结果。动作、scope、读写标志、记忆 id、版本由 Java 决定 | Java 进程 | 声明不完整则不签发 |
| 生成 `request_id` 和 `caller_proof` | Java 生成。客户端幂等键只作为去重提示，并且必须绑在已认证用户上 | 证明此时只在 Java 内存 | 无 |
| `issue_memory_grant` | 声明来自 Java。数据库只保存证明的 SHA-256 | `agent_authorizer` 连接，自动提交，不加入业务事务 | `22023` 不留台账。`23505` 不改原声明。连接失败是未知结果，用同一 `request_id` 和同一证明再查。超时不得当成 `issued` |
| 写 Redis 签发记录 | `request_id` → `grant_id`、证明、声明摘要。TTL 15 分钟。兑换不删除 | 只有 Java 的 Redis 身份能读写 `memory-grant-secret:v1:` | 若本次结果是新的 `issued` 且记录没写上，调用 `revoke_unconsumed_grant`。撤销也失败则向调用方返回未知，台账保持 `issued`。`reused` 失败不撤销 |
| 写一次性票据 | 随机票据。键是 `memory-ticket:v2:` 加票据的 SHA-256。值含声明、`request_id`、`grant_id`，不含证明。TTL 180 秒 | 票据标识交给 Python。证明仍在签发记录里 | 票据没写上时按上一行处理。不调用 Python |
| Python 携带 `X-Agent-Token` | 服务间令牌。它不表示用户 | Python 配置 | 令牌不匹配则 401，不 GETDEL |
| 兑换 | Java GETDEL 票据。只有票据声明和签发记录一致时，才把证明返回给这次兑换 | 成功的那一次 Python 调用拿到证明 | 第二次 GETDEL 得到空值，返回 401。Grant 状态不变 |
| 同一事务消费 | `consume_grant(grant_id, proof)`。上下文来自台账，不来自 GUC | `agent_app` | 证明错误返回 `28000`，状态保持 `issued`。随后这条连接按 Day79 失败关闭，不能继续执行业务语句 |
| 核对上下文并读写 | `current_context()` 与兑换声明比较 | 同一条连接、同一个事务 | 不一致则抛出错误，整个事务回滚。回滚后状态回到 `issued`，凭证行恢复 |
| 提交或回滚 | 消费和业务写入同一个事务 | 无 | 提交后才是 `consumed`。回滚后可以凭签发记录重试 |

Python 不连接 Redis。签发记录如果和票据放在同一个 Redis 用户下，能读 Redis 的进程就能拿走证明。生产接线时，Python 的配置里不放 Redis 口令；兑换接口是它拿到证明的唯一路径。

`caller_proof` 保留。它的作用是：只有 `grant_id` 不能消费；错误证明不销毁合法凭证；日志和台账不保存原文。它是持有者凭证。Day81 的结论继续有效，另一条 `agent_app` 连接持有这两样材料就可以消费一次。签名、nonce、`request_id` 和证明都不单独构成不可转交的调用者身份。

### 2.2 角色隔离

`agent_authorizer` 只执行三个 `issue_*`、`revoke_unconsumed_grant`、`revoke_run` 和矩阵里的 `maintenance_actor()`。它不读记忆，不读合同，不消费凭证。

`agent_app` 只执行 `consume_grant`、`consume_run_grant`、`consume_expire_grant`、`attach_run`、`current_context`、`claim_expire_slot` 和 `maintenance_actor()`。它不签发，不读证明摘要，不改台账。

两个登录角色都不是超级用户，没有 `BYPASSRLS`，没有 `CREATEROLE`，不能 `SET ROLE` 到属主。属主保持 `NOLOGIN NOINHERIT`。

Java 是否直接签发 Grant：是。签发发生在 Java 已经验证用户之后，使用独立的授权连接。

Python 是否代替 Java 签发：否。Python 被攻破时如果还能签发，就可以给任意租户制造声明。消费留在 Python，是因为业务读写必须和消费处在同一个 `agent_app` 事务里。签发连接不能拿来读写记忆。

票据和 Grant 的绑定：两者都由 Java 从同一份声明写入。票据带 `request_id` 和 `grant_id`。签发记录带证明和声明摘要。兑换时两边不一致就不返回证明，也不修改 Grant。消费后 Python 再比较 `current_context()`。比较失败只回滚，不把状态写成 `consumed`。

### 2.3 日志、重复请求和未知提交

应用日志不记录票据、证明、`grant_id` 和签发记录。兑换失败只返回“未认证”。数据库保持 `log_statement = none`。错误语句如果会带上参数，授权库还要把 `log_parameter_max_length` 设为 0。影子演练会检查失败消费的原文有没有出现在容器日志里。

`request_id` 由 Java 保存，并和已认证用户、声明、证明一起重复使用：

| 再次签发的结果 | 调用方 |
| --- | --- |
| `issued` | 只在没有旧台账时出现。使用数据库返回的 `grant_id` |
| `reused` | 窗口内同一声明、同一证明。沿用原来的 `grant_id`，可以发一张新票据 |
| `consumed` | 业务事务已经提交。不再写业务数据，不换 `request_id` |
| `revoked`、`terminated` | 失败关闭。保留原 `request_id`，不为了得到 `issued` 而换号 |
| `23505` | 声明或证明不一致。不覆盖原授权 |
| `22023` | 声明不合法。没有留下台账。修正后仍可用原号 |
| 连接失败、超时 | 未知。用原号和原证明再查。不根据 Redis 推断 |

客户端不自动重放创建时间已经超过 30 天的请求号。30 天之后清理可以删除终态台账，同一个号码会变成新的签发。

未知提交只存在于“请求已经发出，而 PostgreSQL 的提交结果还没有被读到”的窗口。读到台账之后，`issued` 和 `consumed` 是已知的。Redis 已经 GETDEL 不能用来填写这个未知。

## 3. Redis 与 PostgreSQL

Redis 和 PostgreSQL 不参加同一个原子事务。GETDEL 成功只表示票据被取走，不表示 Grant 被消费，也不表示业务已经提交。

正式顺序是先提交 Grant，再写签发记录，再写票据，然后才把票据标识交给 Python。兑换删除的是票据，不是签发记录，也不是凭证行。

Day72 的状态仍是 `issued`、`consumed`、`revoked`、`terminated`。没有 `expired` 状态。凭证超过 3 分钟只表示当前不能消费；15 分钟重试窗口内可以刷新。`consumed` 只由消费事务提交产生。

| 时序 | 可恢复的状态 | 需要重新授权 | 未知提交 |
| --- | --- | --- | --- |
| GETDEL 成功，Python 尚未连接数据库时进程退出 | 台账仍是 `issued`。签发记录还在。用同一 `request_id` 发新票据，结果为 `reused`，再消费 | 签发记录和 Java 内存里的证明都丢了，又不知道 `grant_id` 时，等 15 分钟终止或在仍知道 `grant_id` 时撤销。然后使用新的 `request_id`。这不是把旧授权标记为已消费 | 否。业务事务没有开始 |
| GETDEL 成功，随后 Grant 签发失败 | 正式顺序不会先兑换再签发。签发函数返回 `22023` 时没有台账 | 是。修正声明后重新签发。不得插入 `consumed` | 否 |
| 若实现把顺序做反了：票据已删除，签发失败 | 没有业务影响 | 是。重新走完整签发 | 否。不能把缺失的 Grant 记成 `consumed` |
| 消费和业务在同一事务里失败并回滚 | 状态回到 `issued`，凭证行恢复。签发记录还在，可以发新票据 | 否 | 否 |
| 消费和业务已经提交，HTTP 响应丢失 | 服务端已知是 `consumed`。同一 `request_id` 再次签发得到 `consumed`，停止写入。调用方要读结果时另发一次读授权 | 否 | 对客户端来说，在它用原 `request_id` 问到台账之前是未知的。服务端以台账为准 |
| Java 已把票据交给 Python，Python 超时 | 先用原 `request_id` 再调用签发函数 | 只有结果是 `revoked` 或 `terminated` 时才换新的授权 | 在问到台账之前是未知的。票据还在、票据已删、Redis 报错，都不能代替这次查询 |
| 相同 `request_id` 重试 | `reused` 继续消费。`consumed` 停止写入。`23505` 保留原声明 | `revoked` 和 `terminated` 不自动换号重试到成功 | 连接失败仍是未知 |
| 两个请求同时兑换同一张票据 | 一次 GETDEL 只有一个调用得到值。另一个得到空值并认证失败。失败方拿不到证明。Grant 仍是 `issued`，直到胜出的事务提交 | 否 | 否 |
| Redis 故障，PostgreSQL 正常 | 已经拿到证明、正在消费的事务可以提交。签发函数本身不依赖 Redis | 新的票据写不进去时，新操作失败关闭，不降级成只设置 GUC | 否 |
| PostgreSQL 故障，Redis 正常 | Redis 里的票据和签发记录可以留着，但不能当成业务成功 | 在签发结果已知之前不发新票据 | 是，只要提交响应没有从数据库返回。恢复后用原 `request_id` 和原证明查询 |

回滚一个消费事务会恢复凭证。保存点回滚不会让 Java 或 Python 记住“这张凭证还没消费”以外的东西；Day79 的失败关闭标记在连接对象上，保存点撤销清不掉它。这条连接不能继续做业务语句。连接归还连接池时清除标记和事务级 GUC。`current_context()` 只看见当前事务号，下一次借出看不到上一次的上下文。

## 4. 方案比较

| 维度 | A. Java 只签发票据，Python 消费 Grant | B. Java 同时签发票据和 Grant | C. Python 拿票据后向独立授权服务要 Grant |
| --- | --- | --- | --- |
| 用户身份真实性 | 票据里的身份来自 Java。Grant 的声明如果由 Python 提交，数据库看到的是 Python 的话 | 两份材料都由已验证的 `AuthenticatedUser` 写入 | 独立服务只有自己验证 JWT，或自己兑换票据，身份才真实。转述的声明不可信 |
| 权限边界 | 消费边界在数据库。签发边界落到持有签发能力的那一方 | Java 做用户授权，数据库做操作边界 | 多一个必须正确实现同一套规则的服务 |
| `agent_authorizer` 隔离 | Python 要签发就必须持有这个角色，隔离被打破。Python 不签发则方案 A 没有 Grant 的签发者 | 口令只在 Java 授权池。Python 只有 `agent_app` | 口令可以放到第三个进程。业务 Java 如果仍能命令它签发任意声明，攻破业务 Java 的影响与 B 相同 |
| Python 被攻破 | 若 Python 能签发，可以给任意用户发 Grant。若不能签发，则和 B 的残余风险相同，但 A 没有定义签发者 | 能消费已经拿到的凭证，能在 Phase B 前使用 GUC。不能签发新声明 | 若服务信任 Python 转述的声明，攻破 Python 就能签发。若服务不信任，C 就退化成 B 或另一个 JWT 验证点 |
| Redis 故障 | 票据发不出去 | 同样发不出票据。已签发的 Grant 保持 `issued`，不标成 `consumed` | 还多一次服务间调用，故障面更大 |
| PostgreSQL 故障 | 消费无法提交 | 签发超时是未知，不写票据 | 签发和消费分成两次数据库交互，未知窗口更长 |
| 未知提交 | 消费事务本身仍是一个数据库事务 | 同左。Redis 不参与这个判断 | 票据兑换、远程签发、消费是三段结果，有更多“前一段成功、后一段未知” |
| 并发和重放 | 票据 GETDEL 一次。Grant 消费一次 | 同左，而且 `request_id` 把两段幂等接在同一份声明上 | 远程签发也要自己的幂等键，容易和票据各算各的 |
| 连接池 | 业务池仍是 `agent_app`。失败关闭规则不变 | 授权池小、自动提交、不作为 `@Primary`。业务池才消费 | 第三个池或第三套进程 |
| 审计 | 台账只在签发函数被调用时出现 | 签发者固定是 Java 授权角色，台账和业务事务可以对照 `request_id` | 要同时审计 Java、授权服务和 Python |
| 密钥轮换 | 服务间令牌、Redis 口令；若 Python 持有授权口令，还要轮换它 | 授权口令只轮换 Java 授权池。证明每次签发单独生成，数据库只存摘要 | 多一套服务身份 |
| 部署复杂度 | 看起来少一次签发，实际上缺少能保住角色隔离的签发点 | 接线点是现有的 `AuthorizationGrantWriter` 和 `MemoryTicketStore` | 新服务、新部署、新的网络故障 |

不选 A。消费必须留在 Python 的业务事务里，签发不能跟着过去。没有 `agent_authorizer` 的 A 签不出 Grant；有 `agent_authorizer` 的 A 让被攻破的 Python 成为授权源。

不选 C。独立服务若相信 Python 送来的租户和用户，攻破 Python 就能签发。独立服务若自己验证 JWT，它就是第二个 Java，Redis 与数据库的裂缝还在，持有者证明也还在。现有授权池已经和业务数据源分开，不必再拆一个会重新引入信任转述的进程。

选择 B。用户身份停在 Java。服务间传递用一次性票据。数据库授权用 Grant 的声明和持有者证明。Python 被攻破之后的残余风险明确留下：它能使用自己拿到的凭证，并且在 Phase B 之前仍能走 GUC。Day82 不消除这个残余风险，也不批准用 Phase B 去消除它。

## 5. 生产接线计划

Day82 完成不等于任何阶段可以在生产执行。下面每一阶段的“允许进入下一步”都是将来单独批准时要看的门，不是这次的批准。

Checkpoint 的历史读取、删除和 prune 还没有授权设计。任何阶段都不执行 `009_add_checkpoint_context_policies.sql`。

### Phase 1：schema 和角色

- 修改文件：不改应用代码。使用 `database/postgres/migrations/authorization/` 的 `001` 到 `005`，由 `apply_phase1.sql` 包住 `002` 到 `005`。不使用 `drafts/008_auth_context.sql`。
- 数据库对象：`auth` schema，五个正式角色，台账、三类凭证、Run、事务上下文和 Day72 函数。
- 兼容：旧 Java 和旧 Python 不引用 `auth`。`agent_app` 增加的是函数执行权，不收回现有表权限。
- 回归：影子里的签发、复用、`23505`、消费、回滚、撤销、终止。生产上只做只读核对：角色属性、没有表 DML、`business_app` 没有 `USAGE`。
- 回滚：`rollback_phase1.sql`。有策略引用或台账有行时拒绝。不用 `DROP SCHEMA CASCADE`。
- 停机：不需要。
- 进入下一步：本次不允许。将来要先有单独的生产批准，并且生产快照里的 `auth` 仍为空、正式角色仍不存在。

### Phase 2：Java 签发

- 修改文件：`AuthorizationGrantWriter.java`、`MemoryGrant.java` 及相关调用、`MemoryController.java`、`MemoryAgentClient.java`、`MemoryTicketStore.java`、`InternalMemoryTicketController.java`。授权池配置继续由 `AuthorizationDataSourceConfig` 条件装配。
- 数据库对象：不新增。调用已经存在的 `issue_memory_grant` 15 个参数和 `revoke_unconsumed_grant`。
- 兼容：Writer 仍不是业务组件扫描进来的普通 `@Component`。业务事务管理器保持 `@Primary`。票据在 Grant 结果是 `issued` 或 `reused` 之前不写入。旧 Python 忽略自己还不认识的字段时，仍可只读现有票据字段；因此这个阶段先双写“身份声明”和“Grant 绑定”，Python 未升级前不依赖证明字段。
- 回归：Writer 单测覆盖五种结果、`22023`、`23505` 和连接失败。确认日志里没有证明。
- 回滚：停止新的签发调用，撤销还是 `issued` 的 Grant，保留台账。不删 schema。
- 停机：不需要。
- 进入下一步：本次不允许。将来要求授权池身份确是 `agent_authorizer`，并且有一次影子把票据摘要和 `current_context()` 对上。

### Phase 3：Python 在业务事务里消费

- 修改文件：`agent-python/app/clients/java_backend/client.py`、`agent-python/app/api/routes/internal_memory.py`、`agent-python/app/persistence/postgres.py`，以及记忆服务里打开 `memory_transaction` 的路径。
- 数据库对象：不新增。使用 `consume_grant` 和 `current_context()`。
- 兼容：同一事务内先消费再读写。上下文和票据不一致就回滚。失败消费继续走 Day79 的连接失败关闭。旧进程仍可只设 GUC，因为 Phase B 还没执行。
- 回归：消费后提交、消费后回滚、错误证明、保存点、连接池下一次借出、相同 `request_id`。
- 回滚：Python 退回“只兑换票据、只写 GUC”。已签发未消费的 Grant 可撤销。已 `consumed` 的请求保持 `consumed`。
- 停机：不需要。新旧进程可以并存。
- 进入下一步：本次不允许。

### Phase 4：Memory RLS 切到授权上下文

- 修改文件：不改应用代码即可使用现成的 `006` 和 `007`。`006` 由 `apply_memory_phase_a.sql` 执行。`007` 是 Phase B。
- 数据库对象：记忆策略。`006` 保留 GUC 策略，并要求它们在 `current_context()` 有行时不再生效，同时增加上下文策略。`007` 删除指定的 GUC 策略并增加限制性策略。
- 兼容：`006` 一个事务，不需要停机，也不需要排空连接。`007` 不能滚动。必须先停止旧 Python，等旧事务结束，再设置 `auth.confirm_old_python_drained = yes`。
- 回归：有上下文时伪造 GUC 看不见别的租户；没有上下文时旧路径仍与生产表达式一致。`007` 之后，只有 GUC、没有上下文的事务不再匹配 permissive 策略。
- 回滚：`rollback_memory_policies.sql`，确认值 `restore-guc`。不删记忆行。
- 停机：`006` 不需要。`007` 需要停掉旧 Python 并排空连接，应用本身可以在维护窗口外的新进程上运行，但策略切换不是在线兼容的。
- 进入下一步：本次不允许。Day82 尤其不批准 `007`。

### Phase 5：Knowledge QA Run 和 Checkpoint

- 修改文件：QA 路径上的 `tenant_transaction`、`attach_run` 调用点。`008_run_authorization_boundary.sql` 只做只读检查。不修改 `ingest.py`、`retrieval.py`、`keyword_retrieval.py`、`vectorization.py`、`pgvector_eval.py` 的 RLS 来源，除非将来的 Run 设计明确包含它们。
- 数据库对象：现有 `issue_run_grant`、`consume_run_grant`、`attach_run`。每个数据库事务单独 `attach_run`。不执行 `009`。
- 兼容：Knowledge 检索继续用现有 Knowledge RLS。Redis 锁和 `thread_run.fence` 保持原职责，不代替 Run 授权。
- 回归：Run 领取、撤销、过期、`attach_run` 跨事务，以及记忆 Grant 不能读写 checkpoint。
- 回滚：停止领取 Run，撤销未过期的 Run。不删除 checkpoint 行。
- 停机：不因为本阶段去切换 Checkpoint RLS。
- 进入下一步：本次不允许。历史读取、删除和 prune 没有设计之前，永久不允许执行 `009`。

### Phase 6：生产部署、排空、回滚和监控

- 修改文件：部署配置里的授权池、Redis ACL、日志参数。不在本文件里写出口令。
- 数据库对象：无新的迁移。监控读取台账状态计数和函数错误码。
- 兼容：先排空旧 Python，再允许任何人讨论 Phase B。回滚时先恢复策略，再启动旧进程。
- 回归：生产只读快照与切换前比较，记忆行、checkpoint 行和 Flyway 历史不因授权切换被删除。
- 回滚：按阶段从策略退回应用调用，最后才考虑空 schema 的 `rollback_phase1.sql`。
- 停机：只有将来的 Phase B 和 Checkpoint restrictive 需要排空。
- 进入下一步：没有下一步。本次不部署。

## 6. 影子和禁止项

影子使用独立容器、独立数据卷和独立 Redis。生产库只做事务只读快照。不执行生产授权迁移、Phase B、Checkpoint 009，不修改生产 RLS 和业务数据，不删除 Day72 到 Day81 的容器和数据卷，不执行 `DROP SCHEMA CASCADE`，不执行 `FLUSHDB` 或 `FLUSHALL`。

Java 进程、Python HTTP 进程和真实 HTTP 响应丢失没有在这次连成端到端。这些项目记为未执行。Redis GETDEL、PostgreSQL Grant 和一次真实的子进程退出有执行结果，结果文件是 `database/postgres/migrations/authorization/day82_results.json`。

## 7. 结论

- 持有者凭证保护：`caller_proof` 继续使用。它挡住只有 `grant_id` 的消费，错误证明不销毁凭证。持有 `grant_id` 和证明的任意 `agent_app` 连接可以消费一次。
- Java 用户身份认证：JWT 和 `AuthenticatedUser` 是用户身份的来源。请求体里的租户和用户不是。
- Java 到 Python 的服务间身份传递：一次性 Memory Ticket，Redis SHA-256 键、GETDEL、180 秒 TTL。兑换结果才是 Python 可以相信的声明。
- PostgreSQL 数据库授权：`agent_authorizer` 签发，`agent_app` 在业务事务里消费。声明限制操作。状态机仍是 Day72 的四种状态。
- Python 进程被攻破后的残余风险：可以使用已经拿到的凭证；在 Phase B 之前可以继续用 GUC 访问记忆；不能签发新的 Grant，也不能直接改台账。这不是“所有越权都已被防止”。

Day82 不批准生产迁移，也不批准 Phase B。

## 8. 本次文件

| 文件 | SHA-256 |
| --- | --- |
| `database/postgres/migrations/authorization/run_day82.py` | `eacf9ef92c68f301dca06731ee3541f1fb81de100495c7c541c94bfba7db6c5c` |
| `database/postgres/migrations/authorization/day82_results.json` | `e7491f73c67e3adbf8a0b41f8ff31df8a972909cedeec80d4e8cff27af2c35f2` |

设计文档自身的摘要在写入这一节之后单独计算，不写回文件，避免摘要覆盖自身。影子容器 `enterprise-agent-day82-auth-shadow` 和 `enterprise-agent-day82-redis-shadow` 保留。Day72 到 Day81 的容器仍在。
