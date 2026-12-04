# Knowledge QA 运行时总时限与停机等待

本文只覆盖 Knowledge QA 的单次请求时限，以及应用内部停机等待。部署平台的停止宽限没有验证，见最后一节。

## 单次请求总时限

一次问答在一个 LangGraph 节点里顺序执行：一次查询 Embedding，可选的一次 Rerank，一次 Chat。每次模型调用有自己的墙钟（含重试和退避），SQL 有自己的预算。两者都不限制整个请求，所以请求带一个总时限：

```
graph_wall = Embedding + Rerank（仅 RERANKER_ENABLED=true）+ Chat + POSTGRES_REQUEST_BUDGET_MS + 10 秒
```

10 秒是等待余量，覆盖连接池取连接、Checkpoint 锁和 Redis 租约调用，这些既不是 HTTP 也不是 SQL。

总时限从请求开始创建，不暂停，并随请求对象传到 LangGraph 节点线程和 Checkpoint 写入线程。过期后：

- 不再发起模型请求，不再开始 SQL，不再取连接池连接，不再等待 Checkpoint 锁。
- 正在进行的模型调用由监视线程关闭它自己的 HTTP 客户端，正在进行的语句由 `statement_timeout` 结束。
- 事件码为 `runtime_deadline_exceeded`。

每次模型调用使用自己的 HTTP 客户端，调用结束就关闭。监视线程关闭的只是这一次调用的客户端，不会影响其他请求。

## 停机等待

```
所需等待 = max(JAVA_TIMEOUT_SECONDS, graph_wall + 15 秒清理)
```

15 秒覆盖过期后正在进行的调用返回，以及租约释放。Redis 客户端关闭了 redis-py 的默认重试（默认会重试 10 次，一次不可达的命令约 25 秒），一次 Redis 命令最多约 4 秒。

Ticket 兑换线程和 SSE 线程在同一个请求里先后运行，不会同时存在，所以取较大值，不相加。不同请求会同时存在，每个请求有自己的总时限。

`KNOWLEDGE_QA_WORKER_JOIN_SECONDS` 不设置时使用计算值（向上取整）。设置了就必须不小于计算值，且不大于 240。不会静默裁剪。

启动时拒绝以下配置，应用不会启动：

- `graph_wall` 超过 180 秒（等于 SSE 流上限）。
- 显式的停机等待小于所需等待。
- 停机等待不是数字、不大于 0，或大于 240。

| 配置 | graph_wall | 所需等待 |
| --- | --- | --- |
| 默认（Embedding 30，Chat 60，SQL 10，不启用 Rerank） | 110 秒 | 125 秒 |
| 默认并启用 Rerank 30 | 140 秒 | 155 秒 |
| 最大合法（45 + 30 + 65 + 30 + 10） | 180 秒 | 195 秒 |

旧的固定值 130 秒小于“默认并启用 Rerank”所需的 155 秒，也小于最大合法配置所需的 195 秒。

## 停机阶段顺序

阶段是顺序的，不是重叠的：

1. Uvicorn 优雅停机，时长为 `--timeout-graceful-shutdown`。
2. lifespan：请求停机排空，等待工作线程，最多“所需等待”。
3. 工作线程归零后，依次关闭 Redis、Checkpoint 连接池、业务连接池，估计不超过 15 秒。

应用内部最坏情况：`优雅停机 + 所需等待 + 15 秒`。

## 部署平台的最小停止宽限要求

```
平台停止宽限 >= 优雅停机秒数 + 所需等待 + 15 秒 + 安全余量
```

仓库没有应用的 Dockerfile 或 Compose 服务，也没有 `stop_grace_period`、`terminationGracePeriodSeconds` 或 Uvicorn 的 `--timeout-graceful-shutdown`，所以平台宽限**未验证**。

按优雅停机 5 秒、余量 10 秒估算，最小要求如下。这是要求，不是已验证的现状：

| 配置 | 最小停止宽限 |
| --- | --- |
| 默认 | 155 秒 |
| 默认并启用 Rerank | 185 秒 |
| 最大合法 | 225 秒 |

部署必须显式设置 `--timeout-graceful-shutdown`。不设置时 Uvicorn 会无限等待连接。
