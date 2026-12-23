# Phase 2 · 员工邀请验收环境部署前只读核查

核查时间：2026-12-23 09:38–09:41（Asia/Shanghai）

本次只调查、核对并形成报告。没有启动、停止、重启或重建容器，没有执行 Flyway migrate、repair 或 clean，没有写数据库，没有构建或部署镜像，没有改 Compose、`.env` 或 `deploy/stack.env`，没有连接 `phase2_it`，没有创建备份或恢复数据库，没有提交或推送 Git。密钥和口令没有输出。

历史结论没有直接沿用。2026-12-22 的部署准备报告和记忆中的 V9、角色缺口，都在本次对现场重新核对。

## 最终结论

**暂不具备部署条件。**

验收栈当前健康，端口与既有 `day119accept` 一致，数据库仍停在成功的 V1–V9，本地 V10–V12 脚本齐全且校验和可复核。这些只说明环境可读、迁移脚本具备执行前提，不能说明现在可以部署员工邀请。

阻塞项见第 8 节。在源码进入 `main`、做出当前库的可恢复备份并完成恢复确认之前，不能进入正式部署执行。

## 1. 核查时间

| 项 | 值 |
| --- | --- |
| 开始读取 Docker | 2026-12-23 09:38:58 +08:00 |
| 结束复核容器仍在运行 | 2026-12-23 09:41:11 +08:00 |
| 时区 | Asia/Shanghai |

## 2. Docker 和容器运行状态

Docker Desktop 和 Engine 当时可用，没有尝试修复或启动引擎。

```
docker version
Client Version: 29.9.2
Context: desktop-linux
Server: Docker Desktop 4.97.0 (244584)
Engine Version: 29.9.2
OS/Arch: linux/amd64
```

`docker ps -a --filter name=day119accept`：

| 容器 | 状态 | 镜像 | 端口 |
| --- | --- | --- | --- |
| `day119accept-frontend-1` | Up 17 hours (healthy) | `enterprise-agent-frontend:day119` | `127.0.0.1:18081->80/tcp` |
| `day119accept-python-1` | Up 17 hours (healthy) | `enterprise-agent-python:day119` | `8000/tcp`（未发布到宿主机） |
| `day119accept-java-1` | Up 17 hours (healthy) | `enterprise-agent-java:day119` | `127.0.0.1:18080->8080/tcp` |
| `day119accept-redis-1` | Up 17 hours (healthy) | `redis:7.4.12-alpine` | `127.0.0.1:56521->6379/tcp` |
| `day119accept-postgres-1` | Up 17 hours (healthy) | `pgvector/pgvector:0.8.7-pg16` | `127.0.0.1:55721->5432/tcp` |
| `day119accept-minio-1` | Up 17 hours (healthy) | `ghcr.io/tsouza/cerberus-mirror/minio/minio:RELEASE.2025-09-07T16-13-09Z` | `127.0.0.1:19021->9000/tcp`，`127.0.0.1:19022->9001/tcp` |
| `day119accept-business-migrate-1` | Exited (0) 8 days ago | 镜像 ID `20a59262dd4b`，配置镜像名 `enterprise-agent-java:day119` | 无 |
| `day119accept-agent-migrate-1` | Exited (0) 6 days ago | `d20595380f2b` | 无 |
| `day119accept-minio-init-1` | Exited (0) 2 weeks ago | minio/mc | 无 |

`docker inspect` 的启动时间：

| 容器 | StartedAt | Health |
| --- | --- | --- |
| postgres | 2026-12-22T08:37:06.586837208Z | healthy |
| redis | 2026-12-22T08:37:06.995059803Z | healthy |
| minio | 2026-12-22T08:37:07.399644026Z | healthy |
| java | 2026-12-22T08:37:01.617644546Z | healthy |
| python | 2026-12-22T08:37:09.183787758Z | healthy |
| frontend | 2026-12-22T08:36:45.031561395Z | healthy |

核查结束时上述六个长驻容器的 `StartedAt` 未变，仍为 healthy。数据卷 `day119accept_postgres-data` 的 `CreatedAt` 仍是 `2026-12-07T01:55:39Z`。PostgreSQL 挂载仍是该卷，库名查询结果为 `day119_accept`。

端口与既有验收环境记录一致：PostgreSQL `55721`，Redis `56521`，MinIO `19021/19022`，Java `18080`，前端 `18081`，Python 仅容器内 `8000`。

只读健康探测：

