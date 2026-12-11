# Docker 隔离部署

本文对应 `deploy/docker-compose.stack.yml`。它启动一套与本机生产 Compose 项目分开的全栈：前端、Java、Python、PostgreSQL（pgvector）、Redis、MinIO。

架构边界以 [系统架构](../architecture/system-architecture.md) 为准：

| 进程 | 职责 |
| --- | --- |
| frontend | 页面。浏览器只访问这个入口 |
| backend-java | 登录、合同、文件、审批和审计。业务事实只写在 `business` schema |
| agent-python | 解析、向量、检索、知识问答和合同审查图。只接受 Java 的内部调用 |
| PostgreSQL | `business` 与 `agent` 两个 schema，`agent` 使用 pgvector |
| Redis | 票据和知识问答租约。AOF，`appendfsync everysec` |
| MinIO | 合同原文件 |

浏览器不调用 Python。前端 Nginx 把 `/api/` 和 `/actuator/` 转到 Compose 网络里的 `java:8080`。Java 用 `http://python:8000` 调用 Python。Python 不映射宿主机端口。

## 环境要求

- Windows 上的 Docker Desktop 已经启动。引擎未运行时先打开 Docker Desktop，不要对现有生产项目执行 `up`。
- 不要使用生产项目名 `enterprise-agent`。
- 不要使用端口 5432、6379、9000、9001。
- 不要执行 `docker compose down -v`，那会删除数据卷。

## 配置文件

复制示例后在本机填写。示例只有变量名和空占位，不要把真实口令写回仓库。

```powershell
cd D:\enterprise-agent\deploy
copy stack.env.example stack.env
```

`deploy/stack.env` 已在 `.gitignore` 中。至少填写：

- `POSTGRES_PORT`、`REDIS_PORT`、`MINIO_API_PORT`、`MINIO_CONSOLE_PORT`、`JAVA_PORT`、`FRONTEND_PORT`
- `POSTGRES_DB`、`POSTGRES_USER` 和各口令
- `MINIO_ROOT_USER`、`MINIO_ROOT_PASSWORD`、`MINIO_BUCKET`
- `JWT_SECRET`（至少 32 字节）、`AGENT_INTERNAL_TOKEN`
- `AGENT_INTERNAL_TOKEN_PREVIOUS` 和 `AGENT_INTERNAL_TOKEN_PREVIOUS_UNTIL` 只在轮换窗口填写，格式见 [内部 Token 轮换](internal-token-rotation.md)
- `SILICONFLOW_API_KEY`：只写在这份忽略文件里。留空时服务可以启动，向量和聊天调用会失败

`PYTHON_PORT` 不再被 Compose 读取。

下面的命令都在 `deploy` 目录执行，并且都带上项目名和这份环境文件：

```powershell
cd D:\enterprise-agent\deploy
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml <子命令>
```

Day119 验收使用的项目名是 `day119accept`。换一套环境时换项目名，数据卷会变成 `<项目名>_postgres-data`、`<项目名>_redis-data`、`<项目名>_minio-data`。

## 构建镜像

```powershell
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml build
```

镜像标签是 `enterprise-agent-java:day119`、`enterprise-agent-python:day119`、`enterprise-agent-frontend:day119`。Java 镜像由 `business-migrate` 的 build 产出，Python 镜像由 `agent-migrate` 的 build 产出。`java` 和 `python` 服务只有 `image`，没有自己的 `build`，所以 `docker compose build java` 不会构建任何镜像。前端构建把 `VITE_API_BASE_URL` 设为空，请求走同源。`frontend/.dockerignore` 排除 `.env` 和 `.env.*`。

## 启动基础设施

```powershell
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml up -d postgres redis minio
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml up --exit-code-from minio-init --abort-on-container-exit minio-init
```

首次启动时，PostgreSQL 用 `database/postgres/init/01-init.sh` 创建 `vector` 扩展、`business` 和 `agent` schema，以及 `business_migrator`、`business_app`、`agent_migrator`、`agent_app`。这些角色不是超级用户。初始化脚本不会执行业务表迁移。

Redis 口令由容器环境变量写入配置文件后再启动，不放在 `redis-server` 的进程参数里。`deploy/docker-compose.yml` 仍把口令写在命令行，那是另一份本地基础设施文件，这份隔离栈没有沿用。

