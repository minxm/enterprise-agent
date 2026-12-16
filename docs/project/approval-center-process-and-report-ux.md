# 审批中心智能审批过程与报告体验优化

## 交付摘要

审批中心现在展示当前租户最近 100 条审批任务，并把人工审批状态与 Agent 审查状态分开展示。审批详情从服务端重新读取已保存报告、审批审计和执行记录；报告按审批任务及其合同、文件、版本校验后展示。没有报告时会依据已保存状态说明正在执行、执行失败或状态不可追溯。

本次没有新增数据库表或字段，没有执行数据库迁移，也没有重启、部署服务或调用真实模型。

## 1. 根因及代码证据

1. 旧审批列表调用 `ApprovalController.list` → `ApprovalService.listPending` → `JdbcApprovalStore.listPending`，只查 `status = 'pending'` 的任务，返回的是 `ApprovalView`。列表前端只显示任务/合同标识和人工审批状态，没有报告是否可查看、审查方式、结论或风险数量。因此已完成、部分完成和失败的 Agent 审查无法从列表中直观看到。
2. 报告原本保存在 `business.approval_task.review_result`。`JdbcApprovalStore.selectTask` 已把该字段读回审批详情；所以问题不是报告从未进入详情协议，而是报告只有在 Agent 返回的事件中包含有效结果后才会被保存。旧 `ApprovalController.run` 先等待 `notifier.start` 完整返回，再调用 `ApprovalService.recordReviewEvent`。调用异常或没有有效报告时，任务没有持久化的 Agent 失败/运行标记，详情只能显示泛化的空结果状态。
3. 页面中的 SSE 事件数组是 React 组件状态。刷新后会清空；旧详情没有重新读取 `/api/v1/approval-tasks/{id}/audits` 来重建已有的审批时间线。审核审计原本记录创建、批准、驳回等人工操作，不是完整的 Agent 内部步骤日志。
4. 审批任务 `status` 表示人工审批决定流程，不等于 Agent 审查状态。仅凭 `pending` 不能判断 Agent 尚未开始、正在执行、执行失败或报告已准备好。

## 2. 原有数据流与报告保存链路

合同审查创建审批任务并绑定合同、文件及版本后，前端调用 Java 的 `POST /api/v1/approval-tasks/{id}/run`。`ApprovalService.recordExecutionStarted` 通过 `inTenant` 的 `TransactionTemplate` 单独提交开始标记；外部 Agent 调用在该事务之外执行。Java 通过 Agent notifier 获取 Python 返回的 SSE 事件；收到报告后，`ApprovalService.persistAgentEvents` 在一个新的 `inTenant` 事务中校验报告来源及合同/文件/版本标识，再写入报告和允许列表中的执行事件。若该事务内校验或写入失败，报告和相应事件一起回滚；控制器随后尝试在独立事务中写入失败标记。详情查询通过 `ApprovalService.get` 和 `JdbcApprovalStore.find` 读取同一审批任务的报告 JSON。既有任务级查询和租户约束保持不变。

此前执行状态只在浏览器内存和本次 SSE 响应中可见。新增流程记录写在 `review_result` JSONB 的可选 `_execution` 节点中，报告其他字段保持原形；报告写入时保留该节点。运行开始事件在调用 Agent 前写入；Agent 返回后，Java 保存允许列表中的事件及报告；调用失败时保存失败标记。没有报告时只写 `_execution`，不会伪装成审查报告。服务端记录的时间代表“收到/记录事件的时间”，不代表 Python 内部步骤的精确发生时间。

## 3. 修改文件

### Java 后端

- `ApprovalController.java`：增加审批中心查询；在 Agent 调用前保存开始状态，在调用返回后保存报告和允许列表中的执行事件；调用失败时记录失败状态。保留已有审批、拒绝和恢复操作，并保存恢复事件。
- `ApprovalService.java`：在当前租户上下文中校验报告身份、持久化执行事件，并沿用现有审批读取/决定权限。
- `ApprovalStore.java`、`JdbcApprovalStore.java`：增加审批中心视图和执行事件写入。列表查询按当前租户读取任务、合同名称、报告摘要和执行状态；报告只有在来源和任务绑定标识匹配时才标记为可查看。
- `ApprovalViews.java`：增加 `ApprovalCenterView` 返回结构。
- `ApprovalControllerTest.java`、`ApprovalServiceTest.java`、`ApprovalPersistenceTest.java`：覆盖开始/失败状态、Agent 事件保存、权限与租户作用域、执行事件和报告合并等行为。

### 前端

- `frontend/src/api/approvals.ts`：增加审批中心和任务审计读取函数。
- `frontend/src/approval/catalog.ts`：解析报告和允许列表内的持久化执行事件，并分别映射人工审批和 Agent 状态。
- `frontend/src/pages/approvals/index.tsx`：展示合同名称、人工审批状态、智能审查状态、结论、风险数、报告可查看状态和创建时间。
- `frontend/src/pages/approvals/detail.tsx`、`frontend/src/pages/approvals/ApprovalProcess.tsx`、`frontend/src/approval/process.ts`：详情页加载任务和审计；展示八个流程节点，并明确标记没有事件证据的环节。报告查询失败与审计查询失败分别呈现；执行状态为 running 时不显示重新获取按钮。
- `frontend/src/contracts/ReviewFacts.tsx`、`frontend/src/contracts/review.ts`：展示报告空状态、模型风险级别、部分完成提示、失败批次统计和关键词降级说明。
- 新增或更新测试：`frontend/src/api/approvals.test.ts`、`frontend/src/approval/catalog.test.ts`、`frontend/src/approval/process.test.ts`、`frontend/src/pages/approvals/ApprovalProcess.test.tsx`、`frontend/src/contracts/review.test.ts`。

