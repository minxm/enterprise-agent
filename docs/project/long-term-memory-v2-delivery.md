# 长期记忆 V2.0 交付报告

日期：2026-12-29  
仓库：`D:\enterprise-agent`  
分支：`main`  
`HEAD`：`fd609ad`  
工作区：包含此前未提交的多 Agent 合同审查改动，以及长期记忆 V2.0 改动。未提交，未推送。

## 结论

长期记忆 V2.0 **达到隔离环境交付条件**，**未达到生产 Grant 部署条件**。

隔离环境已经具备：

- Legacy 本地库上的候选提取、确认、拒绝、正式保存和召回
- Grant 隔离库 `it_day105` 上的候选创建/确认 claim 闭环
- 真实模型验收和管理页浏览器验收
- 跨用户、跨租户、错误候选 ID、重复消费、无授权材料和候选表伪造 GUC 的失败关闭

当前不能按生产 Grant 库交付，原因是：

- 授权草案 `013` 只允许 `it_%` 库，不能直接用于生产或 `day119accept`
- 隔离库 `it_day105` 的正式记忆仍使用阶段一 GUC RLS。已消费 list grant 后伪造 `app.actor_id`，正式记忆可见集合会跟着 GUC 切换；候选表不会
- 生产若先应用 `006` 再启用确认 Grant，确认和提取时的正式记忆去重必须重新验收。当前 `006` 的正式记忆 SELECT 策略不包含 `memory_confirm_*` 或 `memory_candidate_create_*`

本次最终审查没有改业务实现，没有重跑已通过的真实模型、浏览器和全量自动化测试。未连接 `day119accept`。未执行生产迁移。未重置数据库或数据卷。未读取或输出密钥。未提交或推送 Git。

《企业合同知识管理系统——长期记忆需求设计 V2.0》没有在仓库中找到。交付依据是本次用户约束和现有代码。

## 审查分类

### 阻塞交付的安全或正确性问题

当前隔离环境交付没有发现必须立刻改代码的阻塞项。生产 Grant 部署前，正式记忆仍停在 GUC、或 `006` 之后确认去重失效，都属于部署阻断，不是这次隔离库 API 闭环失败。

### 可以接受并记录的 V2.0 首期限制

1. **正式记忆 GUC 与候选 Grant context 并存。** `it_day105` 上 `memory_item` 没有 `auth.current_context()` 策略，GUC 策略也不要求“当前事务没有授权上下文”。候选表在消费 Grant 后关闭 GUC 路径。结果是：候选授权按 claim 和绑定 ID 执行；正式记忆写入、列表、召回、删除仍依赖事务 GUC 中的租户和用户。正常 API 路径由 Python 按已校验 Grant 设置 GUC，跨用户和跨租户接口测试仍然失败关闭。这与 Day105 阶段一 Grant 基线一致，但不能把它说成正式记忆已经切到 Grant context RLS。
2. **Grant 提取时 pending 去重不可靠。** 候选创建 Grant 消费后只能看见绑定 ID。隔离库复测：同一正文连续两次 `store_candidates` 会留下 2 条 pending 候选。确认第二条时，因为该库正式记忆仍可被 GUC 读到，返回“相同记忆已经保存”，正式记忆仍只有 1 条。确认后再次提取同一正文，Grant 创建路径也能看到已保存正式记忆，写入 0 条。因此隔离库上不会重复保存正式记忆，但可以重复生成待确认候选。
3. **Grant 模式一次只保存模型返回的第一条候选。** 这是创建 Grant 只绑定一条候选 ID 的直接结果。
4. 管理页在模型返回空候选时只刷新列表。合同审查在记忆或 Grant 失败时跳过记忆并继续审查。浏览器验收只用了管理员账号。

### 后续版本再处理的事项

- 任务记忆
- 记忆向量化
- 让候选创建 Grant 在不扩大“读取其他候选”授权的前提下恢复 pending 去重，例如受控唯一约束或单独的去重授权
- 在完整 `006` Grant 库上为确认和提取补正式记忆去重可见性，避免重复保存正式记忆
- 原始 V2.0 需求文件缺失，无法逐条对照未转述条款

