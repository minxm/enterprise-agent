# V1.0 收尾：TXT 真实模型审查结果与原文引用核验

核验时间：2026-12-18

本次只读核验 `day119_accept`。使用数据库角色 `day119_admin` 打开只读事务，没有设置租户上下文，没有 INSERT、UPDATE、DELETE 或 DDL。没有调用模型，没有创建任务，没有重启服务，没有改代码或审查结果。

没有输出 API Key、Token、密码或合同全文。

## 1. 定位

按文件名 `TXT合同审查验收样本.txt` 关联合同、知识文档和审批任务。验收库里只有这一份 TXT，因此没有并列候选项。

这次实际执行的文件不是仓库里的 `docs/project/test-data/txt-contract-acceptance.txt`。那份样本的合同编号是 `QL-FW-2026-014`，没有入库。两份文件不能混用。实际执行文件已按原始字节归档，见第 5 节。

| 关联 | 结果 |
| --- | --- |
| 文件 | `TXT合同审查验收样本.txt`，扩展名 `txt`，状态 `ready`，创建于 2026-12-17 13:49（Asia/Shanghai） |
| 合同 | 标题 `TXT合同审查验收样本`，状态 `pending_review`。文件通过 `business.contract_file` 连到该合同 |
| 知识文档 | `file_type=txt`，`source_encoding=utf-8`，状态 `ready`，`total_chunks=3`。文档名与文件名相同，`file_id` 与该文件相同 |
| 审查任务 | 审批 `b3eaa258-a328-4e2e-a43d-2988031b8bb8`，状态 `pending`，创建于 2026-12-17 13:58（Asia/Shanghai）。`file_id`、`contract_id`、`version_id` 都与 `review_result` 中的对应字段一致 |
| chunk | 该文档下 3 条 `knowledge_chunk` |

审查结果里的 `documentId` 就是这份 TXT 知识文档。

## 2. 真实模型调用

保存结果：

| 字段 | 值 |
| --- | --- |
| `method` | `model_structured` |
| `modelReviewStatus` | `complete` |
| 风险条数 | 1 |
| `modelBatchSummary.total` | 1 |
| `modelBatchSummary.succeeded` | 1 |
| `modelBatchSummary.failed` | 0 |

唯一批次：

| 项 | 值 |
| --- | --- |
| `batch_index` | 1 |
| `status` | `success` |
| `parsed_risk_count` | 1 |
| `verified_risk_count` | 1 |
| `rejected_risk_count` | 0 |
| `structure_retry_count` | 0 |
| `reject_reasons` | `chunk_not_found`、`chunk_index_mismatch`、`excerpt_not_contiguous`、`other` 都是 0 |

`method` 不是 `keyword_fallback`。`findings` 有两条：一条 `ingested_text`，一条 `model_risk`。没有关键词降级结果。

这不是根据 `CONTRACT_REVIEW_MODEL_ENABLED` 推断的。`model_structured` 且 `complete`、批次成功、已核实风险为 1，是审查结果里写下的字段。按当前实现，这些字段来自模型路径的 `_envelope`，关键词降级会写成 `keyword_fallback`。

当前 Python 容器日志里没有「合同模型审查最终」或「合同模型批次」。容器 `day119accept-python-1` 于 2026-12-18 14:04（Asia/Shanghai）启动，重启次数为 3。审查发生在 2026-12-17 13:58。那次进程的日志已经不在当前容器里，所以不能再用日志复核当时的 HTTP 调用。

## 3. 风险引用

只核验了这一条风险。连续子串使用 PostgreSQL `strpos(chunk.content, original_text) > 0`，没有做模糊匹配，也没有在全合同里搜索。

摘录共 46 个字符，这里只保留首尾：`本合同未明确约定…项责任。`

| 项 | 结果 |
| --- | --- |
| 风险名称 | 类别「责任」。`clause_name` 为空 |
| 风险等级 | `medium` |
| `evidence_status` | `verified_contract_text` |
| chunk_id | 匹配。知识块存在，标识前缀 `71d003e8` |
| chunk_index | 匹配。引用和库中都是 2 |
| 是否属于本次合同 | 是。该块的文档 `file_id`、租户与审批任务一致，文档类型为 `txt`，文档标识与审查结果的 `documentId` 一致。风险行上的 `contractId`、`fileId` 也与任务一致 |
| 原文摘录是否连续存在 | 是。46 个字符是该块 790 个字符正文中的连续子串 |
| 最终核验 | 通过 |

没有第二条风险。因此不存在指向其他 chunk 的风险行。

## 4. 实际执行文件与仓库样本

2026-12-18 从 MinIO 重新读取了原始对象，没有删除对象，也没有改数据库。

| 项 | 实际执行文件 | 仓库原有测试样本 |
| --- | --- | --- |
| 身份 | 验收环境中上传并完成审查的文件 | 仓库里另写的一份合同，未入库 |
| 对象位置 | 桶 `day119-accept`，对象键 `9ecbe62f-af73-4ead-a7c5-ce0f3c192cd6/files/2026/12/11f4efbf-b0b2-4771-852d-706c31e13960.txt` | `docs/project/test-data/txt-contract-acceptance.txt` |
| 文件名 | `TXT合同审查验收样本.txt` | `txt-contract-acceptance.txt` |
| 合同编号 | `TXT-ACCEPT-2026-001` | `QL-FW-2026-014` |
| 编码 | UTF-8，无 BOM | UTF-8，无 BOM |
| SHA-256 | `366c5f4433dd2fc73ed1fad3b714ac4a6c24ecc591cfeef92f82b07596d4ddf8` | `86fa9899a54594a2eec6936c741c9735c78cc567cc7a59d5464a39fab606f13b` |
| 归档 | `docs/project/test-data/txt-contract-acceptance-executed.txt` | 原路径保留，没有覆盖 |

MinIO 对象、数据库 `checksum_sha256` 和归档文件的 SHA-256 都是 `366c5f4433dd2fc73ed1fad3b714ac4a6c24ecc591cfeef92f82b07596d4ddf8`，长度都是 4947 字节。归档文件仍是 UTF-8、无 BOM，并含合同编号 `TXT-ACCEPT-2026-001`，不含 `QL-FW-2026-014`。

## 5. 验收结论

1. TXT 文件入库：通过。文件为 `txt` 且 `ready`，知识文档为 `txt` / `utf-8` / `ready`，3 个 chunk。
2. 真实模型调用：通过。依据是保存的 `model_structured`、`complete` 和成功批次，不是环境变量开关。当前容器日志无法复核当时的 HTTP 调用。
3. 模型结构化结果：完整。
4. 风险引用核验：通过 1 条，失败 0 条。
5. 跨合同引用检查：通过。该风险的 chunk 属于这一份 TXT 文档，标识与审查结果一致。
6. 是否具备完成 TXT V1.0 验收的条件：这次审查的入库、完整模型结果和原文引用已经通过。实际执行文件已单独归档，仓库原有的 `QL-FW-2026-014` 样本保持不动，两者不是同一份文件。当时的模型 HTTP 日志仍然不能复核。向量检索和租户隔离的证据在 `docs/project/phase-v1-txt-retrieval-isolation-verification.md`，不在本节重复。

没有发现需要改代码或改数据的失败项。
