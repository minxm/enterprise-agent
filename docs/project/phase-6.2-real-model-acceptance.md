# Phase 6.2：真实模型业务链路验收

验收日：2026-12-09。环境只使用隔离项目 `day119accept`。没有读取或打印 `.env`、`stack.env`，没有改配置、代码、镜像，没有迁移，没有重启容器，没有写入业务数据。

结论先说：Embedding 客户端对真实模型的一次调用已经成功，维度与库定义一致。合同审查、知识问答、SSE 和审批没有走业务接口，不能记为通过。阻塞原因是业务登录口令只在被禁止读取的 `deploy/stack.env` 中，运行中的 Java 容器没有演示用户口令变量。

## 1. 环境和服务

| 项 | 观察值 |
| --- | --- |
| Compose 项目 | `day119accept` |
| 数据库 | `day119_accept`。只读查询确认了库名。Flyway 成功版本仍是 1–8 |
| Java | `day119accept-java-1`，镜像 `sha256:8cca6cb11f9f156be26ef238ff55af6509c5c856ab1c20465867a298c9152637`，启动于 `2026-12-09T06:11:28Z`，状态 running |
| Python | `day119accept-python-1`，镜像 `sha256:962219872261935586ce55d6b9312d4f9d4476879264d40947c106de4e0d9e06`，启动于 `2026-12-09T06:30:46Z`，状态 running |
| 前端 | `day119accept-frontend-1`，镜像 `sha256:85bd232428c65daff9ccf9d6e227cb09e0ceed5d683dd7639ff7eaf8a82e54c7`，启动于 `2026-12-09T02:33:37Z` |
| Python 就绪 | `GET /api/v1/ready` 返回 `status=ready`，postgres、redis、checkpointer、memory 均为 `ok`，`models.status=configured` |
| 凭据 | 进程环境中 `SILICONFLOW_API_KEY` 非空。没有输出密钥内容 |

未连接 `enterprise`、`day119_memory_grant_accept`、`phase54_jwt_v9`。

## 2. 代码中的调用链

这些是源码路径，不是本次业务验收通过的证据。

| 链路 | 路径 |
| --- | --- |
| Embedding | `EmbeddingClient.from_settings`，请求 `{SILICONFLOW_BASE_URL}/embeddings`。模型被代码固定为 `Qwen/Qwen3-Embedding-0.6B`，维度固定为 1024。空密钥抛出 `EmbeddingConfigurationError` |
| 入库 | Java 知识入库接口调用 Python。Python `pipeline` 解析、分块后调用同一个 Embedding 客户端，写入 `agent.knowledge_chunk.embedding` |
| 知识问答 | `knowledge_qa/runtime.py` 创建 `EmbeddingClient`。检索后由聊天客户端生成。策略可以是 `vector`、`hybrid` 或 `hybrid_rerank`。Reranker 模型名是 `Qwen/Qwen3-Reranker-0.6B`。结果经 Java SSE 转到浏览器 |
| 合同审查 | `CONTRACT_REVIEW_MODEL_ENABLED=true`。`model_review.py` 调用 `chat.complete`。审查结论要由 Java 保存；批准或驳回是后续的审批接口 |
| 聊天模型 | `ChatClient.from_settings`，默认模型 `Qwen/Qwen2.5-7B-Instruct`。错误类型不包含密钥 |

客户端不是 Mock。Mock 只出现在测试里的 `httpx.MockTransport`。

## 3. 本次实际发出的模型请求

在 `day119accept-python-1` 内用已加载的 `Settings` 调用生产客户端。没有把密钥写进命令，也没有把向量或回答正文写入报告。

| 调用 | 模型 | 结果 |
| --- | --- | --- |
| `EmbeddingClient.embed`，一条短文本 | `Qwen/Qwen3-Embedding-0.6B` | 返回 1 个向量，长度 1024 |
| `ChatClient.complete`，要求只回复一个词 | `Qwen/Qwen2.5-7B-Instruct` | 返回非空文本，长度 2。正文未记录 |

这两次调用没有插入数据库。调用之后只读计数仍是原来的文档和向量行数。

Reranker 没有单独发请求。

## 4. 数据库里已有的数据

只读，库为 `day119_accept`。

| 对象 | 数量或形状 |
| --- | --- |
| 租户 | `day119`、`day120x`、`day121`、`day121x`，状态都是 `active` |
| 合同 | 24 |
| 审批任务 | 15 |
| `agent.knowledge_document` | 7。表约束要求状态为 `ready` |
| `agent.knowledge_chunk` | 7 |
| 已写入向量的分块 | 3，`embedding_model` 都是 `Qwen/Qwen3-Embedding-0.6B` |
| 列类型 | `embedding` 的 `atttypmod` 为 1024，与 `migrations/002_chunk_embedding.sql` 中的 `vector(1024)` 一致 |