## 最终审查证据

隔离库 `it_day105`，端口 `55610`，只读核对和针对性复测：

| 检查项 | 结果 |
| --- | --- |
| `memory_item` 引用 `auth.current_context()` 的策略数 | 0 |
| 候选 GUC 策略要求当前事务没有授权上下文 | 是 |
| 正式记忆 GUC 策略要求当前事务没有授权上下文 | 否 |
| `content_sha256` 唯一索引 | 无 |
| 同一正文第二次 Grant 创建候选 | 写入 1 条，pending 合计 2 |
| 确认第二条重复候选 | 拒绝，提示相同记忆已经保存 |
| 确认后正式记忆条数 | 1 |
| 确认后再次提取同一正文 | 写入 0 条 |
| 已消费本人 list grant 后伪造 `app.actor_id` | 正式记忆改看见另一用户的正文；pending 候选仍是本人候选 |

此前 Grant 成功路径和拒绝场景仍然有效：创建候选、绑定候选 ID 的确认 Grant、确认成功、正式保存和召回；错误候选 ID、重复消费、跨用户、跨租户、无授权材料、候选表伪造 GUC 均失败关闭。

## Grant 授权闭环

候选侧闭环成立。正式记忆在隔离 Grant 库上仍走阶段一 GUC，删除继续使用 `memory_delete`。没有 Legacy 降级，没有扩大 `agent_app` 权限。

授权 claim：

- 提取消费 `memory_candidate_create_user` 或 `memory_candidate_create_tenant`。签发时不带记忆 ID。消费时绑定一条生成的候选 ID，并且一次只插入这一条候选
- 确认消费单独签发的 `memory_confirm_user` 或 `memory_confirm_tenant`。claim 绑定候选 ID 和版本。消费时校验用户、租户、动作和候选 ID
- 列表仍消费 `memory_list_user`、`memory_list_tenant` 或 `memory_list_visible`
- 详情仍消费 `memory_get`，绑定候选 ID
- 拒绝仍消费 `memory_update`，绑定候选 ID 和版本
- 显式保存正式记忆仍消费 `memory_create_user` 或 `memory_create_tenant`
- 正式记忆删除继续使用 `memory_delete`
- 候选没有独立删除接口

实现：

- 新增 `agent-python/migrations/012_memory_candidate_confirm_grant.sql`
- 新增隔离草案 `database/postgres/migrations/authorization/013_memory_candidate_confirm_grant.sql`
- Java `MemoryTicketStore`、`AuthorizationGrantWriter`、`MemoryAgentClient` 改为签发新 claim
- Python 路由、claim 解析、候选写入和确认写入按新 action 失败关闭
- Grant 启动就绪检查增加确认 claim 和候选创建策略
- 隔离库 `it_day105` 应用了 Agent 迁移 `012` 和授权草案 `013`。本地 `enterprise` 没有 auth schema，继续使用 `010` GUC。未对 `day119accept` 执行任何迁移

## 此前已通过、本次未重复的验收

### 真实模型

结果：通过。使用项目默认模型 `Qwen/Qwen2.5-7B-Instruct`。证据文件：`agent-python/tests/_integration/memory_v2_real_model.json`。本次没有重跑。该验收使用隔离库 `it_day104` 的 Legacy 路径，覆盖了提取去重。

### 管理页浏览器

结果：通过。本地 Vite `127.0.0.1:5173`、Java `8080`、Python `8000`，数据库是本地 compose Legacy 库。测试账号是独立注册租户。没有连接 `day119accept`。本次没有重跑。

## 已实现

