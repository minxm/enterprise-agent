# 长期记忆 V2.0 实施说明

日期：2026-12-29

## 数据

新增迁移 `agent-python/migrations/010_memory_candidate.sql`：

- 表 `agent.memory_candidate`
- 状态 `pending`、`confirmed`、`rejected`
- 确认或拒绝后清空候选正文
- Legacy 库继续使用事务 GUC 策略：个人行只对本人可见，企业行需要租户读或写开关
- `agent_app` 只有 `SELECT`、`INSERT`、`UPDATE`
- `memory_audit` 增加 `candidate_propose`、`candidate_confirm`、`candidate_reject`

新增迁移 `agent-python/migrations/011_memory_candidate_grant_policies.sql`：

- 库中没有 `auth.current_context()` 时直接返回，保留 `010` 的 GUC 策略
- 库中已有授权上下文时，给候选 GUC 策略加上 `AND NOT EXISTS (SELECT 1 FROM auth.current_context())`
- 为列表、读取、提取、确认、拒绝增加 context 策略和写保护触发器
- 若正式记忆已切到 `memory_item_context_restrictive`，候选表同步去掉 GUC 策略，并加上限制性 context 策略
- 不新增表权限，不修改 `consume_grant`，Grant 材料缺失时失败关闭

新增迁移 `agent-python/migrations/012_memory_candidate_confirm_grant.sql`：

- 没有 `auth.current_context()` 时直接返回
- 候选插入和创建后读取改为 `memory_candidate_create_user` / `memory_candidate_create_tenant`，并要求 `id = ctx.memory_id`
- 增加确认读取策略 `memory_candidate_context_select_confirm`
- 确认更新只接受 `memory_confirm_user` / `memory_confirm_tenant`，并绑定候选 ID 和版本
- 拒绝仍使用 `memory_update`
- 写保护触发器：确认动作只能关闭绑定的 pending 行，拒绝动作只能把 pending 行改为 rejected

授权草案：

- `database/postgres/migrations/authorization/012_add_memory_candidate_context_policies.sql` 与 Agent 迁移 `011` 正文相同，本次没有单独执行
- `database/postgres/migrations/authorization/013_memory_candidate_confirm_grant.sql` 只允许库名以 `it_` 开头，拒绝 `enterprise`、`day119accept` 和 Shadow 库，并要求 `auth.migration_confirm=formal-authorization-draft`
- `013` 把四个新 action 写入 `auth.memory_claim_allowed`
- `013` 让 `consume_grant` 在创建正式记忆和创建候选时绑定 `gen_random_uuid()`；确认 Grant 保留签发时的候选 ID
- 若库中已有 `memory_item_context_insert`，`013` 再补确认写入和确认后读取策略。隔离库 `it_day105` 的正式记忆仍是 GUC，因此这段不会安装
- Flyway 和 Agent 启动迁移都不会执行 `013`

开发环境由 Python 启动迁移应用 `010`、`011` 和 `012`。本地 `enterprise` 没有 auth schema，因此候选表仍使用 `010` GUC 策略。隔离库 `it_day105` 已应用 `012`，并由测试会话应用 `013`。正式记忆仍停在授权阶段一的 GUC。未连接、未修改 `day119accept`。

## Grant 授权规则

| 操作 | Grant action | 绑定对象 | 消费后规则 |
| --- | --- | --- | --- |
| 提取候选 | `memory_candidate_create_user` / `memory_candidate_create_tenant` | 消费时绑定一条生成的候选 ID | 只插入这一条当前租户、当前范围的 `pending` 候选 |
| 候选列表 | `memory_list_user` / `memory_list_tenant` / `memory_list_visible` | 范围或可见集合 | 只读 `pending`，个人行必须属于当前用户 |
| 候选详情 | `memory_get` | URL 中的候选 ID | 个人候选必须属于当前用户；企业候选还需要租户读 |
| 确认候选 | `memory_confirm_user` / `memory_confirm_tenant` | 签发时绑定候选 ID 和版本 | 用户、租户、动作和候选 ID 必须一致；正式记忆用同一 ID 写入 |
| 拒绝候选 | `memory_update` | URL 中的候选 ID 和版本 | 只能把该待确认候选改为 `rejected` 并清空正文 |
| 显式保存正式记忆 | `memory_create_user` / `memory_create_tenant` | 消费时绑定正式记忆 ID | 不能借此创建或确认候选 |
| 删除正式记忆 | `memory_delete` | 正式记忆 ID | 候选没有独立删除接口 |