Python Agent Runtime 未修改。

## 4. 接口及字段

- `GET /api/v1/approval-tasks?status=pending` 保持原行为，仍返回待人工处理的任务。
- 新增 `GET /api/v1/approval-tasks?status=all`，只接受该查询参数，返回当前租户最近 100 条任务的审批中心摘要：`approvalId`、`contractId`、合同编号/名称、人工 `status`、创建/决定时间、`reportAvailable`、`reviewMethod`、`modelReviewStatus`、`riskCount`、`reviewConclusion`、`executionState`、最近执行事件及服务端记录时间。
- `GET /api/v1/approval-tasks/{id}` 继续返回任务详情和 `reviewResult`；`GET /api/v1/approval-tasks/{id}/audits` 继续返回任务审计。详情页面刷新后重新请求二者，报告读取独立于审计请求，因此审计查询失败不会清空已读取报告。
- `review_result._execution` 只保存执行状态与允许列表中的事件名/记录时间，不保存合同正文或模型响应。`review_result` 中原有报告数据继续提供结论、风险、摘录、方法、模型状态和批次摘要。

## 5. 流程状态和持久化边界

报告和执行状态分开判断：

- `model_structured + complete`：审查完成。
- `model_structured_partial + partial`：部分完成，提示报告不完整并显示已有批次失败数。
- `keyword_fallback + failed`：显示审查失败/关键词降级，不标记成模型结构化审查。
- 没有报告且执行状态为 `running`：显示审查中/报告生成中；没有结束事件时明确说明无法判断仍在运行还是进程已中断。
- 没有报告且执行状态为 `failed`：显示审查失败、报告未生成。
- 没有报告且无执行事件：显示状态不可追溯，不推断失败或成功。

详情步骤包括审批申请、文件解析、知识检索、AI 审查、依据核验、报告生成、等待人工审批和人工审批完成。当前没有单独保存文件解析及知识检索事件，因此这两步明确标记“不可追溯”；风险核验只说明最终报告中保留的模型风险通过了原文核验，当前报告没有持久化拒绝摘录数。Agent 调用通过现有 notifier 返回后才批量保存结果；所以执行中可以恢复“已开始”状态，但还没有实时持久化的解析、检索、逐批模型进度。本次没有新增复杂工作流或假造进度。

所有审批查询和状态写入按既有用户身份、权限和当前租户执行。报告显示前校验 `source`、合同 ID，以及任务存在绑定值时的文件/版本 ID；前端详情再次核对合同、文件和版本。跨审批任务不会共用报告字段。历史任务若没有新增 `_execution` 记录，其过程仍不可追溯；如果旧任务缺少文件/版本绑定，也无法从旧任务字段证明当时选择的具体版本。

## 6. 测试结果

- 前端 Vitest：26 个测试文件、126 个测试通过。覆盖审批中心响应、详情/审计查询错误、报告/部分成功/关键词降级/执行失败状态、刷新后的持久化事件解析、不可追溯步骤、批准/驳回状态和报告身份过滤等 Mock/单元行为。
- 前端 `npm run build`：通过（TypeScript 检查和 Vite 构建）。构建输出有既有的大型 JavaScript chunk 提示；未阻断构建。
- Java 定向 Maven 测试：`ApprovalServiceTest` 与 `ApprovalControllerTest` 共 13 项通过，0 失败、0 错误。
- `ApprovalPersistenceTest` 增加了要求隔离 JDBC 环境的数据库集成覆盖，但本次未设置 `APPROVAL_IT_JDBC_URL`，因此未运行，不能称为真实数据库验收。
- 没有对运行中的 Java/Python/数据库进行真实接口联调，也没有真实模型调用；Mock 与单元测试不等于部署环境验收。

## 7. 数据库与部署情况

没有 DDL、迁移文件或数据库迁移。执行元数据使用现有 `approval_task.review_result` JSONB 列中的可选属性；现有报告读取器忽略该未知属性，报告写入会保留它。没有执行迁移、重启或部署。

## 8. 未解决事项与风险

- 审批中心目前固定返回最近 100 条记录，尚无分页。
- Agent 执行未持久化心跳；有开始但没有结束标记的任务无法区分长时间运行和异常中断。
- 文件解析、知识检索、逐批调用以及摘录拒绝数量没有独立持久化事件，详情会标记不可追溯，不显示虚构时间或计数。
- 既有历史任务不会自动补造执行事件。
- 真实数据库及浏览器到运行服务的接口联调尚未完成；需在隔离环境确认列表查询 SQL、JSONB 更新和租户 RLS 实际行为。

## 9. 真实联调状态

未完成真实接口联调。此次只运行前端测试/构建和 Java 定向测试，未连接数据库、未启动服务、未调用真实 Agent 或真实模型。

## 10. 后续验收建议

部署到隔离验收环境后，分别验证：已有完整报告、部分报告、关键词降级、运行失败以及无报告历史任务；刷新详情确认报告和 `_execution` 仍可读；使用不同租户账号确认列表/详情隔离；并验证批准、驳回和恢复操作。数据库集成测试应在专用隔离数据库配置 `APPROVAL_IT_JDBC_URL` 后运行。此步骤需要后续授权部署，本次未执行。
