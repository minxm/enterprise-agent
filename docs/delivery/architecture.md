# 技术架构说明

本文描述仓库里已经运行过的结构。早期基线 [系统架构](../architecture/system-architecture.md) 里“代码仍是占位、不提交 Compose”的说法不再有效。

## 调用关系

```mermaid
flowchart LR
  browser[浏览器]
  frontend[frontend Nginx]
  java[Java Spring Boot]
  python[Python FastAPI]
  pg[(PostgreSQL business 和 agent)]
  redis[(Redis)]
  minio[(MinIO)]

  browser --> frontend
  frontend -->|/api 和 /actuator| java
  java -->|/internal/v1 加内部令牌| python
  python -->|票据回调| java
  java --> pg
  java --> redis
  java --> minio
  python --> pg
  python --> redis
```

浏览器不访问 Python，也不访问 MinIO。前端镜像里的 Nginx 只配置了 `java:8080`。Python 在隔离 Compose 里没有宿主机端口。直接调用内部接口且不带 `X-Agent-Token` 时返回 401。

## 业务层和 Agent Runtime

Java 是合同状态、审批决定和审计的唯一写入方。`ApprovalService.decide` 在同一事务里更新审批、把合同从 `pending_review` 改为 `approved` 或 `rejected`，并写审计。事务提交之后，控制器才调用 Python `resume`。

Python 的合同审查图不根据恢复请求正文决定通过或驳回。`human_gate` 读取 Java 已经保存的快照。快照仍是 pending 时图继续等待。快照缺失、租户不一致或文件对不上时，走拒绝分支，不把业务状态改回去。

因此可能出现一种已记录的中间状态：审批已经提交，工作流还没恢复。接口这时返回 502，响应体里带着已保存的审批，不能把它看成审批失败，也不能看成工作流已经完成。

## 两个 schema

| Schema | 所有者 | 内容 |
| --- | --- | --- |
| `business` | Java，Flyway | 租户、用户、角色、权限、合同、版本、文件元数据、审批、审计 |
| `agent` | Python 迁移 | 知识文档和分块、向量列、LangGraph checkpoint、记忆相关表 |

两边只用 UUID 互相引用，不建跨 schema 外键。初始化脚本创建扩展和角色，不负责业务表迁移。

## RAG 数据流

1. 浏览器把文件交给 Java。
2. Java 计算 SHA256，把对象写入 MinIO，并在 `business.stored_file` 记录状态。
3. 文件关联合同并生成版本。
4. Java 通知 Python 入库。
5. Python 用一次性票据向 Java 取文件字节，然后解析、分块。
6. 文档和 chunk 写入 `agent`。同一 `tenant_id + file_id` 且校验和不变时复用，不新增文档。
7. Embedding 成功后写入 `vector(1024)`。失败则作业停在 `embed`，状态是 `failed`，错误是“向量生成失败”。
8. 问答从 Java 的 SSE 接口进入 Python。检索使用当前租户的向量。没有密钥时在 `knowledge_qa` 节点失败，错误码 `rag_failed`，不生成回答。

合同审查不把 RAG 召回当作合同原文。它按当前文件读取已经入库的 chunk，再做关键词或模型审查。知识状态不是 `ready` 时，Java 拒绝发起审查，返回 409“知识入库尚未完成”。

## 工作流和 Checkpointer

合同审查图编译时必须带 checkpointer。线程键是 `kq:{tenant}:{thread}`，表在 `agent.checkpoints`、`agent.checkpoint_blobs` 和 `agent.checkpoint_writes`。

图已经结束后再次 `resume`，只重放 `run_resumed`、`approval_completed` 和 `run_completed`，`applied` 不再增加，审批审计和合同状态也不再变化。

没有先 `run` 就批准时，数据库里没有这张图的 checkpoint。Python 返回 `run_failed`“审批流程不存在”。Java 保留已提交的审批，并返回 502。

知识问答使用同一套 checkpoint 表保存会话运行。Day121 在 Python 重启后仍能读到该会话的历史消息。这证明的是运行历史还在，不是模型回答已经成功。

## Redis 锁和 PostgreSQL fence

知识问答和合同审查在进入图之前获取线程锁。Checkpoint 写入使用 fenced saver：同一次运行持有的 fence 必须和数据库里的当前 fence 一致，过期执行不能覆盖较新的写入。fence 校验和 checkpoint 写入在同一个数据库事务里。

Redis 在隔离栈里开启 AOF，`appendfsync everysec`。口令由环境变量写入配置文件后再启动 `redis-server`，不放在进程参数里。`deploy/docker-compose.yml` 仍把口令放在 `--requirepass` 参数上，那份文件不是隔离验收栈。

## 人工审批和恢复

```mermaid
sequenceDiagram
  participant User as 审批人
  participant Java as Java
  participant Py as Python
  User->>Java: POST /run
  Java->>Py: start
  Py-->>Java: approval_required
  User->>Java: POST /approve 或 /reject
  Java->>Java: 提交决定、合同状态和审计
  Java->>Py: resume
  alt 图继续完成
    Py-->>Java: run_completed
    Java-->>User: 200 和审批视图
  else 恢复失败
    Py-->>Java: 错误或超时
    Java-->>User: 502，视图仍是已提交的决定
  end
```

正常演示必须先成功启动工作流。502 只用来说明异常边界。

## RLS 和权限

请求进入业务事务后设置当前租户。RLS 限制行可见性。权限码再决定能不能执行动作，例如 `contract:read`、`contract:submit`、`approval:decide`。

两个检查的对外结果不同：跨租户是 404，同租户缺权限是 403。文件详情、列表、下载和删除在确认属于当前租户之后还要有 `contract:read`。

## 文件和 MinIO

MinIO 保存原件。数据库保存桶、对象键、媒体类型、大小、SHA256 和状态。页面上的“已保存”只表示 Java 已经写入存储，不表示解析、分块或向量已经完成。

## 迁移和应用进程

| 进程 | 数据库角色 | 行为 |
| --- | --- | --- |
| `business-migrate` | `business_migrator` | 执行后退出。profile 是 `migrate` |
| `agent-migrate` | `agent_migrator` | `python -m app.persistence.migrate`，执行后退出 |
| `java` | `business_app` | 只读迁移历史。日志是“business schema 兼容，未执行迁移” |
| `python` | `agent_app` | `APP_ENV=prod` 时只检查版本。日志是“agent schema 兼容，未执行迁移” |

`agent` 迁移脚本里的 006、007 是应用迁移，不是 `database/postgres/migrations/authorization/` 下的 006、007、009。后者没有执行。

应用进程没有 migrator 口令。Python 应用环境里可以有角色名 `AGENT_MIGRATOR_USER`，没有对应口令。
