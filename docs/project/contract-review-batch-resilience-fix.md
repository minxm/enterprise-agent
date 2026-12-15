# 合同模型审查批次容错修复报告

## 1. 原始问题与根因

此前 `compose_model_review` 逐批调用模型，但任意一批出现 JSON/结构校验异常就直接抛出；外层 `review_with_model` 捕获异常后改用关键词审查。这样会丢弃前面批次已经通过原文核验的风险。两次实际记录分别在第 7 批 `risk_level` 和第 9 批 `clause_name` 字段校验失败。

原始根因及记录见 [诊断报告](contract-review-keyword-fallback-diagnosis.md)。本次修复只调整批次错误处理、结果状态和前端展示；未重新调用真实模型。

## 2. 修改文件与实现

- `agent-python/app/agents/contract_review/model_review.py`
  - `compose_model_review`：每批独立调用、JSON/结构解析和原文核验。结构校验失败时最多额外请求一次；重试仍失败则将该批记为失败并继续下一批。
  - Chat 客户端的异常也按失败批次处理并继续后续批次。`ChatClient` 本身未修改，原有单次调用超时预算及最多 3 次传输层尝试保持不变；额外的结构校验重试最多再调用客户端一次。
  - 每批只处理该批解析出的风险；必须通过 `_ground_risk` 中既有的严格条件：`chunk_id` 相同、`chunk_index` 相同、`original_text` 是该对应文本片段中的连续原文子串。没有放宽校验；提示词增加了逐字保留字符、标点和空格的要求。
  - 保留去重键 `(chunk_id, chunk_index, original_text)`。移除了跨批次最多 20 条的整体截断，避免已核验风险因该上限丢失。
  - 日志仅记录批次序号、重试次数、状态、错误类别/白名单字段名、风险数、摘录核验通过/拒绝数和最终状态；不记录请求/响应正文、合同文本或 chunk 标识。错误日志字段经过白名单过滤。
- `agent-python/tests/test_contract_review_model.py`
  - 新增 Mock 场景覆盖结构重试成功、失败批次后续继续、保留前后批次已核验风险、所有批次失败时关键词降级、其他 chunk 的摘录拒绝、跨批次重复风险去重和安全日志字段。
- `frontend/src/approval/catalog.ts`、`frontend/src/contracts/review.ts`、`frontend/src/contracts/ReviewFacts.tsx`
  - 支持 `model_structured_partial`、`modelReviewStatus` 和 `modelBatchSummary`。
  - 部分结果以警告显示失败批数和“不完整”提示，同时只渲染后端核验过的模型风险；关键词降级仍沿用 `keyword_fallback`，其 `risks` 不会被解析为模型风险。
- 前端测试：`frontend/src/approval/catalog.test.ts`、`frontend/src/contracts/review.test.ts`、`frontend/src/pages/workspaceSplit.test.tsx`。

## 3. 三种最终状态

批次汇总结构为 `modelBatchSummary: { total, succeeded, failed }`。`succeeded` 表示该批模型输出完成 JSON 和结构校验；摘录是否核验通过单独统计。单批结构校验第一次失败、额外重试成功时，该批计为成功，重试数为 1。

| 结果 | 存储标记 | 实际处理 |
| --- | --- | --- |
| 完整模型审查成功 | `method=model_structured`，`modelReviewStatus=complete` | 所有批次完成结构校验，且至少有一条风险通过严格摘录校验；只返回通过核验的模型风险。 |
| 部分模型审查成功 | `method=model_structured_partial`，`modelReviewStatus=partial` | 至少一批失败且仍有通过严格摘录校验的风险；保留其他批次通过核验的风险，并附总批数、成功数、失败数。前端明确提示审查不完整。 |
| 模型审查失败 | `method=keyword_fallback`，`modelReviewStatus=failed` | 没有可采用的已核验结构化风险时，按现有规则用入库文本关键词结果降级。失败批数汇总随结果保存；关键词结果不包含模型风险。 |

客户端未装配时也会采用关键词结果并标记模型状态失败；尚未进入批次计划时不伪造批次数。原先未尝试模型的关闭开关路径保持现状。

## 4. 协议兼容性与数据库迁移

Java 的 `ApprovalView.reviewResult` 是 JSON 字符串；审批结果写入现有 `review_result` JSONB，Java 只校验来源及合同、文件、版本标识，不限制 `method` 或未知 JSON 字段。前端已扩展对应类型和解析。因此增加结果 JSON 字段及 `model_structured_partial` 不需要 Java 接口改动，也不需要数据库迁移。本次未执行迁移或修改数据库。

## 5. 测试结果与范围

- Python Mock：`.venv\\Scripts\\python.exe -m pytest -q tests/test_contract_review_model.py tests/test_contract_review_graph.py`，**25 项通过**。
- 前端相关测试：`npm test -- --run src/approval/catalog.test.ts src/contracts/review.test.ts src/pages/workspaceSplit.test.tsx`，**21 项通过**。
- 前端生产构建：`npm run build`，**成功**。构建提示主 JS bundle 超过 500 KB；本次未调整代码分割。
- 额外合并运行 HTTP 预算测试时，合同模型/图相关用例通过；`tests/test_http_budget.py` 中 `test_slow_drip_closes_the_socket_inside_the_budget` 和 `test_silent_hang_ends_the_calling_thread` 的 socket 关闭事件断言失败（合并结果 26 通过、2 失败）。该测试文件及 `agent-python/app/models/chat.py`、`app/models/http_budget.py` 均未修改；没有据此判断环境根因。
- 所有通过结果均为本地 Mock、UI 测试或构建检查，不代表真实模型验收；没有调用真实模型或重跑合同审查。

## 6. 尚未解决的问题与限制

- 部分成功只说明剩余批次成功处理且风险摘录通过原文校验，不代表风险说明本身是法律意见；界面继续提示模型说明需人工核对。
- 结构校验重试使用相同批次提示，不向模型发送失败响应正文或异常正文。若单批再次失败，该批风险不会进入结果。
- HTTP 预算测试的两项本地 socket 断言失败尚未单独定位；这不改变本次合同审查批次逻辑测试的通过结果。
- 未对已保存的旧审查结果重新计算或回填状态；新状态仅由之后执行的新审查结果生成。

## 7. 停止范围

没有更换模型、修改配置、重启服务、执行数据库迁移、修改 Java 审批/权限流程或发起真实合同审查；没有提交或推送 Git。实现与报告完成后停止，等待验收。