| 探测 | 结果 |
| --- | --- |
| `GET http://127.0.0.1:18080/actuator/health` | HTTP 200，正文含 `"status":"UP"` |
| `GET http://127.0.0.1:18081/` | HTTP 200 |
| 容器内 `GET http://127.0.0.1:8000/api/v1/ready` | HTTP 200，`postgres`/`redis`/`checkpointer`/`memory` 为 ok |
| 未登录 `GET http://127.0.0.1:18080/api/v1/invitations` | HTTP 401。当前 Java 对 `/api/v1/**` 默认要求登录，这条不能证明邀请接口已部署 |

`business-migrate` 最近一次退出时间是 `2026-12-14T08:32:47.943260238Z`，与库中 V9 的执行时间一致。本次没有重新运行该任务。

## 3. 验收环境当前运行版本

| 服务 | 运行镜像 | 镜像 ID | 镜像创建时间 |
| --- | --- | --- | --- |
| Java | `enterprise-agent-java:day119` | `sha256:c4a405efffa4c4472c42cd665458b06a638a7aed7c13ba169571d4ba65081784` | 2026-12-17T05:56:26Z |
| 前端 | `enterprise-agent-frontend:day119` | `sha256:f1e36ddea36706f1019cda3a0c6c6ab67bd90d3134978e560d40580aae64824c` | 2026-12-17T07:10:21Z |
| Python | `enterprise-agent-python:day119` | `sha256:b3e44c8cffedbd9266f1f20bfa8a75b97d56d9522898bc0cccfba822d15472f2` | 2026-12-17T01:51:45Z |

Java 包从运行中容器只读复制到 `D:\WindowsTemp\day119-java-app-readonly-20261223.jar` 后列出：

- 迁移脚本只有 `V1` 至 `V9`
- 没有 `V10__create_employee_invitation.sql`、`V11__recheck_employee_invitation_state.sql`、`V12__backfill_missing_tenant_employee_roles.sql`
- 类名包含 `invitation` 的条目数为 0

Java 启动日志最近一次为：

```
2026-12-22T08:37:11.068Z  business schema 兼容，未执行迁移
2026-12-22T08:37:11.630Z  Started EnterpriseApplication
```

前端容器内：

- `index.html` 引用 `index-QllfMP_7.js`
- 资源目录为 `index-DDvDeO1V.css`、`index-QllfMP_7.js`
- `grep -c invite` 和 `grep -c invitations` 对 `index-QllfMP_7.js` 均为 0
- `grep -c '/invite'` 为 0

因此，当前验收环境运行的 Java 和前端都不包含员工邀请功能。本地工作区有邀请源码，不能据此认定验收环境已经具备该功能。

## 4. 本地源码与运行版本差异

```
git rev-parse --abbrev-ref HEAD
main
git rev-parse HEAD
6918565987ad57af531aae00904998914c849109
git rev-parse origin/main
6918565987ad57af531aae00904998914c849109
git log -1 --oneline
6918565 Archive the TXT file that was actually accepted so it is not confused with the unused sample.
```

`git ls-tree -r --name-only HEAD` 中没有 `invitation`、`V10__`、`V11__`、`V12__`、`pages/invite`。本地 `main` 和 `origin/main` 都不包含员工邀请功能。

工作区未提交改动：

```
 M backend-java/src/main/java/com/example/enterprise/config/SecurityConfig.java
 M frontend/src/auth/RequireAuth.test.tsx
 M frontend/src/layouts/MainLayout.tsx
 M frontend/src/pages/login/index.tsx
 M frontend/src/router/index.tsx
?? backend-java/src/main/java/com/example/enterprise/invitation/
?? backend-java/src/main/resources/db/migration/V10__create_employee_invitation.sql
?? backend-java/src/main/resources/db/migration/V11__recheck_employee_invitation_state.sql
?? backend-java/src/main/resources/db/migration/V12__backfill_missing_tenant_employee_roles.sql
?? backend-java/src/test/java/com/example/enterprise/config/Phase2InvitationPostgresIT.java
?? backend-java/src/test/java/com/example/enterprise/invitation/
?? frontend/src/api/invitations.ts
?? frontend/src/auth/invitation.test.ts
?? frontend/src/auth/invitation.ts
?? frontend/src/pages/invitations/
?? frontend/src/pages/invite/
```

`git diff --stat HEAD` 对已跟踪文件为 5 个文件、53 行新增、4 行删除。邀请 Java 包、V10–V12、前端邀请页均为未跟踪文件。

本地工作区已有：

- `backend-java/src/main/java/com/example/enterprise/invitation/` 下 7 个 Java 文件
- `frontend/src/pages/invite/index.tsx`
- `frontend/src/pages/invitations/index.tsx`
- `InvitationService.accept` 在找不到本租户角色时返回「邀请角色不可用」

