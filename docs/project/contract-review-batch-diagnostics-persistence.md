# 合同模型审查批次核验统计持久化

## 结论

每批已经算出的风险数量、摘录核验结果和结构重试次数，现在写入审查结果的 `modelBatchSummary.batches`。完整成功、部分成功和关键词降级都会保留这些统计。模型是否采纳某条风险，仍只看 `_ground_risk` 的原有结果；统计字段不参与该判断。

因此之后可以区分：

| 情况 | 成功批次上的计数 |
| --- | --- |
| 模型返回空 `risks` | `parsed_risk_count = 0`，`verified_risk_count = 0`，`rejected_risk_count = 0` |
| 返回了风险，但全部未通过摘录核验 | `parsed_risk_count > 0`，`verified_risk_count = 0`，`rejected_risk_count = parsed_risk_count` |
| 部分风险通过 | `verified_risk_count > 0`，`rejected_risk_count` 为实际被拒条数 |

失败批次没有解析结果时，三项风险计数和 `reject_reasons` 为 JSON `null`，不是 0。0 只表示“已经解析，且该侧数量为零”。

## 1. 新增统计字段

`modelBatchSummary` 原有 `total`、`succeeded`、`failed` 不变。`succeeded` 仍表示该批最终完成了 JSON 与结构校验，不表示摘录已通过。

新增 `batches`，每个元素来自该批实际执行：

| 字段 | 含义 |
| --- | --- |
| `batch_index` | 批次序号，从 1 开始，与原日志 `index` 相同 |
| `status` | 该批最终状态：`success` 或 `failed` |
| `parsed_risk_count` | 结构解析得到的风险条数。失败批为 `null` |
| `verified_risk_count` | `_ground_risk` 返回已核验风险的条数，含随后被跨批去重、未写入最终 `risks` 的条数。失败批为 `null` |
| `rejected_risk_count` | `_ground_risk` 返回空的条数。失败批为 `null` |
| `structure_retry_count` | 该批结构校验额外请求次数。现有上限仍是一次，所以值为 0 或 1 |
| `reject_reasons` | 仅成功批。四类计数之和等于 `rejected_risk_count`。失败批为 `null` |

成功批始终满足 `parsed_risk_count = verified_risk_count + rejected_risk_count`。计数在批次循环内累加，不从最终报告的 `risks` 长度反推。

`reject_reasons` 使用现有 `_reject_reason` 的返回值，只在 `_ground_risk` 已经拒绝该条之后计数：

| 持久化字段 | 现有返回值 | 含义 |
| --- | --- | --- |
| `chunk_not_found` | `chunk` | 本批没有任何分块具有该 `chunk_id` |
| `chunk_index_mismatch` | `index` | `chunk_id` 在本批存在，但 `chunk_index` 对不上 |
| `excerpt_not_contiguous` | `excerpt` | 标识匹配，但 `original_text` 不是该分块中的连续子串 |
| `other` | `status`、`blank`，以及任何未映射代码 | 见第 5 节 |

没有保存模型原始响应、合同正文、原文摘录、API Key 或 Token。提示词、输出 Schema、`_ground_risk` 的判定、批次重试上限，以及完整成功、部分成功、关键词降级的分支条件都没有改。

## 2. 三种结果路径如何保存统计

三条路径都使用同一次循环产生的 `batch_summary`。

| 路径 | 标记 | 统计如何留下 |
| --- | --- | --- |
| 完整成功 | `method=model_structured`，`modelReviewStatus=complete` | `_envelope` 写入带 `batches` 的 `modelBatchSummary` |
| 部分成功 | `method=model_structured_partial`，`modelReviewStatus=partial` | 同上。成功批带实际计数；最终失败的批用 `null` 计数，并保留该批的 `structure_retry_count` |
| 关键词降级 | `method=keyword_fallback`，`modelReviewStatus=failed` | `compose_model_review` 在 `no_verified` 上带出同一份汇总；`_failed_model_fallback` 把它复制到关键词结果上。结构全部成功但没有任何核验通过的风险时，成功批的 0 通过计数仍在 |