## 独立迁移

应用进程没有 migrator 口令。迁移由一次性任务执行，成功后进程退出 0。

```powershell
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml up --exit-code-from business-migrate --abort-on-container-exit business-migrate
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml up --exit-code-from agent-migrate --abort-on-container-exit agent-migrate
```

- business 任务使用 profile `migrate` 和 `business_migrator`，日志出现“新执行 N 个版本”或“没有待执行的迁移”。
- agent 任务执行 `python -m app.persistence.migrate`，使用 `agent_migrator`。
- 这里的 agent `006`、`007` 是 `agent-python/migrations` 里的应用脚本，不是 `database/postgres/migrations/authorization/` 下的 006、007、009。不要执行授权迁移。

Java 正式进程使用 `business_app`，启动时只读 `business.flyway_schema_history`。Python 正式进程使用 `agent_app`，`APP_ENV=prod` 时只读 `agent.schema_migrations`。日志分别是“business schema 兼容，未执行迁移”和“agent schema 兼容，未执行迁移”。

## 启动应用和健康检查

```powershell
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml up -d python java frontend
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml ps
```

```powershell
docker exec day119accept-python-1 python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/v1/ready', timeout=5).read().decode())"
docker exec day119accept-java-1 curl -fsS http://127.0.0.1:8080/actuator/health
docker exec day119accept-frontend-1 wget -q -O - http://127.0.0.1/
```

浏览器打开 `http://127.0.0.1:<FRONTEND_PORT>/`。页面请求应只出现在这个端口，例如 `/api/auth/login` 和 `/api/v1/contracts`。

模型密钥：把测试凭证写入 `deploy/stack.env` 的 `SILICONFLOW_API_KEY`，然后只重建 Python 容器。

```powershell
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml up -d python
```

不要把密钥写进 Dockerfile、Compose 或提交到 Git。Python 日志不应出现完整的 `Authorization` 头。

## 停止、重启和持久化

```powershell
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml stop
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml start
```

重启 PostgreSQL、Redis、MinIO 后，合同、审批、checkpoint 和 MinIO 对象仍应能读到。Redis 使用 AOF，重启后已写入的键还在。已批准的任务不会因为进程重启再次执行。

`stop` 不删除卷。不要使用 `down -v`。

## 常见错误

| 现象 | 含义 |
| --- | --- |
| Java 日志“数据库未完成迁移” | business 迁移任务没有成功，正式进程不会自己补迁移 |
| Python 日志“数据库未完成迁移” | agent 迁移任务没有成功 |
| `/api/v1/ready` 里 `models.status` 为 `unavailable` | `SILICONFLOW_API_KEY` 为空。这不是容器网络故障 |
| 知识入库停在 `embed`，错误“向量生成失败” | 模型凭证缺失或外部模型拒绝了请求 |
| 批准返回 502，消息含“审批已保存，工作流恢复失败” | 审批决定已经提交。消息后半段是恢复失败的原因，不是审批没写上 |
| 其中“审批流程不存在” | 还没有调用 `POST /api/v1/approval-tasks/{id}/run` 启动审查图 |
| “Agent 服务不可用”或“Agent 服务超时” | Java 没连上 Python，或读取响应超时。决定不会因此再写一次 |
| “Agent 服务响应无法解析” | Python 返回了无法识别的事件流，不是把 `run_failed` 误记成解析错误 |
| 再次 `POST .../resume` | 图已经结束时只重放结果，不再次修改审批和合同 |

## 和生产环境隔离

| 项 | 生产本地栈 `deploy/docker-compose.yml` | 隔离验收栈 |
| --- | --- | --- |
| Compose 项目名 | `enterprise-agent` | 显式 `-p`，例如 `day119accept` |
| 数据卷 | `enterprise-agent_postgres-data` 等 | `<项目名>_postgres-data` 等 |
| 端口 | 可回落到 5432、6379、9000 | 必须另选，且不能是这组端口 |
| Python 宿主机端口 | 该文件不包含 Python | 不映射 |

不要把隔离栈的环境文件指到生产库，也不要在生产容器上执行本文的迁移命令。