差异归纳：

| 对象 | 本地工作区 | `main` / `origin/main` | 验收环境正在运行 |
| --- | --- | --- | --- |
| 邀请 Java / 前端 | 有，未提交 | 无 | 无 |
| V10、V11、V12 | 有，未跟踪 | 无 | Java 包内无 |
| 业务库版本要求 | 含 V12 的包会要求历史到 12 | 当前提交对应 V9 | 运行包只含 V1–V9，库也是 V9 |

`BusinessSchemaGuard` 按 classpath 中全部 `V*.sql` 收集版本。若把含 V10–V12 的新 Java 包直接换上当前 V9 库，进程会因缺版本拒绝启动。正式迁移入口是 Compose 服务 `business-migrate`，镜像标签同为 `enterprise-agent-java:day119`，`application-migrate.yml` 固定用户名 `business_migrator`。当前该标签仍是 2026-12-17 的旧包。

本地 `frontend/dist/assets` 本次不存在，没有可直接替换的已构建前端产物。

## 5. 数据库实际迁移版本及 V10–V12 状态

只读连接：`docker exec` 进入已在运行的 `day119accept-postgres-1`，`psql -U day119_admin -d day119_accept`。查询账号是超级用户且 `BYPASSRLS`，只用于跨租户清点，不代表 `business_app` 的可见范围。

```
current_database = day119_accept
current_user = day119_admin
PostgreSQL 16.15
vector 0.8.7
```

`business.flyway_schema_history` 本次实查：

| 版本 | 说明 | 校验和 | 执行者 | 执行时间 | success |
| --- | --- | --- | --- | --- | --- |
| 1 | create identity | 947618984 | business_migrator | 2026-12-07 01:57:31 | t |
| 2 | create stored file | -1190895524 | business_migrator | 2026-12-07 01:57:31 | t |
| 3 | create contract | -1640215735 | business_migrator | 2026-12-07 01:57:31 | t |
| 4 | create contract version | 48515833 | business_migrator | 2026-12-07 01:57:31 | t |
| 5 | create agent conversation | -1268021835 | business_migrator | 2026-12-07 01:57:31 | t |
| 6 | grant tenant memory permissions | -1355605372 | business_migrator | 2026-12-07 01:57:31 | t |
| 7 | create approval task | -1515158655 | business_migrator | 2026-12-07 01:57:31 | t |
| 8 | bind approval review | 2075061639 | business_migrator | 2026-12-07 01:57:31 | t |
| 9 | add user token version | -716747109 | business_migrator | 2026-12-14 08:32:47 | t |

结束前复核：`max(version)=9`，`count=9`，`bool_and(success)=true`。V10、V11、V12 均未执行。

邀请表：

```
to_regclass('business.employee_invitation') = NULL
to_regclass('business.employee_invitation_audit') = NULL
```

`business.app_user.token_version` 存在，与已执行的 V9 一致。Agent 侧 `agent.schema_migrations` 为 `001` 至 `009`，本次邀请不改 agent schema。

本地脚本按 Flyway 规则计算校验和：UTF-8 逐行、去掉行结束符后做 CRC32，再转为有符号 32 位整数。

| 文件 | Flyway 校验和 | SHA-256 |
| --- | --- | --- |
| V1 | 947618984 | （与库中历史一致） |
| V2 | -1190895524 | |
| V3 | -1640215735 | |
| V4 | 48515833 | |
| V5 | -1268021835 | |
| V6 | -1355605372 | |
| V7 | -1515158655 | |
| V8 | 2075061639 | |
| V9 | -716747109 | `643893F63620EF4C45C7F8A4E265EE120171B7527B67101E5F77DE904CE1F1A8` |
| V10 | -15985656 | `BF65C1D9F6B01D88205CF0AC555410F7007A6B064BF3266FD08D970F00203DC0` |
| V11 | -304100141 | `E94FD65A533398D8781478CFFE6787F0B04B0C5DBC4FB174096983DF9CCB0696` |
| V12 | -1447849604 | `AD3263D71A125F2FC075E154CE29BE00E785DBE37C200A03B9C450E318B9983D` |

V1–V9 本地校验和与 `day119_accept` 历史一致。V10–V12 尚未写入该库，因此没有库内校验和可比。V12 本地校验和 `-1447849604` 与 2026-12-22 隔离库实现记录相同；本次没有连接 `phase2_it` 复核。

数据库角色权限：

| 角色 | superuser | bypassrls | login |
| --- | --- | --- | --- |
| `business_app` | f | f | t |
| `business_migrator` | f | f | t |
| `day119_admin` | t | t | t |

