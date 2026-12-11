# Phase 6.2.8-R2：关机后的 Docker 环境恢复与数据库只读复核

复核日：2026-12-10。没有运行 `AcceptanceAccountApplication`，没有创建租户或用户，没有执行 `INSERT`、`UPDATE`、`DELETE`，没有执行 Flyway，没有修改 Docker Compose 或环境配置，没有读取 `deploy/stack.env`，没有删除容器、镜像或数据卷。

结论：**允许进入人工账号初始化阶段。** Docker Engine、现有 PostgreSQL 容器和数据卷、`127.0.0.1:55721`、`day119_accept` 以及租户重复检查均已通过。本次没有创建账号。

## 1. Docker Desktop 和 Engine

Docker Desktop 已在运行。Docker Engine `29.9.2` 可连接，检查时有容器处于运行状态。没有重置、重装或清理 Docker。

## 2. Compose 配置

只读取了 `deploy/docker-compose.stack.yml`。该文件本身不写 project 名称，要求由调用方传入 `-p`。现有容器标签确认 project 为 `day119accept`，配置文件为 `D:\enterprise-agent\deploy\docker-compose.stack.yml`。

| 服务 | 容器名 | 宿主机端口 | 数据卷 |
| --- | --- | --- | --- |
| `postgres` | `day119accept-postgres-1` | `127.0.0.1:55721` → 5432 | `postgres-data`，实际卷名 `day119accept_postgres-data` |
| `redis` | `day119accept-redis-1` | `127.0.0.1:56521` → 6379 | `day119accept_redis-data` |
| `minio` | `day119accept-minio-1` | `127.0.0.1:19021` → 9000，`127.0.0.1:19022` → 9001 | `day119accept_minio-data` |
| `minio-init` | `day119accept-minio-init-1` | 无 | 无 |
| `business-migrate` | `day119accept-business-migrate-1` | 无 | 无 |
| `agent-migrate` | `day119accept-agent-migrate-1` | 无 | 无 |
| `python` | `day119accept-python-1` | 不映射宿主机 | 无 |
| `java` | `day119accept-java-1` | `127.0.0.1:18080` → 8080 | 无 |
| `frontend` | `day119accept-frontend-1` | `127.0.0.1:18081` → 80 | 无 |

`postgres` 的 `depends_on` 为空，启动它不需要 Redis 或 MinIO。

## 3. 本次启动的服务

只启动了已经存在的容器 `day119accept-postgres-1`（Compose 服务 `postgres`）。

使用 `docker start` 复用该容器，没有执行 `docker compose up`。解析 Compose 文件会要求读取 `deploy/stack.env`，本次禁止读取该文件；现有容器已经绑定 project、端口和数据卷，直接启动不会新建数据库。

没有启动 Redis、MinIO、迁移任务、Java、Python 或前端。

## 4. 容器和数据卷

`day119accept-postgres-1` 在启动前已经存在，状态为退出。数据卷 `day119accept_postgres-data` 在启动前已经存在，创建时间为 2026-12-07，挂载点仍是 `/var/lib/postgresql/data`。没有创建新卷，没有重建容器。

## 5. PostgreSQL 端口和健康状态

容器状态为 `running`，健康检查为 `healthy`。`pg_isready` 报告正在接受连接。端口映射为 `127.0.0.1:55721`，本机该地址处于监听状态。

## 6. 数据库和只读连接角色

只读查询通过容器内本地套接字执行，连接的数据库是 `day119_accept`。`current_database()` 返回 `day119_accept`。

本次查询会话角色是 `day119_admin`。该角色是超级用户，并带有 `rolbypassrls`，因此 `business.app_user` 上的强制行级安全不会滤掉其他租户的登录名。没有读取连接口令，没有以 `business_app` 登录。

应用角色 `business_app` 存在于目录中：可以登录，不是超级用户，没有 `rolbypassrls`。

## 7. `phase62accept` 检查

| 检查 | 结果 |
| --- | --- |
| `business.tenant.code = phase62accept` | 0 行 |
| `business.app_user.login_name = phase62accept` | 0 行 |

租户编码和登录名当前都未被占用。查询没有读取密码哈希。

## 8. 原有租户

以下四条租户编码均仍存在：

- `day119`
- `day120x`
- `day121`
- `day121x`

## 9. Java、Python、前端

本次没有启动这三个服务。Docker Desktop 恢复时，带有 `restart: unless-stopped` 的容器已经自行回到下列状态：

| 服务 | 状态 |
| --- | --- |
| `java` | 运行中，健康检查为 `starting`，监听 `127.0.0.1:18080` |
| `python` | 反复重启，没有宿主机端口 |
| `frontend` | 运行中且健康，监听 `127.0.0.1:18081` |

Redis 与 MinIO 仍处于退出状态。

## 10. 数据库写操作

没有。只执行了 `SELECT`。没有 Flyway，没有账号初始化。

## 尚未在本次完成的事

人工初始化仍须由操作者在本机真实控制台按 `docs/project/phase-6.2.6-bootstrap-account-runbook.md` 执行。账号口令只在该控制台无回显输入。初始化进程自己还会核对本会话角色是 `business_app` 且不是超级用户。
