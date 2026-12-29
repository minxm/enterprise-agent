# 长期记忆 V2.0 设计核对

日期：2026-12-29  
仓库：`D:\enterprise-agent`

## 需求来源

本次要求先阅读《企业合同知识管理系统——长期记忆需求设计 V2.0》。仓库、`docs/` 和当前会话记录中都没有这份文件。实现依据是用户本次给出的已确认约束，以及现有代码和架构边界。没有重新讨论这些约束。

已确认范围：

- 长期记忆是独立的 Agent 基础能力，不是知识问答配置。
- 首期覆盖个人记忆和企业记忆。任务记忆不在本次范围。
- 支持保存、查看、修改、删除、确认，以及跨 Agent 召回。
- AI 提取结果只能作为候选。未经用户确认，不得写入正式记忆。
- Java 负责身份、租户、权限和管理接口。Python 负责召回和 Agent Runtime 接入。
- 保留 Memory Grant、RLS、审计和独立连接池。
- 个人记忆与企业记忆隔离，不能跨用户或跨租户泄露。
- 记忆是不可信上下文，不能改变权限、安全规则或工具授权，也不能当作合同事实。
- 记忆正文不能写入不应保存它的 State、Checkpoint、会话历史、日志或 SSE。

Grant 授权闭环按本次确认方案执行：

- 创建候选记忆：Grant 只授权创建一条候选记忆，不能借此确认、读取或操作其他候选。
- 确认候选记忆：候选创建成功后，单独签发确认 Grant，并把具体候选记忆 ID 绑定到授权 claim。消费时验证用户、租户、操作类型及候选 ID。
- 拒绝、列表、详情继续使用原有授权边界。
- 正式记忆删除继续使用 `memory_delete`。
- 保持 RLS 和失败关闭。不允许 Legacy 降级、扩大数据库权限或伪造 GUC 绕过授权。

## 与现有实现的差异

| 项 | 现有实现 | V2.0 处理 |
| --- | --- | --- |
| 正式记忆 CRUD | `agent.memory_item` 已支持个人和企业范围的保存、查看、修改、归档、删除 | 复用，不重做 |
| 管理页 | `/memories` 已能显式维护记忆 | 补候选列表、提取、确认和拒绝 |
| 知识问答召回 | 已在图启动前召回，并通过 `RunContext` 传递 | 保持原行为 |
| 合同审查召回 | 原先没有召回 | 启动时召回，恢复时不注入 |
| 候选确认 | 没有候选表 | 新增 `agent.memory_candidate` |
| 架构文档 5.6 | 仍写审批 resume 后由 Java 允许才写入 | 按现有代码和本次约束改正 |
| 授权 SQL | 原有 Memory action 不含候选创建和确认 | 新增四个 claim。不改既有 `004`/`006`/`011` 授权脚本正文。隔离库通过草案 `013` 更新 `memory_claim_allowed` 和 `consume_grant` |

## 授权 claim

| 操作 | Grant action | claim 绑定 | 消费后规则 |
| --- | --- | --- | --- |
| 提取并创建候选 | `memory_candidate_create_user` / `memory_candidate_create_tenant` | 签发时 `memory_id` 为空；消费时绑定一条生成的候选 ID | 只插入这一条 `pending` 候选 |
| 确认候选 | `memory_confirm_user` / `memory_confirm_tenant` | 签发时绑定候选 ID 和版本 | 只能确认该候选，并把同一 ID 写入正式记忆 |
| 候选列表 | `memory_list_user` / `memory_list_tenant` / `memory_list_visible` | 范围或可见集合 | 只读 `pending` |
| 候选详情 | `memory_get` | URL 中的候选 ID | 个人候选属于当前用户 |
| 拒绝候选 | `memory_update` | URL 中的候选 ID 和版本 | 只能拒绝该待确认候选 |
| 正式记忆创建 | `memory_create_user` / `memory_create_tenant` | 消费时绑定正式记忆 ID | 显式保存，不写候选 |
| 删除正式记忆 | `memory_delete` | 正式记忆 ID 和版本 | 候选没有独立删除接口 |

创建候选 Grant 不能确认、读取其他候选，也不能写入正式记忆。确认 Grant 必须带候选 ID；错误候选 ID、重复消费、跨用户、跨租户、缺少授权材料和伪造 GUC 都失败关闭。

## 最小设计

1. 正式记忆仍只来自用户显式保存，或用户确认候选。确认后的 `memory_item.source` 仍是 `user_explicit`。确认成功时，正式记忆 ID 等于候选 ID，这样绑定 claim 可以同时约束候选关闭和正式写入。
2. 提取接口只写 `pending` 候选。Grant 模式下一次创建 Grant 只保存一条候选。解析阶段丢弃业务事实类型和疑似密钥。
3. 召回继续只读 `active` 且未过期的 `memory_item`。
4. 候选接口使用独立 claim，不复用正式记忆创建 Grant。这样不必重构整个 Grant 系统。
5. 合同审查召回失败或缺少 grant 时跳过记忆，审查继续。这是为了不破坏现有单 Agent 和多 Agent 流程。知识问答在 grant 模式下仍按原规则失败关闭。
6. Grant 模式下，候选表由迁移 `011` 安装基础 context 策略，再由迁移 `012` 把创建和确认切到新 claim。没有 `auth.current_context()` 的库继续使用 `010` GUC。授权草案 `013` 只允许 `it_%` 库，拒绝 `day119accept`。
7. 隔离 Grant 库 `it_day105` 的正式记忆仍使用阶段一 GUC。候选表在消费 Grant 后只认授权上下文。这是当前隔离环境基线，不是正式记忆已经完成 Grant context 切换。
8. 候选创建 Grant 只能看见绑定 ID，因此 Grant 提取不能可靠发现其他 pending 候选。确认路径在该隔离库上仍能通过正式记忆 GUC 可见性阻止重复保存。完整 `006` 库必须重新验收去重。

## 不做的事

- 不实现任务记忆。
- 不把记忆向量化。
- 不自动把对话写入正式记忆。
- 不部署 `day119accept`，不提交或推送 Git，不重置数据库或数据卷。