- 复用原有正式记忆 CRUD、RLS、审计、独立 Memory 连接池和 Memory Grant 票据。
- 新增候选表和迁移 `010_memory_candidate.sql`。
- 新增 Grant 候选策略迁移 `011_memory_candidate_grant_policies.sql`。
- 新增创建/确认 claim 迁移 `012_memory_candidate_confirm_grant.sql` 和隔离草案 `013`。
- 新增提取、候选列表、确认、拒绝。
- 确认前候选不会被召回。拒绝或确认后候选正文清空。
- Legacy 路径下，相同摘要的待确认候选和有效正式记忆不会重复写入。Grant 隔离库上，确认路径能阻止重复正式记忆；提取路径不能阻止重复 pending 候选。
- 合同审查启动时跨 Agent 召回；恢复时不注入记忆。
- 管理页可以查看详情，并提取、确认和拒绝候选。
- 记忆仍被当作不可信上下文。

## 测试证据

授权闭环修复时的受影响自动化测试：

```text
.\.venv\Scripts\python.exe -m pytest tests/test_memory_create_binding.py tests/test_internal_memory.py tests/test_internal_memory_candidates.py tests/test_memory_database_pool.py -q
48 passed

$env:INTEGRATION_ENV_FILE="D:\enterprise-agent\agent-python\tests\_integration\day105.env"
$env:INTEGRATION_REQUIRED="1"
.\.venv\Scripts\python.exe -m pytest tests/test_grant_recall_integration_postgres.py tests/test_grant_memory_candidate_postgres.py -q
20 passed

mvn "-Dtest=MemoryControllerTest,MemoryAgentClientTest,MemoryTicketStoreTest,AuthorizationGrantWriterTest,MemoryGrantIssuerTest,InternalMemoryTicketControllerTest" test
Tests run: 44, Failures: 0, Errors: 0, Skipped: 0
```

本次最终审查只补了隔离库针对性核对，没有重跑上述已通过测试。

## 工作区改动边界

`HEAD` 仍是 `fd609ad`。本次审查没有回退、覆盖或提交任何未提交内容。

长期记忆 V2.0 相关改动包括候选迁移、提取确认、Grant claim、记忆页和 V2 文档。多 Agent 合同审查改动包括 `contract_review`、审批协作接口、审查页和对应文档。`internal_memory.py`、`service.py`、`MemoryAgentClient.java`、架构文档等文件同时承载两类改动，合并时必须整文件保留。

## 未完成

- 未找到原始 V2.0 需求设计文件。
- 任务记忆未纳入。
- 记忆仍未向量化。
- 生产 Grant 授权变更未执行。
- 浏览器验收没有再登录普通成员账号。

## 生产部署前仍需执行的迁移和验收

1. 单独审批并准备生产或验收 Grant 库。不要对 `day119accept` 直接执行当前 `013`。
2. 按授权计划应用正式记忆 context 策略，至少包括 `006`，使 `memory_item` 在已消费 Grant 后不再走可伪造 GUC 路径。
3. 应用创建行绑定，使 `consume_grant` 绑定的正式记忆 ID 能通过 `006`/`011-bind` 写入策略。`013` 已在隔离库绑定创建 ID，但生产库若只应用了旧 `006` 插入策略，创建会失败关闭。
4. 应用候选迁移 `010`、`011`、`012`，以及经过生产审批的 claim/`consume_grant` 更新。当前 `013` 带 `it_%` 限制，不能原样用于生产。
5. 在完整 Grant 库上重做：创建候选、确认、正式保存、召回、删除；跨用户、跨租户、伪造 GUC；提取和确认去重。重点确认 `006` 之后确认路径仍能发现已保存的相同正式记忆。
6. Grant 模式启动就绪检查必须通过。失败时保持失败关闭，不回退 Legacy。
7. 用生产等价配置做一次管理页和真实模型抽检。

## 使用前

开发环境启动 Python 后会应用迁移 `010`、`011` 和 `012`。没有 auth schema 的库会继续使用候选 GUC 策略。Grant 模式就绪检查现在要求确认 claim 和创建行绑定。授权草案 `013` 有独立确认门槛，不要和候选表迁移混在一次未确认的库变更里。不要对 `day119accept` 执行本次未确认的授权草案。
