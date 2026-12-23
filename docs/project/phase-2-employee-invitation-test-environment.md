# Phase 2 · 持久化独立 PostgreSQL 集成测试环境

建立时间：2026-12-18

本次只新建一套独立的 PostgreSQL，并做了重启后的数据保留检查。没有连接或改动 `day119accept`，没有启动或删除 `enterprise-agent-it-pg`，没有执行 V10 或任何 Flyway 迁移，没有跑员工邀请集成测试，没有改邀请业务代码。

## 结论

**A. 环境建立并验证通过**

新环境可以给后续员工邀请的 PostgreSQL 集成测试使用。库是空的：只有初始化脚本创建的 schema 和角色，没有 `business.flyway_schema_history`，也没有邀请表。下一步要先用项目既有的 `business_migrator` 跑完 V1 到 V10，再测邀请。

## 配置

| 项 | 值 |
| --- | --- |
| Compose 文件 | `deploy/integration/docker-compose.phase2-it.yml` |
| 示例环境文件 | `deploy/integration/.env.example` |
| 本机环境文件 | `deploy/integration/.env`（已被 `.gitignore` 的 `.env` 规则忽略，未写入仓库） |
| Compose project | `phase2-it` |
| 容器 | `phase2-it-postgres` |
| 数据库 | `phase2_it` |
| 管理员账号 | `phase2_admin`（镜像创建的超级用户，只用于本机管理） |
| 应用角色 | `business_migrator`、`business_app`、`agent_migrator`、`agent_app`，都不是超级用户 |
| 宿主机端口 | `127.0.0.1:55640` |
| 镜像 | `pgvector/pgvector:0.8.7-pg16` |
| PostgreSQL | 16.15（Debian 16.15-1.pgdg12+2） |
| pgvector | 0.8.7，扩展已安装 |
| named volume | `phase2-it-postgres-data`，挂在 `/var/lib/postgresql/data` |
| 网络 | `phase2-it_default` |
| Compose 标签 | `com.docker.compose.project=phase2-it`，配置文件只指向上述新文件 |

口令只在本机 `deploy/integration/.env`。报告和命令行都没有写出这些值。

端口避开了已有绑定，包括仍占用端口配置的已退出容器：`5432`、`55540`、`55600`、`55610`、`55620`、`55630`、`55720`、`55721`、`55764`。`55640` 在启动前没有监听。

## 健康检查和连接

启动后健康检查为 `healthy`。容器内查询到 `current_database()=phase2_it`。

从另一个容器经 `host.docker.internal:55640` 登录，返回的库名是 `phase2_it`。宿主机 `127.0.0.1:55640` 处于 `LISTENING`。

`business` 和 `agent` schema 存在，两个 schema 里的表数量是 0。`business.flyway_schema_history` 和 `business.employee_invitation` 都不存在。这来自仓库里的 `database/postgres/init`，它只建角色和 schema，不跑 Flyway。

数据目录的挂载类型是 `volume`，名称是 `phase2-it-postgres-data`。`HostConfig.Tmpfs` 为 `null`。

## 持久化验证

重启前插入标记：

| marker | created_at |
| --- | --- |
| `phase2-it-persist-2026-12-18` | 2026-12-18 07:36:07+00 |

只执行了 `docker restart phase2-it-postgres`。没有删除 volume，没有 `compose down`。

重启后健康检查再次为 `healthy`。同一查询仍返回 `phase2-it-persist-2026-12-18`。数据目录仍是 volume `phase2-it-postgres-data`。

## 与验收环境隔离

| 对象 | 本次之后的状态 |
| --- | --- |
| `day119accept-postgres-1` | 仍为 running。启动时间仍是 2026-12-18T06:04:50Z，与本次操作前相同 |
| `enterprise-agent-postgres-1` | 仍为 running。启动时间仍是 2026-12-18T06:04:25Z |
| `enterprise-agent-it-pg` | 仍为 exited。结束时间仍是 2026-12-18T06:04:22Z。没有启动、删除或清理 |
| 新容器网络 | 只有 `phase2-it_default` |
| 新容器端口 | `127.0.0.1:55640`，不是 `55721`，也不是 `55600` |
| 新 volume | `phase2-it-postgres-data`，不是 day119accept 的数据卷 |

验收 Compose 文件没有引用这个新文件。新容器的 Compose project 是 `phase2-it`，不会被 `day119accept` 的生命周期带上。

没有读取或修改 `deploy/stack.env` 和仓库根目录的 `.env`。

## 启动、停止和连接

在仓库根目录执行。口令从环境文件读取，不要写进命令行。

启动：

```text
docker compose --project-name phase2-it --env-file deploy/integration/.env -f deploy/integration/docker-compose.phase2-it.yml up -d
```

停止（保留容器和数据卷）：

```text
docker compose --project-name phase2-it --env-file deploy/integration/.env -f deploy/integration/docker-compose.phase2-it.yml stop
```

再次启动用同一个 `up -d`，或 `docker start phase2-it-postgres`。不要使用 `docker compose down -v`，那会删掉数据卷。

连接参数（口令取环境文件里的对应项，不要把值抄进命令行或文档）：

| 项 | 值 |
| --- | --- |
| 主机 | `127.0.0.1` |
| 端口 | `55640` |
| 数据库 | `phase2_it` |
| 管理账号 | `phase2_admin`，口令键 `POSTGRES_PASSWORD` |
| 迁移账号 | `business_migrator`，口令键 `BUSINESS_MIGRATOR_PASSWORD` |
| 应用账号 | `business_app`，口令键 `BUSINESS_APP_PASSWORD` |

## Git 工作区

本次新增且应纳入版本管理的文件：

- `deploy/integration/docker-compose.phase2-it.yml`
- `deploy/integration/.env.example`
- `docs/project/phase-2-employee-invitation-test-environment.md`

`deploy/integration/.env` 被忽略，`git check-ignore` 指向 `.gitignore` 第 5 行。`.env.example` 被第 7 行重新放行。

工作区里还有更早的邀请实现和设计文档，本次没有改它们。没有提交或推送。

## 未完成项

- 没有执行 V1–V10。邀请集成测试还不能直接在这个空库上跑，需要先用 `business_migrator` 做业务迁移。
- `public.phase2_it_marker` 是这次的持久化标记，不是业务数据。后续测试可以留着它。
- 没有跑员工邀请的真实数据库测试。