客户端未装配、或异常发生在进入批次计划之前时，仍不伪造批次数，也不补一份空的 `batches`。

## 3. Java 和前端兼容性

Java 继续把审查 JSON 整段写入现有 `review_result`。`reviewMatches` 仍只核对来源和合同、文件、版本标识，不按字段白名单裁剪。没有新增表，也没有数据库迁移。

`ApprovalServiceTest.storedReviewKeepsBatchDiagnosticsAndOlderSummaries` 确认：

- 含 `batches`、拒绝原因和失败批 `null` 的审查 JSON 保存后再读出，字符串不变。
- 只有 `total`、`succeeded`、`failed` 的旧汇总同样可以保存和读出。

前端 `storedReview` 在汇总的三个总数合法时保留结果。`batches` 缺失时行为与原来一样，只留下三个总数。`batches` 长度与 `total` 一致、成功批满足计数等式、失败批使用 `null` 时，诊断明细会留在解析结果里。失败批若被写成 0，解析时丢弃整段 `batches`，避免把“未解析”显示成“解析出 0 条”；三个总数和风险采用结果仍保留。关键词降级结果里的模型 `risks` 继续不会被当成已核验风险。页面上的批次说明仍是总计、成功、失败批数，审查结论文案没有改。

## 4. 测试结果

全部为 Mock 或本地测试，没有调用真实模型。

- Python：`agent-python\.venv\Scripts\python.exe -m pytest -q tests/test_contract_review_model.py tests/test_contract_review_graph.py`，**32 项通过**。覆盖空 `risks`、3 条全拒绝、3 条中 2 条通过、两批不同计数、结构重试一次后成功、一批最终失败而其他批成功、全部结构成功但无核验通过后的关键词降级，以及完整成功、部分成功、关键词降级三条路径上的汇总。断言包含 `parsed_risk_count = verified_risk_count + rejected_risk_count`，以及拒绝原因合计等于拒绝条数。跨批重复摘录仍只保留一条风险，但两批的 `verified_risk_count` 各自为 1。
- 前端：`npm test -- --run src/approval/catalog.test.ts src/contracts/review.test.ts src/pages/workspaceSplit.test.tsx`，**24 项通过**。覆盖新字段读取、旧汇总缺少 `batches`，以及失败批被写成 0 时不把该批当成已解析。
- Java：`mvn -Dtest=ApprovalServiceTest test`，**8 项通过**，含新增的保存与读取用例。Maven 编译写了本机 `backend-java/target`。没有重启或部署正在运行的服务。

## 5. 未能可靠分成独立类别的核验失败

被拒条数本身是 `_ground_risk` 的实际返回结果，没有缺口。原因分类有两处不能再拆开：

- 没有单独的 `chunk_id_mismatch`。现有 `_reject_reason` 只判断该 `chunk_id` 是否出现在本批；不在本批就记为 `chunk_not_found`。标识写错和分块不存在是同一次判断。
- `other` 合并了两类已有拒绝：`evidence_status` 不是空字符串或 `verified_contract_text`（原代码 `status`），以及摘录为空白（原代码 `blank`）。这两类都导致 `_ground_risk` 拒绝，但现有函数没有把它们分成用户举例中的某一种位置错误。

聊天客户端内部的传输重试不在 `structure_retry_count` 里。该字段只记录原有的结构校验额外请求次数。

## 6. 尚未解决的问题

- 2026-12-16 数据提供合同那次审查的逐批日志已经丢失。这次改动只作用于之后新产生的审查结果，没有回填审批 `412c3d35-073c-48a1-bb1e-4c00d90b98ad`。
- 去重后的最终 `risks` 条数可以小于各批 `verified_risk_count` 之和。这是采纳结果，不是核验条数。
- 部分成功和关键词降级的页面文案仍只根据失败批数给出原有说明，不逐批展示诊断计数。诊断数据在保存的审查 JSON 和前端解析结果中。
- 没有重新审查该合同，没有创建审批，没有修改历史审批、模型配置、提示词或摘录标准，没有执行数据库迁移，没有提交或推送 Git。