`business_app` 不是 `business_migrator` 的成员。`business.role` 的所有者是 `business_migrator`。

| 权限 | 结果 |
| --- | --- |
| `business_app` 对 schema `business` 的 `CREATE` | false |
| `business_migrator` 对 schema `business` 的 `CREATE` | true |
| `business_app` 对 `business.flyway_schema_history` | 仅 `SELECT`；`INSERT/UPDATE/DELETE` 均为 false |
| `business_migrator` 对历史表 `INSERT` | true |

正式迁移应使用 `business_migrator`。`business_app` 不能改 Flyway 历史，也不能作为迁移账号。`business.role` 和 `business.role_permission` 当前均为 RLS 启用且 FORCE。V12 需要表所有者在迁移事务内暂时关闭这两张表的 RLS，这只能由 `business_migrator` 完成。

当前业务表清单中没有邀请表。`business.flyway_schema_history`、`business.permission`、`business.tenant` 无 RLS，与既有设计一致。

## 6. 四个历史租户的角色和权限

只读计数，不含登录名和口令。五个租户均为 `active`。

| 租户编码 | 用户 | 角色 | 角色权限 | 用户角色 | `contract_manager` | `approver` |
| --- | --- | --- | --- | --- | --- | --- |
| `day119` | 2 | 1 | 8 | 1 | 无 | 无 |
| `day120x` | 1 | 1 | 8 | 1 | 无 | 无 |
| `day121` | 2 | 1 | 8 | 1 | 无 | 无 |
| `day121x` | 1 | 1 | 8 | 1 | 无 | 无 |
| `reg-7c1365e375e64b478a1c597f28cc77f7` | 1 | 3 | 13 | 1 | 有 | 有 |

库合计：租户 5，用户 7，角色 7，角色权限 45，用户角色 5。权限目录仍是 8 个码：`approval:decide`、`contract:read`、`contract:submit`、`contract:write`、`memory:manage_tenant`、`memory:read_tenant`、`policy:manage`、`tenant:manage`。

四个历史租户现有角色都只有 `tenant_admin`，名称「租户管理员」，权限均为上述 8 个码，与当前 `IdentityService` 的 `tenant_admin` 集合一致。本次没有观察到这四个租户的 `tenant_admin` 权限漂移。

注册租户三角色权限与正式定义一致：

- `tenant_admin`：8 个权限
- `contract_manager`：`contract:read`、`contract:write`、`contract:submit`
- `approver`：`contract:read`、`approval:decide`

`day119` 和 `day121` 各有 1 个用户没有角色分配。V12 不写 `user_role`，这一现状会保持不变。

按当前 V12 脚本和上述实查结果，若以后在该库成功执行 V12，预期影响是：

| 租户 | 将新增的角色 | 将新增的权限行 | 已有角色和权限 |
| --- | --- | --- | --- |
| `day119` | `contract_manager`、`approver` | 合同管理员 3 行，审批人 2 行 | 不改现有 `tenant_admin` 及其 8 行权限 |
| `day120x` | 同上 | 同上 | 同上 |
| `day121` | 同上 | 同上 | 同上 |
| `day121x` | 同上 | 同上 | 同上 |
| 注册租户 | 无 | 无 | 三个角色已在，V12 的 `NOT EXISTS` 会跳过 |

合计预期新增 8 个角色、20 行角色权限。执行后角色应为 15，角色权限应为 65。V12 不更新、不删除已有角色，不覆盖已有权限，不改用户角色分配。本次没有执行 V12，也没有改任何角色行。

在 V12 执行前，这四个历史租户仍缺少邀请接受所需的员工角色。邀请创建只检查角色码，接受时按本租户 `findRoleByCode` 查找；找不到会返回「邀请角色不可用」并回滚。这是当前数据事实。V12 已在本地实现，但是否能在验收库落地，还取决于第 8 节的备份和发布前提。

## 7. 备份与回滚条件

数据库备份机制：

