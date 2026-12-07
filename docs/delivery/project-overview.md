# 项目总览

Enterprise Agent 的第一阶段做一件事：让企业在自己的租户里登记合同、保存原件、发起人工审批，并由 Agent 运行时处理文档和审查工作流。业务结论只由 Java 写入。模型没有通过隔离部署后的真实验收，不能把它说成已经上线的能力。

## 背景和要解决的问题

合同审批如果只靠页面和数据库，审核人看不到原文证据，Agent 如果直接改合同状态，又无法追责。这个系统把两件事分开：

- 合同、文件、审批和审计是业务事实，由 Java 在一个事务里提交。
- 解析、检索、审查图和模型调用是 Agent 运行时，由 Python 执行，不能改业务事实。

## 目标用户

- 租户管理员和合同经办人：建合同、上传原件、发起审查。
- 审批人：查看待办，批准或驳回，并留下原因和审计。
- 只读或无权限用户：不能读取合同，也不能做审批决定。

演示和验收使用隔离测试租户，不使用生产数据和真实用户隐私。

## 核心业务场景

1. 登录后创建合同，查看列表和详情，给合同建立版本。
2. 上传 PDF。文件进入 MinIO，数据库记录状态和 SHA256。
3. 触发知识入库。解析和分块可以完成；没有模型凭证时停在向量生成，不能称为入库成功。
4. 有凭证时，知识问答和合同审查才继续。没有凭证时，问答返回明确错误，审查停留在“知识入库尚未完成”。
5. 先启动审批工作流，再批准或驳回。重复恢复不重复改合同。工作流没启动就批准时，决定会保存，接口返回 502，这是异常边界，不是正常成功。

## 技术栈

| 层 | 选型 |
| --- | --- |
| 前端 | React 19、TypeScript、Vite 6、Ant Design、React Router |
| 业务后端 | Java 25、Spring Boot、Spring Security、JWT、Spring JDBC |
| Agent | Python、FastAPI、LangGraph、LangGraph Postgres checkpointer |
| 数据 | PostgreSQL 16 + pgvector 0.8.7，`business` 与 `agent` 两个 schema |
| 其他 | Redis 7.4、MinIO、Docker Compose |

访问令牌放在浏览器 `sessionStorage`，键名是 `enterprise-agent.access-token`。前端路由只判断有没有令牌。真正的拒绝由 Java 返回 401 或 403。

## 系统架构

浏览器只打开前端。前端 Nginx 把 `/api/` 和 `/actuator/` 转到 Compose 网络里的 `java:8080`。Java 再用 `http://python:8000` 调用 Python 的 `/internal/v1`，并带上静态内部令牌。Python 不映射宿主机端口。

Java 持有业务事实。Python 需要合同时回调 Java，不写 `business` schema。

## Java 和 Python 的职责

| Java | Python |
| --- | --- |
| 登录、JWT、权限、租户上下文 | 文档解析、分块、Embedding、检索 |
| 合同、版本、文件元数据和 MinIO 读写 | 知识问答图、合同审查图 |
| 审批决定、合同状态、审计 | LangGraph checkpoint、短期运行状态 |
| 签发一次性内部票据 | 校验票据，读取 Java 已保存的审批快照 |

审批决定先在 Java 提交，然后再恢复 Python 工作流。恢复失败不会把已经提交的决定改回未审批。

## 多租户和权限

共享一个库，用 `tenant_id` 和 PostgreSQL RLS 隔离行。应用角色不是超级用户。

- 未登录：401。
- 同租户没有相应权限：403。例如没有 `contract:read` 不能读合同，没有 `approval:decide` 不能批准。
- 其他租户访问本租户资源：404。不返回“你没有权限看别人的数据”这种存在性提示。

Day118 补上了文件元数据的 `contract:read` 检查。跨租户仍然先表现为 404。

## RAG 和 LangGraph

知识入库顺序是取文件、解析、分块、写入 document 和 chunk、再写 1024 维向量。同一文件、同一校验和再次触发时复用已有文档，不另插一套 chunk。

问答图在检索后才调用聊天模型。合同审查图是：

`START → draft_review → human_gate → finish_approved | finish_rejected | finish_refused → END`

`human_gate` 在审批仍为 pending 时中断。恢复时再读 Java 的快照，不信任恢复请求里自带的决定。有文件且打开模型开关时，审查结果必须对上当前合同的已入库文本；对不上就拒绝进入人工门。模型失败可以降级到关键词审查，页面必须标成降级，不能显示成已核实的模型风险。

## 审批和人工介入

风险高低都不自动通过合同。人工批准或驳回是业务动作。驳回必须写原因。重复批准返回 409“审批任务已被处理”，不会再写一条决定审计。

正常顺序是先 `POST /api/v1/approval-tasks/{id}/run`，看到 `approval_required`，再批准或驳回。

## Memory 和 checkpoint

- Checkpoint 在 `agent.checkpoints` 和 `agent.checkpoint_writes`，只保存这一次图运行的状态。写入带有 PostgreSQL fence，避免过期执行覆盖新的运行。
- 长期 Memory 是另一类可复用记录，不能代替合同或审批。当前 Compose 配置是 `legacy`。授权迁移目录下的 006、007、009 没有执行，`grant` 模式没有作为第一阶段的验收范围。

## Docker 部署

隔离栈文件是 `deploy/docker-compose.stack.yml`。启动时必须显式指定项目名，例如 `-p day119accept`，并使用被 Git 忽略的 `deploy/stack.env`。不要使用项目名 `enterprise-agent`，那是另一套本地基础设施和数据卷。

Business 迁移和 Agent 迁移是两个一次性任务。Java 使用 `business_app`，Python 使用 `agent_app`。它们启动时只检查 schema 版本，不自己跑迁移，也没有 migrator 口令。

操作步骤见 [Docker 隔离部署](../operations/docker-deployment.md)。

## 已完成和未验收

已在隔离环境用真实请求验收的，包括登录、合同、文件、MinIO、权限、租户隔离、审批审计，以及工作流启动、恢复失败、重试和重复恢复。Docker 全栈的健康检查、独立迁移、schema 检查和重启后的数据保留也已验收。

尚未在 Day119 这套 Compose 环境验收的，是真实 Embedding、pgvector 向量写入、完整知识问答和带证据的模型审查。更早的进程级隔离环境里有过这些调用，只能作为历史能力证据，不能写成这套部署已经通过。

细节见 [最终验收](./final-acceptance.md)。
