# 合同审查批次诊断统计真实模型回归

核验时间：2026-12-17 09:59（Asia/Shanghai）  
隔离环境：`day119accept`

## 结论

**失败（验收未执行）。**

现有业务规则不允许为这份合同再创建审查任务。继续执行就必须修改历史审批状态，或重跑历史审批。两种做法都会触碰已保存的审批结果，因此在发起模型调用之前停止。没有真实模型输出，不能把此前的 Mock 测试写成通过，也不能把统计持久化判为已被证伪。

## 1. 环境和服务版本

六个服务均为健康，容器与 2026-12-17 09:52 部署记录一致：

| 服务 | 容器 | 状态 |
| --- | --- | --- |
| Python | `fa63d2772fb3` | healthy |
| 前端 | `ce22a1bf4955` | healthy |
| Java | `791bfa16c3f0` | healthy |
| PostgreSQL | `7f1d1e8f1350` | healthy |
| Redis | `5fb642abfdfa` | healthy |
| MinIO | `c54192bfcd5e` | healthy |

Python 容器内 `model_review.py` 的 SHA-256 为 `4b2b4870d336ad241c423d92afa2e1de327f62d24b4bc909bd56b9561deee03e`，与已部署版本一致。`CONTRACT_REVIEW_MODEL_ENABLED=true`。就绪检查为 `ready`，Postgres 与 Redis 为 `ok`，模型状态为 `configured`。密钥和基址均已配置，没有读取或输出其内容。没有修改模型、提示词、温度、超时或重试配置。

## 2. 合同与历史审批

只读查询 `day119_accept`：

| 项 | 值 |
| --- | --- |
| 合同 | `4ab00dbd-0402-48f3-8099-8d88698a7e03`，标题为数据提供合同（GF-2025-2615） |
| 合同状态 | `pending_review` |
| 文件 | `93830b99-8311-49af-9c9f-cbb27eae7b7e` |
| 版本 | `6d6d137d-81ae-495f-babe-fde3653c6dc4`，`V1` |
| 历史审批 | `412c3d35-073c-48a1-bb1e-4c00d90b98ad` |
| 审批状态 | `pending`，决策为空，版本号 0 |
| 已保存结果 | `method=keyword_fallback`，`modelReviewStatus=failed`，`modelBatchSummary={"total":2,"failed":0,"succeeded":2}`，没有 `batches`，没有 `risks` |

该合同只有这一条审批。唯一索引 `approval_task_one_pending` 保证同一租户、同一合同同时只能有一条 `pending` 审批。

## 3. 为什么不能创建新任务

正式入口 `POST /api/v1/contracts/{contractId}/reviews` 调用 `createBound`。这里只接受合同状态 `draft` 或 `rejected`。当前状态是 `pending_review`，会返回“合同当前不能提交审批”。即便绕过状态判断，插入第二条 `pending` 审批也会被唯一索引拒绝。

要腾出新任务，必须先批准或驳回 `412c3d35-073c-48a1-bb1e-4c00d90b98ad`，合同才会离开 `pending_review`。那会修改历史审批状态，本次禁止这样做。

对这条历史审批再次执行，也不会形成一次新的模型审查。2026-12-16 的检查点已经停在人工审批，再次运行只会重放该检查点；已有 `review_result` 也不会被新的审查 JSON 覆盖。因此没有对它发起运行。

没有经过 Java 发起新审查。没有新的审批 ID。真实模型调用没有开始，调用次数为 0。

## 4. 批次统计

没有新的审查结果，所以没有可核对的 `modelBatchSummary.batches`。不能判断这次模型输出是空风险、摘录被拒、部分通过，还是某一批解析失败。问题没有发生在模型输出、摘录核验、结果汇总或持久化环节，因为这些环节都没有运行。

历史结果仍是旧结构，只有 `total`、`succeeded`、`failed`。这是部署前留下的数据，不是这次回归的输出，也没有被改写。

## 5. 页面一致性

没有新结果，因此没有做数据库结果与页面展示的对照。没有登录，也没有打开该审批页面。

## 6. 本次没有执行的事项

- 没有修改 Python、Java、前端源码。
- 没有修改模型配置、提示词、温度、超时或重试。
- 没有放宽摘录核验。
- 没有数据库迁移，没有重建容器，没有重启服务，没有删除或重置数据卷。
- 没有覆盖历史审批结果，没有修改审批状态。
- 没有提交或推送 Git。
- 没有输出密钥、Token 或合同正文。
- 没有发起真实模型调用，也没有第二次调用。
