# TXT 集成测试准备：独立 PostgreSQL 测试实例恢复

恢复时间：2026-12-17 10:36（Asia/Shanghai）

本次只恢复已有的独立测试容器 `enterprise-agent-it-pg`，并检查 `it_day104` 能否接受连接。没有执行迁移，没有运行测试，没有读取或记录密码、Token 或完整连接串。

## 结论

**恢复成功，可以进入下一步集成测试准备。**

独立测试容器已重新运行。`it_day104` 存在，PostgreSQL 16.15 已接受连接，pgvector 0.8.7 可用，端口为 `127.0.0.1:55600`。该实例与 `day119accept` 使用不同容器、端口和存储。本次没有执行迁移 001–009，也没有运行集成测试。

## 1. 恢复前容器状态

Docker Engine 29.9.2 已在运行。

| 项 | 恢复前 |
| --- | --- |
| 容器 | `enterprise-agent-it-pg` |
| 容器 ID | `be48c5c7f098b26ff89ff5e60088c07c8e78c4b0442e9abc142fb6c3907f9b92` |
| 状态 | `exited`，退出码 255，已退出约 10 天 |
| 镜像 | `pgvector/pgvector:0.8.7-pg16` |
| 端口记录 | `127.0.0.1:55600 -> 5432` |
| 数据目录 | tmpfs `/var/lib/postgresql/data` |
| 其他挂载 | 只读绑定 `agent-python/tests/_integration/init` 到 `/docker-entrypoint-initdb.d` |
| 标签 | `enterprise-agent.purpose=day104-integration` |
| 库名与管理角色 | 容器环境中为 `it_day104` / `it_admin`（密码未读取） |

`deploy/` 下的 Compose 文件没有这个服务，也没有 `55600` 或 `it_day104`。实例由 `agent-python/tests/run_day104_integration_env.py` 以 `docker run` 创建，不是 Compose 项目的一部分。

验收库容器 `day119accept-postgres-1` 在恢复前已经处于 `running`，本次没有对它执行启动、停止或重建。

## 2. tmpfs 数据是否丢失

**已丢失。** 数据目录配置为 tmpfs。容器处于退出状态，Docker 在停止时丢弃 tmpfs，不能把退出前的库文件当成仍然存在。

初始化脚本绑定和容器内的数据库名、角色、密码环境变量仍然保留。`agent-python/tests/_integration/init/01-init.sh` 存在（3284 字节），与创建该容器时绑定的初始化目录一致。

## 3. 本次采取的恢复方式

按情况 B 处理，但没有删除或重建容器。

官方 `up()` 在同名容器仍存在且未全部运行时拒绝重建。`down()` 会删除 `enterprise-agent-it-pg` 和 `enterprise-agent-it-redis`，并删除 `it.env`。这两步都不符合本次范围。

实际操作只有：

`docker start enterprise-agent-it-pg`

没有启动 Compose 项目，没有修改 Compose 文件，没有新建初始化脚本。容器启动后，官方 PostgreSQL 入口发现空的数据目录，执行了 `initdb`，并运行已绑定的 `01-init.sh`。日志中的初始化语句为 `CREATE EXTENSION`、四个 `CREATE ROLE`、两个 `CREATE SCHEMA`，以及随后的 `REVOKE` / `GRANT` / `ALTER ROLE` / `ALTER DEFAULT PRIVILEGES`。初始化完成后数据库重新启动并接受连接。

这是镜像自带入口加上项目已有的 `01-init.sh`，不是迁移 001–009。

## 4. 恢复后的容器 ID 和镜像信息

| 项 | 恢复后 |
| --- | --- |
| 容器 ID | `be48c5c7f098b26ff89ff5e60088c07c8e78c4b0442e9abc142fb6c3907f9b92`（与恢复前相同，未重建） |
| 状态 | `running` |
| 启动时间 | 2026-12-17 10:35:08（Asia/Shanghai） |
| 镜像 | `pgvector/pgvector:0.8.7-pg16` |
| 镜像 ID | `sha256:0dd3149a06e4579a0d70d8fef9945636cd514005e7237deb27f9b67886f8dc4f` |
| 镜像创建时间 | 2026-10-31 10:01:32（UTC） |
| 数据目录 | `/var/lib/postgresql/data` |
| 存储 | tmpfs，`{"/var/lib/postgresql/data":"rw"}` |
| 持久挂载 | 仅只读初始化目录绑定，无命名卷 |

## 5. PostgreSQL 及 pgvector 检查结果

在容器内用本地套接字、以 `it_admin` 连接 `it_day104`：

| 检查 | 结果 |
| --- | --- |
| 接受连接 | 是。日志：`database system is ready to accept connections` |
| `current_database()` | `it_day104` |
| 服务器版本 | PostgreSQL 16.15（Debian 16.15-1.pgdg12+2） |
| `pg_extension` | `vector 0.8.7` |

## 6. 数据库和端口检查结果

| 检查 | 结果 |
| --- | --- |
| `pg_database` 中的 `it_day104` | 存在 |
| 端口映射 | `5432/tcp -> 127.0.0.1:55600` |
| 宿主机监听 | `127.0.0.1:55600` 处于 `LISTENING` |

没有从宿主机拼接或打印连接串。

## 7. 与 day119accept 的隔离证据

| 项 | `enterprise-agent-it-pg` | `day119accept-postgres-1` |
| --- | --- | --- |
| 容器 ID | `be48c5c7f098…` | `7f1d1e8f1350…` |
| 本次后状态 | `running`，10:35:08 启动 | `running`，启动时间仍为 09:50:42，未被本次操作重启 |
| 端口 | `127.0.0.1:55600` | `127.0.0.1:55721` |
| 存储 | tmpfs `/var/lib/postgresql/data` | 命名卷 `day119accept_postgres-data` |
| 库名 | `it_day104` | 验收库 `day119_accept`（本次未连接） |
| 定义位置 | `docker run` 一次性容器 | Compose 项目 `day119accept` |

本次查询只进入 `enterprise-agent-it-pg`。没有连接 `day119_accept`，没有使用验收卷，没有启动、停止或重建验收环境的任何容器。

## 8. 本次没有执行的操作

- 未执行迁移 001–009。
- 未运行 `pytest` 或任何数据库集成测试。
- 未设置或修改 `INTEGRATION_ENV_FILE`。
- 未修改 `it.env`、业务源码、测试代码或 Compose 文件。
- 未执行 `docker compose down`、`down -v`、prune 或任何全局清理。
- 未删除、重置或清理数据卷。
- 未启动或删除 `enterprise-agent-it-redis` 及其他测试容器。
- 未提交或推送 Git。

下一步集成测试准备不在本次范围内。恢复成功后没有继续做迁移或测试。
