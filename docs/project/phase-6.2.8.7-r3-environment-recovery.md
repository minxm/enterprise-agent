# Phase 6.2.8.7-R3：恢复现有 Docker 及项目运行环境

恢复日：2026-12-11。启动了已安装的 Docker Desktop，并用 `docker start` 拉起已经存在的容器。没有执行 `docker compose up`、`down`、`build`、`rm`、`prune`，没有新建或替换数据卷，没有执行 Flyway 或其它迁移，没有改数据库数据、权限或 RLS，没有读取 `deploy/stack.env` 或 `.env`，没有输出凭据，没有启动 `AcceptanceAccountApplication`，没有做 Git 提交。

结论：**A. 环境恢复成功，可以进入验收账号初始化。** 本次没有代为执行初始化。操作者仍须在真实控制台按已批准命令启动，口令只在该控制台无回显输入。

## 1. Docker Engine

Docker Desktop 4.97.0 安装在 `C:\Users\kongmo\AppData\Local\Programs\DockerDesktop`。启动前引擎管道不存在。已通过本机的 `Docker Desktop.exe` 启动，没有执行 Factory Reset、Docker Reset 或清理。

引擎就绪后 `docker info` 返回服务端版本 29.9.2。

## 2. 原有容器和数据卷

`day119accept-postgres-1` 仍在，Compose 项目是 `day119accept`，配置文件是 `D:\enterprise-agent\deploy\docker-compose.stack.yml`。数据卷 `day119accept_postgres-data` 创建于 2026-12-07T01:55:39Z，挂载点仍是 `/var/lib/postgresql/data`。Redis 卷 `day119accept_redis-data`、MinIO 卷 `day119accept_minio-data` 也是同一时刻创建的原卷。

引擎刚起来时，带 `restart: unless-stopped` 的 Java、Python、前端已经自行回到运行状态。PostgreSQL、Redis、MinIO 仍是退出码 255，这是上次引擎停止时留下的状态。对这三个已有容器执行了 `docker start`，没有重建。

`docker compose -p day119accept -f deploy/docker-compose.stack.yml ps -a` 因当前进程没有 Compose 插值变量而失败。没有为了让这条命令通过而去读取 `deploy/stack.env`。容器清单来自 `docker ps` 和 `docker inspect`。

其它项目的容器使用不同端口（例如 `55720`、`56520`），并且处于退出状态，没有占用 `55721`、`56521`、`19021`、`19022`、`18080`、`18081`。

## 3. 已恢复的服务

| 服务 | 容器 | 结果 |
| --- | --- | --- |
| PostgreSQL | `day119accept-postgres-1` | 运行中且 healthy，`127.0.0.1:55721` → 5432 |
| Redis | `day119accept-redis-1` | 运行中且 healthy，`127.0.0.1:56521` → 6379 |
| MinIO | `day119accept-minio-1` | 运行中且 healthy，`127.0.0.1:19021` → 9000，`127.0.0.1:19022` → 9001 |
| Java | `day119accept-java-1` | 运行中且 healthy。`http://127.0.0.1:18080/actuator/health` 返回 200，状态为 UP |
| 前端 | `day119accept-frontend-1` | 运行中且 healthy。`http://127.0.0.1:18081/` 返回 200 |
| Python | `day119accept-python-1` | 运行中且 healthy。容器内 `http://127.0.0.1:8000/api/v1/ready` 返回 200 |

Python 在 Redis 尚未起来时按自身重启策略失败了 9 次，日志是无法解析主机名 `postgres`。基础设施健康后进程变为 healthy，再观察 12 秒重启次数仍是 9。没有手动反复重启，也没有改配置。

`day119accept-business-migrate-1` 和 `day119accept-agent-migrate-1` 保持 2026-12-07 的退出状态，退出码 0。没有重新执行迁移。

## 4. 未能恢复的服务

没有。上述运行中的服务都已通过健康检查。

## 5. 数据库和账号前置检查

只读查询在容器内本地套接字上执行，会话角色是 `day119_admin`（超级用户，`rolbypassrls`），库是 `day119_accept`。没有读取密码哈希，没有以 `business_app` 登录，没有写 SQL。

| 检查 | 结果 |
| --- | --- |
| `day119_accept` | 存在，`current_database()` 为该库 |
| `business_app` | 存在，`rolcanlogin = true`，不是超级用户，没有 `rolbypassrls` |
| `phase62accept` 租户 | 0 行 |
| `phase62accept` 登录名 | 0 行 |
| 租户 / 用户 / 角色 / 用户角色关联 | 4 / 6 / 4 / 4 |

原有四个租户与 2026-12-10 的只读记录一致：

| 编码 | 状态 | 用户数 | updated_at |
| --- | --- | --- | --- |
| `day119` | active | 2 | 2026-12-07 02:01:07.468034+00 |
| `day120x` | active | 1 | 2026-12-07 02:35:12.45455+00 |
| `day121` | active | 2 | 2026-12-07 02:44:10.337502+00 |
| `day121x` | active | 1 | 2026-12-07 02:44:10.374236+00 |

## 6. 未执行的操作

没有重建容器，没有替换数据卷，没有数据库迁移，没有修改数据或权限，没有账号初始化。

## 7. 是否可以执行验收账号初始化

数据库、端口、角色和账号空位这些本次环境条件已经满足。初始化仍要由操作者在真实控制台执行已批准的 Maven 命令，并自行提供连接口令和账号口令。本阶段没有启动初始化程序。