- 仓库 `deploy/` 下没有 `pg_dump` 或备份脚本。
- PostgreSQL `archive_mode=off`，`wal_level=replica`。没有 WAL 归档可作为时间点恢复。
- 本机计划任务中名称含 Backup 的项属于 Windows 自身任务，例如 `\Microsoft\Windows\AppListBackup\`、`CloudRestore`、`Registry`，不是 `day119_accept` 的数据库备份。
- 在 `D:\` 检索 `*.dump`，只找到一份验收库备份。

现存备份：

| 项 | 值 |
| --- | --- |
| 路径 | `D:\WindowsTemp\day119accept-v9-backup\day119_accept-pre-v9.dump` |
| 大小 | 164,926 字节 |
| 文件时间 | 2026-12-14 16:31:31 |
| SHA-256 | `1FE2451C23792B87ADA2244F39B8E01FD4AEA3E322971EA68080D2D022B31732` |
| `pg_restore --list` | 可读。归档创建于 2026-12-14 08:31:31 UTC，库名 `day119_accept`，TOC 245 项，格式 CUSTOM，PostgreSQL 16.15 |

这份归档是 V9 发布前备份。库中 V9 的执行时间是 2026-12-14 08:32:47，比归档晚约 76 秒。当前库已有 `token_version`，并有 2026-12-14 之后仍在使用的业务数据。该文件不能当作当前 V9 库的部署前备份。

`docs/project/phase-registration-enterprise-self-service.md` 和 `docs/operations/jwt-token-version-release.md` 都写明：当时 `pg_restore --list` 可读，但没有在全新 PostgreSQL 实例做实际恢复演练；恢复方式未经负责人确认则停止。本次只再次列出该旧归档，没有恢复，也没有找到更新的恢复验证记录。

因此：存在一份可读的历史备份文件，但不存在当前 `day119_accept` 的可用备份，也不能确认任何备份可恢复到当前验收数据。按本次任务要求，这是部署阻塞项。

Java 和前端当前镜像的回滚条件：

| 对象 | 当前可回退目标 | 说明 |
| --- | --- | --- |
| 正在运行的 Java | `enterprise-agent-java:day119` = `sha256:c4a405efffa4…` | 本地仍在。另有旧标签 `day119-before-txt`、`day119-pre-v9` |
| 正在运行的前端 | `enterprise-agent-frontend:day119` = `sha256:f1e36ddea367…` | 本地仍在。另有多个 `day119-before-*` 旧标签 |
| 邀请功能发布后的回滚 | 尚不存在 | 含邀请的新镜像还没有构建，也就没有“发布前当前镜像”的新备份标签 |

当前运行镜像本身还在，若只回退应用进程，可以回到今天这份 Java 和前端。数据库没有向下迁移。V10–V12 一旦执行，只回退 Java/前端不能去掉邀请表，也不能自动撤销 V12 写入的角色行。应用回退和数据库恢复必须分开准备。

## 8. 部署阻塞项

1. **本地 `main` 不含员工邀请，相关改动未提交。** `HEAD` 与 `origin/main` 都是 `6918565`。V10–V12、邀请 Java 包和前端页面只存在于工作区。不能把未提交源码当成可发布基线。
2. **当前 `day119_accept` 没有可确认能恢复的备份。** 唯一 dump 是 2026-12-14 的 V9 前备份；`archive_mode=off`；从未完成独立实例恢复演练。任务要求无法确认备份可恢复时必须标为阻塞。
3. **验收环境正在运行的 Java 和前端没有邀请功能，当前 Java 标签也不含 V10–V12。** 这是尚未部署的现状。在第 1、2 项解决前，不能构建或替换镜像。含 V12 的新 Java 进程还要求库中先有版本 10、11、12。
4. **库仍停在 V9，邀请表不存在。** 这是迁移尚未执行的事实，不是本次要执行的动作。正式迁移必须在可恢复备份之后，用含新脚本的镜像、以 `business_migrator` 执行。
5. **四个历史租户目前仍只有 `tenant_admin`。** V12 按设计会补齐缺失员工角色且不改已有权限，但 V12 尚未提交，也尚未在该库执行。在备份和发布基线就绪前，不能靠手工改角色来绕过。

第 3、4、5 项是部署顺序问题。单独看，它们不否定“脚本和角色补齐方案已经写好”。第 1、2 项使当前不能开始部署。

## 9. 已核对但本次未做的事

- 没有执行 V10、V11、V12
- 没有为四个历史租户插入角色
- 没有构建 Java 或前端镜像
- 没有替换 `day119accept` 容器
- 没有创建或恢复数据库备份
- 没有在浏览器走邀请流程
- 没有重跑 `phase2_it` 集成测试

## 明确结论

**暂不具备部署条件。**

部署前必须先解决：

1. 将员工邀请实现、V10–V12 和相应前端改动纳入受控的 `main` 基线。
2. 对当前 `day119_accept` 做数据卷外备份，记录大小和 SHA-256，并确认可以恢复到独立 PostgreSQL 16 实例。
3. 然后再按“构建含 V10–V12 的 Java 镜像 → `business_migrator` 迁移 → 确认历史到 V12 → 替换 Java → 替换含邀请页的前端”的顺序执行。该顺序本次没有开始。