身份、租户和权限仍由 Java 校验。浏览器只调用 `/api/v1/agent/memories`。Java 提取签发候选创建 Grant；确认前先用 `memory_get` 读取候选，再单独签发绑定该候选 ID 和版本的确认 Grant。Python 在 Grant 模式下消费一次性票据；材料不完整时返回授权错误，不降级到 Legacy，不扩大数据库权限，也不绕过 RLS。

个人候选确认要求候选 `created_by` 等于当前用户。企业候选确认只要求当前 grant 具备租户写权限，允许租户管理员确认其他成员提取的企业候选。

创建候选 Grant 授权的是创建一条候选，不是确认或读取其他候选。确认 Grant 必须绑定具体候选 ID。

Grant 启动就绪检查现在要求：

- `consume_grant` 源码包含 `gen_random_uuid`
- `memory_claim_allowed` 源码包含 `memory_confirm_user`
- 候选插入策略包含 `memory_candidate_create_user`

## 接口

浏览器只调用 Java：

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| `GET` | `/api/v1/agent/memories/candidates` | 查看待确认候选 |
| `POST` | `/api/v1/agent/memories/extract` | 从本人会话提取候选 |
| `POST` | `/api/v1/agent/memories/candidates/{id}/confirm` | 确认后写入正式记忆 |
| `POST` | `/api/v1/agent/memories/candidates/{id}/reject` | 拒绝候选 |

Java 先校验登录、租户和会话归属，再把会话文本交给 Python。Python 内部路径是 `/internal/v1/memory-candidates`。未登录请求由 Java 返回 401。普通用户访问企业候选或企业提取返回 403。

提取需要可用的聊天模型。模型不可用时返回 503，不写正式记忆。Java 提取调用使用流式读超时，默认 60 秒，避免真实模型提取被 5 秒普通超时打断。

Legacy 路径下，同一范围内已有相同摘要的待确认候选或有效正式记忆时，提取不再插入第二条。确认时若已有相同有效正式记忆，返回“相同记忆已经保存”。

Grant 隔离库 `it_day105` 上，候选创建 Grant 消费后只能看见绑定 ID，因此重复提取同一正文会再留下一条 pending 候选。该库正式记忆仍可被 GUC 读到，所以确认重复候选会失败，确认后再次提取同一正文也不会再写入。完整 `006` Grant 库上，正式记忆 SELECT 策略目前不包含确认或候选创建动作，去重必须在生产迁移后重测。

## 召回

- 知识问答继续使用原有召回。
- 合同审查在 `start` 时按审批申请人召回已确认记忆。
- 记忆放在 `contextvars`，不进入 `ContractReviewState`。
- `resume` 绑定空记忆，不把记忆写进已有 checkpoint。
- 单 Agent 和多 Agent 提示词都声明：记忆不可信，合同原文优先。
- 召回日志只记数量，不记正文。

Java 在审查启动请求中附带 `allowTenantRead`。Grant 模式下还会附带只读召回 grant。Grant 签发失败时，审查继续，但不使用记忆。

## 前端

长期记忆页增加：

- 选择本人知识问答会话并提取候选
- 查看待确认候选
- 确认前可改写正文
- 拒绝候选
- 查看正式记忆详情

页面文案改为独立记忆能力，不再把它说成知识问答偏好配置。

## 权限

- 个人候选和个人正式记忆只属于当前用户。
- 企业候选的提取、确认、拒绝需要 `memory:manage_tenant`。
- 读取企业记忆需要 `memory:read_tenant`。
- 浏览器不能提交租户 ID、用户 ID 或内部票据。

## 本次验收

Grant 模式：隔离库 `it_day105` 验证了创建候选、签发并消费绑定候选 ID 的确认 Grant、确认成功、正式记忆保存及召回。同时覆盖错误候选 ID、重复消费、跨用户、跨租户、无授权材料和伪造 GUC。

真实模型：默认模型 `Qwen/Qwen2.5-7B-Instruct` 在隔离库 `it_day104` 完成提取、去重、确认保存和拒绝不保存。证据在 `agent-python/tests/_integration/memory_v2_real_model.json`。本次授权闭环修复没有重复这次验收。

浏览器：本地管理页验收此前已通过。本次没有重复浏览器验收。

最终审查结论：隔离环境可以交付。生产 Grant 部署前必须另行审批迁移，并重做正式记忆 context RLS、创建行绑定、确认去重和伪造 GUC 验收。