因此隔离库里已经有测试合同和一部分知识向量。缺的不是文档本身。本次没有用它们发起新的审查或问答，所以不能证明这些旧行是本次模型调用产生的。

## 5. 业务链路为何没有执行

演示口令按 `docs/operations/demo-walkthrough.md` 放在 `deploy/stack.env`。本任务禁止读取该文件。Java 容器环境里有数据库和 JWT 相关变量，没有演示用户的登录口令变量。

没有登录口令，就不能通过前端或 Java API 上传文件、发起审查、批准或打开知识问答 SSE。不能改用 Mock，也不能自己写入用户或口令。

所以下面几项是**阻塞**，不是失败，也不是通过：

- 通过业务 API 的知识入库。
- 合同审查的模型结果保存。
- 审批状态变化。
- 知识问答的检索、引用和拒答。
- SSE 正常结束。

要解除阻塞，需要由已经持有隔离环境登录口令的人发起请求，且全程不把口令或 Token 写入日志和报告。不需要改代码或改模型配置。

## 6. 失败场景

没有对运行中的模型客户端注入故障。那样会改共享配置或影响正在使用的进程，本任务不允许。

现有自动化里，不可用、超时、HTTP 500 和错误响应主要用 `httpx.MockTransport` 或伪造的 `EmbeddingAPIError`。见 `test_embeddings.py`、`test_retrieval.py`、`test_vectorization.py`、`test_runtime_budget.py`、`test_knowledge_pipeline.py`。这些是 **Mock 验证**，不能算真实故障降级通过。

代码上，空密钥会在发请求前失败；超时和连接失败变成 `EmbeddingAPIError` 或 `ChatAPIError`，消息为「请求超时」或「连接失败」。这次没有在真实网络上制造这些情况，所以没有真实故障证据。

历史对照：Day121 在没有密钥时，问答 SSE 以 `EmbeddingConfigurationError` 结束，审查返回 409。那是「未配置」的真实行为，不是本次「已配置但上游失败」的证据。

## 7. 结果清单

| 验收项 | 结果 | 依据 |
| --- | --- | --- |
| Embedding 真实请求与维度 | 通过 | 生产 `EmbeddingClient` 返回 1024 维，与列定义和已有 3 行向量的模型名一致 |
| Embedding 业务入库 | 阻塞 | 未通过 API 写入新文档 |
| 合同审查 | 阻塞 | 未登录，没有新的审查结果 |
| 审批 | 未执行 | 审查没有发起，无法继续批准或驳回 |
| 知识问答 | 阻塞 | 库内有文档，但没有发起问答 |
| SSE | 未执行 | 没有打开流 |
| 真实模型故障降级 | 未执行 | 只有 Mock 单测和更早的「无密钥」记录 |
| Reranker 真实调用 | 未执行 | 没有单独请求 |

## 8. 本次未验证

- 新文件从上传到 `ready` 且向量落库的完整入库。
- 审查文本是否被解析成结构化风险，以及 Java 是否保存该结果。
- 回答中的引用是否属于当前租户的分块。
- 无资料时的拒答。库里已有 7 份文档，不能把「没跑」说成拒答通过。
- SSE 结束事件。
- 上游 429、500、超时的真实降级。
- `enterprise` 生产库的模型配置。按边界没有查看。

## 9. 对第一阶段的影响

真实模型的供应商和维度配置在隔离 Python 进程里是可用的。这只证明客户端能打到 `Qwen/Qwen3-Embedding-0.6B` 和 `Qwen/Qwen2.5-7B-Instruct`。

第一阶段仍不能把「知识入库、问答、带证据审查」记为通过。业务闭环缺一次带登录的真实请求。JWT 正式发布也仍未执行，与本项无关。

没有发现必须改代码才能解释的故障。当前阻塞是验收授权，不是缺陷修复。

## 10. 下一步

1. 由持有隔离登录口令的人，在 `day119accept` 上用新的测试文件走一遍入库、问答和审查，只记录状态码、模型名和数据库行数。
2. 不要为了这一步读取并粘贴 `stack.env`。
3. 不要在同一次操作里发布 JWT 或切换生产库。
4. 真实超时和 5xx 降级另开任务，并且不能改正在服务的共享客户端配置。
