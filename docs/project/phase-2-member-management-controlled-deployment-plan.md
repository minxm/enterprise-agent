# Phase 2 · 成员管理验收环境受控部署方案

编制时间：2026-12-25 17:18–17:25（Asia/Shanghai）  
仓库：`D:\enterprise-agent`  
目标环境：现有 Compose 项目 `day119accept`  
目标库：`day119_accept`

本次只制定方案并做只读核对。没有构建镜像，没有启动或重启服务，没有连接数据库执行写入，没有执行 Flyway，没有修改 `day119accept`，没有修改 Python、PostgreSQL、Redis、MinIO，没有删除或重建任何 Docker 容器或数据卷，没有提交或推送 Git，没有读取或输出密钥、密码、Token 或环境变量文件内容。

验收依据：

- `docs/project/phase-2-member-management-design.md`
- `docs/project/phase-2-member-management-implementation.md`
- `docs/project/phase-2-member-management-code-review.md`
- `docs/project/phase-2-member-management-integration-acceptance.md`

隔离环境真实接口验收结论是「通过，可以准备受控部署」。该结论只说明功能在隔离环境达到部署准备条件，不表示 `day119accept` 已经可以立刻替换应用。

## 最终结论

**存在阻塞项，当前不能进入授权执行部署。**

方案步骤本身已经写清：成员管理不需要新迁移，正式发布只更新 Java 和前端镜像，PostgreSQL、Redis、MinIO、Python 和三个原有数据卷保持不动。但 2026-12-25 本次实测有三项阻塞，必须先解除：

1. **Docker Engine 当前不可用。** 命名管道 `dockerDesktopLinuxEngine` 不存在，`docker version` 无法连接引擎。验收端口 `55721`、`56521`、`19021`、`19022`、`18080`、`18081` 均不可达。当前 Java / 前端镜像摘要、容器身份、健康状态和 `day119_accept` 的 Flyway / 授权 / 计数都未能实测。本次没有启动 Docker Desktop，也没有启动任何容器。
2. **成员管理代码尚未进入当前分支。** 当前 `main` 与 `origin/main` 都是 `62c88a74449f530c0f461ed170e5d4dbd790092f`。成员管理后端、前端页面、测试和四份成员管理文档仍是未提交工作区内容。`HEAD` 只包含已部署的员工邀请，不包含 `/api/v1/members` 或 `/members`。
3. **现有备份不能作为本次回滚依据。** 仓库外最新正式 dump 仍是 2026-12-24 11:15 的邀请部署前 V9 备份。它早于 V10–V12 和邀请验收写入，不能代表当前验收库。部署当日必须另做当前库备份，并在独立实例恢复验证。

解除上述阻塞后，仍须单独授权才能执行本方案。本文件不是部署许可。

## 1. 本次只读核查结果

核查时间：2026-12-25 17:18–17:21（Asia/Shanghai）

历史报告中的健康状态没有直接沿用为本次实测结果。

### 1.1 Git 分支、HEAD 和工作区

| 项 | 本次实际值 |
| --- | --- |
| 当前分支 | `main` |
| `HEAD` | `62c88a74449f530c0f461ed170e5d4dbd790092f` |
| 最新提交说明 | `docs: record phase 2 employee invitation git sync` |
| `origin/main` | `62c88a74449f530c0f461ed170e5d4dbd790092f` |
| 相对远程 | 与 `origin/main` 一致，ahead/behind 为 0/0 |
| 已暂存 | 无 |

已修改未暂存：

- `frontend/src/auth/RequireAuth.test.tsx`
- `frontend/src/layouts/MainLayout.tsx`
- `frontend/src/router/index.tsx`

未跟踪：

- `backend-java/src/main/java/com/example/enterprise/member/`
- `backend-java/src/test/java/com/example/enterprise/member/`
- `backend-java/src/test/java/com/example/enterprise/config/Phase2MemberPostgresIT.java`
- `frontend/src/api/members.ts`
- `frontend/src/api/members.test.ts`
- `frontend/src/pages/members/`
- `docs/project/phase-2-member-management-design.md`
- `docs/project/phase-2-member-management-implementation.md`
- `docs/project/phase-2-member-management-code-review.md`
- `docs/project/phase-2-member-management-integration-acceptance.md`
- `docs/project/phase-2-acceptance-environment-recheck.md`

`git ls-files` 对成员管理 Java 包、`frontend/src/api/members.ts` 和 `frontend/src/pages/members` 返回空。`git log` 对这些路径也没有提交。

核对结论：

- 当前分支是 `main`，且与远程一致。
- 成员管理代码**没有**进入当前分支，只存在于工作区。
- `deploy/docker-compose.stack.yml`、`backend-java/Dockerfile`、`frontend/Dockerfile`、`agent-python/` 和 V1–V12 迁移文件相对 `HEAD` 无改动。
- 本次没有提交，没有推送。未提交变更已记录，保持原样。

工作区前端改动与成员管理入口一致：`MainLayout` 增加独立的 `listMembers()` 探测和「成员管理」菜单；路由增加 `/members`；`RequireAuth` 测试把 `/members` 纳入未登录跳转。

### 1.2 Java 和前端的 Docker 构建方式

| 项 | 实际值 |
| --- | --- |
| Compose 项目 | `day119accept` |
| Compose 文件 | `deploy/docker-compose.stack.yml` |
| 环境文件 | `deploy/stack.env`（本次未读取、未打印） |
| Java 镜像名 | `enterprise-agent-java:day119` |
| 前端镜像名 | `enterprise-agent-frontend:day119` |
| Python 镜像名 | `enterprise-agent-python:day119` |
| Java Compose 服务 | `java`，容器名 `day119accept-java-1`，发布 `127.0.0.1:18080` |
| 前端 Compose 服务 | `frontend`，容器名 `day119accept-frontend-1`，发布 `127.0.0.1:18081` |
| 迁移服务 | `business-migrate`，与 Java 共用镜像标签 `enterprise-agent-java:day119` |
| Java 构建上下文 | `backend-java/`。Dockerfile 使用 `maven:3.9.11-eclipse-temurin-25` 打包，再复制 `enterprise-backend-0.1.0.jar` 到 JRE 镜像 |
| 前端构建上下文 | `frontend/`。Dockerfile 使用 `node:22-alpine` 执行 `npm run build`，再把 `dist` 复制进 `nginx:1.27-alpine` |
| Java `.dockerignore` | 排除 `target/`、`.idea`、`*.iml`、`*.log`。镜像内重新 Maven 打包，不使用宿主机 `target/` |
| 前端 `.dockerignore` | 排除 `node_modules`、`dist`、`*.log`、`.env`、`.env.*` |

重要构建约束：

- Compose 里 `java` 服务只有 `image: enterprise-agent-java:day119`，没有 `build:`。能构建该标签的服务是 `business-migrate`。
- 因此成员管理发布若走官方 Compose 构建，命令仍是构建 `business-migrate`，但**不得运行** `business-migrate`。
- 前端服务带 `build:`，可直接 `build frontend`。
- 构建会移动 `enterprise-agent-java:day119` 和 `enterprise-agent-frontend:day119` 标签。正在运行的容器继续使用创建时的镜像 ID，直到该容器被重建。
- 2026-12-17 官方 Java Dockerfile 曾因访问 `repo.maven.apache.org` 超时失败。若本次官方构建失败，立即停止，等待审查人决定是否授权备用构建方式。不要自行改 Dockerfile。

Python 镜像由 `agent-python/Dockerfile` 构建。成员管理没有改 Python 源码，也不需要重建 Python。

### 1.3 当前 `day119accept` 运行中的 Java、前端镜像和容器身份

本次实测：

| 项 | 本次实际结果 |
| --- | --- |
| Docker Client | 29.9.2，context `desktop-linux` |
| Docker Engine | 无法连接。`npipe:////./pipe/dockerDesktopLinuxEngine` 不存在 |
| 命名管道 `\\.\pipe\dockerDesktopLinuxEngine` | `False` |
| Docker Desktop 进程 | 未发现 `Docker Desktop`、`com.docker.backend`、`com.docker.service` |
| Docker Desktop 安装路径 | `C:\Users\kongmo\AppData\Local\Programs\DockerDesktop\Docker Desktop.exe` 存在 |
| `http://127.0.0.1:18080/actuator/health` | 无法连接到远程服务器 |
| `http://127.0.0.1:18081/` | 无法连接到远程服务器 |
| `http://127.0.0.1:18081/login` | 无法连接到远程服务器 |
| 端口 `55721` / `56521` / `19021` / `19022` / `18080` / `18081` | `TcpTestSucceeded=False` |
| 当前 Java 镜像摘要 | 未能读取 |
| 当前前端镜像摘要 | 未能读取 |
| 当前 Java / 前端容器 ID 和 StartedAt | 未能读取 |

按任务边界，本次没有启动 Docker Desktop，没有 `docker start`，没有重建容器。

最近一次已记录、但**不是本次实测**的运行身份，来自 2026-12-24 员工邀请部署记录：

| 服务 | 2026-12-24 部署后记录 |
| --- | --- |
| Java 镜像 | `enterprise-agent-java:day119` = `sha256:3fa1cb548d07862759d41e9ca14febd34bd7684dc90dce542abcce06e7d9d2b0` |
| Java 容器 | `day119accept-java-1`，StartedAt `2026-12-24T03:18:46.673671341Z` |
| 前端镜像 | `enterprise-agent-frontend:day119` = `sha256:07f0effac1df32e3ec3623fc48d587103abc89b2df0fb040d506a8a146054f55` |
| 前端容器 | `day119accept-frontend-1`，StartedAt `2026-12-24T03:21:19.610447458Z` |
| Python 镜像 | `sha256:b3e44c8cffedbd9266f1f20bfa8a75b97d56d9522898bc0cccfba822d15472f2` |
| 回滚标签 | `enterprise-agent-java:day119-pre-invitation`、`enterprise-agent-frontend:day119-pre-invitation` 指向邀请部署前镜像 |

这些值只能作为部署日预检的对照线索。执行前必须重新 `docker inspect`。容器 ID 会在重建后变化，不能把历史容器 ID 当成当前身份。

2026-12-24 记录还写明：当时 Java JAR 含邀请类和 V10–V12；前端资源为 `index-DCM0fknd.js` 和 `index-DDvDeO1V.css`。成员管理实现报告中的本地构建产物是 `index-DPc7z4xX.js`，该构建没有部署到 `day119accept`。本次因引擎不可用，未能核对运行中 JAR 是否含 `MemberController`，也未能核对运行中前端包是否含 `/members`。

### 1.4 成员管理部署是否只需要更新 Java 和前端

**按源码和 Compose 判断：是。只需要更新 Java 和前端。** 该判断仍须在部署日用运行中镜像复核。

依据：

| 范围 | 工作区相对 `HEAD` | 是否进入运行镜像 | 本次发布动作 |
| --- | --- | --- | --- |
| Java 成员包 `com.example.enterprise.member` | 新增，未提交 | 进入 Java 镜像 | 必须重建 Java 镜像并只重建 `java` |
| 前端 `members` API、页面、路由、侧栏 | 新增或修改，未提交 | 进入前端镜像 | 必须重建前端镜像并只重建 `frontend` |
| V1–V12 | 无改动 | 已在当前 Java 包和库历史中 | 不新增迁移，不运行 `business-migrate` |
| Python | 无改动 | 成员管理不调用新的 Python 接口 | 不重建、不重启 |
| `deploy/docker-compose.stack.yml` | 无改动 | 不改运行配置 | 不修改 Compose 或 env 文件 |
| PostgreSQL / Redis / MinIO | 无应用代码变更 | 数据服务 | 保持原容器和原卷 |
| 员工邀请业务代码 | 无改动 | 已在 2026-12-24 部署 | 只做回归，不改邀请实现 |

`SecurityConfig` 没有为 `/api/v1/members` 增加 `permitAll`。未登录访问走 `anyRequest().authenticated()`，返回 401。权限检查在 `MemberService.openManagedTenant` 中完成，要求 `tenant:manage`。

前端 `nginx.conf` 把 `/api/` 转到 `java:8080`，并对 `/` 使用 `try_files`。因此 `/members` 由前端路由处理，成员接口由 Java 处理。Java 容器重建后 IP 会变，Nginx 使用 Docker 内嵌 DNS 重新解析，这是现有配置，不需要为成员管理改 Nginx。

发布后必须同时替换 Java 和前端。只换 Java 时，旧前端没有 `/members` 页面；只换前端时，新页面会请求尚不存在的成员接口。

### 1.5 当前 V12 数据库结构是否满足成员管理

**按设计和源码判断：V12 结构满足成员管理第一版，不需要新增迁移。** 本次未能连上 `day119_accept`，因此不能把“库当前仍是 V12”写成实测结论。

设计与实现已经确认、且本次源码复核仍成立的结构条件：

| 成员管理需要的能力 | 现有结构 |
| --- | --- |
| 成员就是当前租户 `app_user` | V1 已有 `business.app_user`，`tenant_id` 非空，登录名唯一约束 `(tenant_id, login_name)` |
| 账号状态 | V1 检查约束为 `active` / `disabled` |
| 停用后旧 JWT 失效 | V9 已有 `token_version integer NOT NULL DEFAULT 0` |
| 角色替换 | V1 已有 `business.role`、`business.user_role`。角色码限制为 `tenant_admin`、`contract_manager`、`approver` |
| 租户隔离 | `app_user`、`role`、`user_role`、`role_permission` 均为 FORCE RLS |
| 管理权限 | 继续使用已有 `tenant:manage`，不新增权限码 |
| 员工角色行 | V12 为缺少员工角色的租户补齐 `contract_manager` 和 `approver`。成员改角色在缺角色行时返回 409，不补建角色 |
| 邀请回归 | V10–V12 邀请表和角色补齐已在 2026-12-24 部署记录中出现 |

成员管理实际 SQL 只读写现有表：

- 列表 / 详情：`SELECT` `business.app_user`，再按 `user_role` 读角色。
- 改角色：删除目标用户的 `contract_manager` / `approver` 行，再插入请求中的员工角色。
- 停用：单条 `UPDATE business.app_user SET status='disabled', token_version = token_version + 1`。

`database/postgres/init/01-init.sh` 为 `business_migrator` 在 `business` schema 中新建的表设置默认授权：`business_app` 获得 `SELECT, INSERT, UPDATE, DELETE`。设计已说明：若实现阶段发现 `business_app` 不能更新 `app_user` 或不能替换 `user_role`，再单独评估授权迁移。隔离库 `phase2_it` 上的 `Phase2MemberPostgresIT` 已用 `business_app` 完成改角色和停用，Flyway 保持 V1–V12 且 `executed=0`。这证明在相同默认授权模型下，成员管理可以工作。它不能代替对 `day119_accept` 的现场授权核对。

`BusinessSchemaGuard` 要求 classpath 中全部 `V*.sql` 版本都出现在历史中。当前仓库仍只有 V1–V12。成员管理 Java 启动时，库必须已经包含这 12 个成功版本。不需要为成员管理更新守卫逻辑。

部署日只读预检必须确认：

- `current_database()` 为 `day119_accept`。
- Flyway 成功版本恰好是 1 至 12，共 12 行，执行者均为 `business_migrator`。
- V12 checksum 为 `-1447849604`，文件 SHA-256 仍为 `AD3263D71A125F2FC075E154CE29BE00E785DBE37C200A03B9C450E318B9983D`。本次本地文件哈希已复核，与该值一致。
- `app_user.status`、`app_user.token_version` 存在。
- 邀请表 `business.employee_invitation` 和 `business.employee_invitation_audit` 存在。
- 每个既有租户都有 `contract_manager` 和 `approver`。
- `business_app` 对 `app_user` 可 `SELECT` / `UPDATE`，对 `user_role` 可 `SELECT` / `INSERT` / `DELETE`，对 `role` 可 `SELECT`。
- 没有 V13 或其它未应用的本地迁移文件。

若 Flyway 不是成功的 V1–V12，或 `business_app` 缺少上述授权，立即停止。不要为成员管理执行 Flyway，不要手工改表。

2026-12-24 邀请验收后的历史计数，同样不是本次实测：5 个租户、9 个用户、35 份合同、24 个存储文件、14 份知识文档。部署日以当日只读结果为准。

### 1.6 部署前数据库备份方式、保存路径和恢复验证

备份脚本：`deploy/backup/backup-postgres.ps1`。本次没有执行该脚本。

脚本能力：

- 必须指定 `-Database` 和 `-OutputDir`。
- Docker 模式使用容器内本地套接字，命令行不接受密码，也不读取 `deploy/stack.env`。
- `pg_dump` custom 格式。
- 文件名 `{database}-{yyyyMMdd-HHmmss}.dump`。
- 目标 dump 或 `.sha256` 已存在时拒绝覆盖。
- 成功后写 SHA-256 旁路文件，并用 `pg_restore --list` 检查归档可读。
- 失败返回非零，不删除旧备份。

本次只读核对的现有备份：

| 路径 | 大小 | 文件时间 | SHA-256 | 含义 |
| --- | --- | --- | --- | --- |
| `D:\WindowsTemp\day119accept-pre-invitation-backup\day119_accept-20261224-111515.dump` | 1,314,709 | 2026-12-24 11:15:16 | `114E603C0E492D64AA86C386C61196A704DA5878F54F67CF81CA7B92BA6872DE` | 邀请部署前 V9 备份。旁路文件一致。文件头 `PGDMP` |
| `D:\WindowsTemp\day119accept-v9-current-backup\day119_accept-20261223-133801.dump` | 1,314,709 | 2026-12-23 13:38:01 | `10F2108697F739EDF82DEA9E0AC99FC32AF0901202964965FC7CE22474C4893F` | 更早的 V9 备份 |
| `D:\WindowsTemp\day119accept-v9-backup\day119_accept-pre-v9.dump` | 164,926 | 2026-12-14 16:31:31 | `1FE2451C23792B87ADA2244F39B8E01FD4AEA3E322971EA68080D2D022B31732` | V1–V8 历史备份 |

这三份文件本次哈希未变。它们都不能代替成员管理部署当日的当前库备份：

- 前两份对应邀请部署前的 V9 库。
- 历史 dump 对应 V9 之前。
- 2026-12-24 邀请部署后，库已到 V12，并写入了邀请和员工账号。

建议的部署当日备份目录，必须在数据卷和仓库之外：

`D:\WindowsTemp\day119accept-pre-member-backup`

该目录本次不存在。是否采用此路径，执行前确认。不要写入上述三个旧目录，避免和已验证文件混放。

建议命令，现在不要执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\backup\backup-postgres.ps1 -Database day119_accept -OutputDir D:\WindowsTemp\day119accept-pre-member-backup -Container day119accept-postgres-1 -User day119_admin
```

备份成功后的验证：

1. 输出含 `BACKUP_OK`、`database=day119_accept`、`format=custom`、`result=success`。
2. 脚本报告的 Flyway 最高版本应为 `12`。`MAX(version)` 对文本列可能得到 `9`，必须以历史行数和版本列表为准，不能只看脚本这一列。
3. 重算 dump 的 SHA-256，并与 `.sha256` 旁路文件比对。
4. 文件大小大于 0，文件头为 `PGDMP`。
5. 三份旧备份的大小、时间和 SHA-256 保持上表数值。
6. 在独立 PostgreSQL 16 实例恢复该 dump，见第 4 节 A6。

限制：

- 历史记录中 `archive_mode` 为 `off`，不能做时间点恢复。本次未能复核该设置。
- custom dump 不含 `CREATE ROLE`、角色口令、WAL、MinIO 和 Redis。
- 恢复到独立实例前必须预创建 `business_migrator`、`business_app`、`agent_migrator`、`agent_app`。
- 没有计划任务自动备份 `day119_accept`。

D: 本次可用空间约 120.8 GB，足够再保存一份当前库 dump。该空间数字不是备份成功证明。

### 1.7 部署后健康检查和最小验收步骤

部署后先做健康检查，再做最小业务验收。构建成功或容器启动成功都不能单独作为验收结论。

健康检查：

- `day119accept-java-1` healthy，`GET /actuator/health` 为 `UP`。
- 启动日志含「business schema 兼容，未执行迁移」，不含「数据库未完成迁移」。
- `day119accept-frontend-1` healthy，`http://127.0.0.1:18081/` 和 `/login` 返回 200。
- `/members` 返回 200，由前端路由处理。
- Python、PostgreSQL、Redis、MinIO 的 StartedAt 与部署前基线相同。
- Flyway 仍为 V1–V12，没有新历史行。

最小验收，口令、Token 和邀请明文令牌不写入记录：

1. 租户 `day119` 管理员登录成功，进入工作台。
2. 管理员能看到「成员管理」和「员工邀请」。
3. 打开 `/members`，列表含当前租户成员的登录账号、姓名、角色和状态，不含其它租户登录名。
4. 管理员行不显示改角色和停用。
5. 普通员工登录后看不到「成员管理」，直接打开 `/members` 显示「无权管理成员」，且不会被登出。
6. 未登录访问 `GET /api/v1/members` 返回 401。
7. 员工邀请主路径仍可用：管理员能打开 `/invitations`，邀请列表接口成功。
8. 合同列表可打开，`GET /api/v1/contracts` 返回 200。
9. 原有租户、用户、合同、存储文件、知识文档仍在。成员管理验收若新建员工或停用员工，必须使用可识别的测试登录名，并在记录中写明，不得改原有演示账号的角色或状态。

为避免破坏现有验收账号，部署后的停用和改角色不要对 `day119`、`day120reader`、`invitecm20261224b`、`inviteap20261224b` 执行，除非审查人书面指定测试对象。若需要验证停用后旧 JWT 失效，应先用邀请流程新建专用员工，再停用该专用员工。

## 2. 部署边界

本次方案只覆盖 `day119accept` 上的成员管理应用发布。

允许在获得单独授权后执行的变更：

- 部署当日当前库备份，以及独立实例恢复验证。
- 钉住当前 Java / 前端镜像为回滚标签。
- 构建新的 `enterprise-agent-java:day119` 和 `enterprise-agent-frontend:day119`。
- 只重建 `day119accept-java-1` 和 `day119accept-frontend-1`。

明确不做：

- 不执行 Flyway，不运行 `business-migrate`，不运行 `agent-migrate`。
- 不修改 V1–V12。
- 不重建、不重启 Python、PostgreSQL、Redis、MinIO。
- 不 `docker compose down`，不 `down -v`，不 prune，不删卷。
- 不把任何 dump 恢复到 `day119_accept`，除非审查人另行书面批准第 7.4 节。
- 不修改 `deploy/docker-compose.stack.yml`、`deploy/stack.env`、`deploy/stack.auth.env`。
- 不读取或输出秘密配置。
- 不提交或推送 Git。是否先提交成员管理代码，由审查人决定；本方案不代替提交。

唯一允许的目标：

| 项 | 允许的值 |
| --- | --- |
| 仓库 | `D:\enterprise-agent` |
| Compose 项目 | `day119accept` |
| Compose 文件 | `deploy/docker-compose.stack.yml` |
| 业务数据库 | `day119_accept` |
| Postgres 容器 | `day119accept-postgres-1` |
| Java 容器 | `day119accept-java-1` |
| 前端容器 | `day119accept-frontend-1` |
| 应用账号 | `business_app` |
| 只读管理查询账号 | `day119_admin` |

禁止把命令指向 Compose 项目 `enterprise-agent`、数据库 `enterprise`、`day119_memory_grant_accept`、`phase2_it`、`it_day104` 或任何 `it_` 库。

## 3. 部署前置条件

下列条件全部满足后，才允许进入阶段 A 的变更步骤。任一未满足就停止。

| 编号 | 条件 | 本次状态 |
| --- | --- | --- |
| P1 | 审查人书面授权执行本方案 | 未授权 |
| P2 | Docker Engine 可用，`day119accept` 六个长驻容器可核对 | **未满足。** 本次引擎未运行 |
| P3 | 只读预检确认库名 `day119_accept`、Flyway 成功版本恰好为 V1–V12、邀请表存在、员工角色齐全、`business_app` 具备成员管理所需授权 | **未满足。** 本次未能连库 |
| P4 | 成员管理源码的 Git 状态已被审查人接受。默认要求：成员管理 Java / 前端源码已进入审查人指定的提交，工作区不再包含未说明的成员管理源码改动 | **未满足。** 代码仍未提交 |
| P5 | 部署当日新备份成功，SHA-256 已记录，且不覆盖旧备份 | 执行时完成 |
| P6 | 部署当日新备份已在独立 PostgreSQL 16 实例恢复成功 | 执行时完成 |
| P7 | 当前 Java / 前端镜像 ID 已记录，并在移动标签前钉住回滚标签 | 执行时完成 |
| P8 | `deploy/stack.env` 仍可供 Compose 读取。执行人不打印该文件 | 现场确认 |
| P9 | 验收登录账号可用。口令不写入本方案或发布记录 | 待确认 |
| P10 | 第 7 节回滚边界已被审查人接受 | 待确认 |
| P11 | 部署后停用 / 改角色的测试对象已被审查人指定，避免动到现有演示账号 | 待确认 |

### 3.1 引擎和数据服务恢复边界

本次没有启动 Docker Desktop。若执行日引擎仍不可用，恢复本身需要单独授权，并且必须遵守既有验收栈规则：

- 先确认 Docker Desktop 已提供 Engine。
- PostgreSQL、Redis、MinIO 没有 restart policy，引擎恢复后通常保持退出。只允许 `docker start` 已有容器 `day119accept-postgres-1`、`day119accept-redis-1`、`day119accept-minio-1`。
- 禁止 recreate 这三个容器，禁止 `docker compose down`，禁止删除卷 `day119accept_postgres-data`、`day119accept_redis-data`、`day119accept_minio-data`。
- Java、Python、前端使用 `unless-stopped`，引擎恢复后可能自行起来。起来后先做只读健康检查，不要因此重建它们。
- `business-migrate`、`agent-migrate`、`minio-init` 应保持退出。不要因为恢复引擎而重新运行迁移。

恢复完成后，必须重新执行第 4.1 节只读预检。预检失败则停止。

### 3.2 本地迁移脚本指纹

成员管理不改这些文件。部署日仍须确认本地文件未被改写。V12 本次实测 SHA-256 为 `AD3263D71A125F2FC075E154CE29BE00E785DBE37C200A03B9C450E318B9983D`。

| 文件 | 既有 Flyway 校验和 | 既有 SHA-256 |
| --- | --- | --- |
| V1 | 947618984 | `523151B9C7EDD224EF30448FBF8BDF8DE4799B10D17854D87F0CAE78EA6B8929` |
| V2 | -1190895524 | `7E5D18A5AE73F4ACFDC78AFDADAA24DEED05866E2254756295A2D4B484C5DAA1` |
| V3 | -1640215735 | `2DA25A3618BE96C1B12713440555D4B0C6018EDEFF75309674164CF8BFC94633` |
| V4 | 48515833 | `AD5375FAECB558001BE2D75BAB28753091279259B4EFAA02384CFDBE7EAED0F6` |
| V5 | -1268021835 | `4FA100E075FDC5D88092413B15316873199C6D98B290BA440153471F0E050DB3` |
| V6 | -1355605372 | `09FCFE405EF23228CCE94012CC5F1E311375410CEC6D88C3BBB1BA14A850B0E2` |
| V7 | -1515158655 | `B1830898929F1E2BE0BC787FFDEA5E7242080CB2DFB6A1C191037F5157BA0881` |
| V8 | 2075061639 | `4EC26DDA54E7269313938CF5951197534647F7105C2A801413060D812C4759E4` |
| V9 | -716747109 | `643893F63620EF4C45C7F8A4E265EE120171B7527B67101E5F77DE904CE1F1A8` |
| V10 | -15985656 | `BF65C1D9F6B01D88205CF0AC555410F7007A6B064BF3266FD08D970F00203DC0` |
| V11 | -304100141 | `E94FD65A533398D8781478CFFE6787F0B04B0C5DBC4FB174096983DF9CCB0696` |
| V12 | -1447849604 | `AD3263D71A125F2FC075E154CE29BE00E785DBE37C200A03B9C450E318B9983D` |

仓库中没有 V13。

## 4. 逐步部署命令及执行顺序

以下命令全部假定已经获得单独部署授权，并且第 3 节前置条件已经满足。现在不要执行。

每完成一个阶段，把实际输出写入发布记录。口令、Token、邀请明文令牌和 `Authorization` 头不得写入记录。每个阶段结束后设人工确认点。没有确认，不得进入下一阶段。

工作目录除特别说明外，备份命令在仓库根目录执行，Compose 命令在 `D:\enterprise-agent\deploy` 执行。PowerShell 中 `docker --format` 使用单引号。

### 阶段 A：部署前保护

#### A1. 只读核对 Git 和构建源

在 `D:\enterprise-agent` 执行：

```powershell
git rev-parse --abbrev-ref HEAD
git rev-parse HEAD
git rev-parse origin/main
git status
```

预期：

- 分支为 `main`。
- `HEAD` 为审查人书面接受的提交，且该提交包含成员管理 Java 包、前端成员页、路由和侧栏入口。
- 成员管理源码没有未提交改动。
- 若工作区出现与成员管理无关的源码改动，停止。
- 文档未跟踪本身不进入 Java / 前端镜像，但必须记录。

证据：上述命令输出。本次方案编制时，P4 尚未满足。

#### A2. 只读核对容器、端口和启动时间

```powershell
docker ps -a --filter name=day119accept
docker inspect day119accept-postgres-1 --format 'status={{.State.Status}} started={{.State.StartedAt}} image={{.Image}}'
docker inspect day119accept-redis-1 --format 'status={{.State.Status}} started={{.State.StartedAt}}'
docker inspect day119accept-minio-1 --format 'status={{.State.Status}} started={{.State.StartedAt}}'
docker inspect day119accept-java-1 --format 'status={{.State.Status}} started={{.State.StartedAt}} image={{.Image}}'
docker inspect day119accept-python-1 --format 'status={{.State.Status}} started={{.State.StartedAt}} image={{.Image}}'
docker inspect day119accept-frontend-1 --format 'status={{.State.Status}} started={{.State.StartedAt}} image={{.Image}}'
docker image inspect enterprise-agent-java:day119 --format 'java={{.Id}} created={{.Created}}'
docker image inspect enterprise-agent-frontend:day119 --format 'frontend={{.Id}} created={{.Created}}'
docker image inspect enterprise-agent-python:day119 --format 'python={{.Id}} created={{.Created}}'
```

预期：

- 六个长驻容器均为 running / healthy。
- 发布端口仍为 `55721`、`56521`、`19021/19022`、`18080`、`18081`。
- `day119accept-java-1` 的镜像 ID 等于当时的 `enterprise-agent-java:day119`。
- `day119accept-frontend-1` 的镜像 ID 等于当时的 `enterprise-agent-frontend:day119`。
- `business-migrate`、`agent-migrate` 没有在运行。
- 三个数据卷 CreatedAt 仍为 `2026-12-07T01:55:39Z`。

同时记录健康探测：

```powershell
docker exec day119accept-java-1 curl -fsS http://127.0.0.1:8080/actuator/health
docker exec day119accept-frontend-1 wget -q -O /dev/null http://127.0.0.1/
```

宿主机也可探测 `http://127.0.0.1:18080/actuator/health` 和 `http://127.0.0.1:18081/`。

再确认当前运行包还没有成员管理：

- 从 Java 容器复制 `/app/app.jar` 后列出条目。Java 镜像没有 `jar` 或 `unzip`。预期含邀请类，不含 `com/example/enterprise/member/MemberController.class`。
- 列出前端 `/usr/share/nginx/html/assets`，检查当前 JS 包含 `/invitations`，不含 `/api/v1/members` 和「成员管理」。

若运行中包已经含成员管理，停止并重新评估，不要重复发布。

证据：容器 ID、镜像 ID、StartedAt、健康检查结果。这些值是后续「未误重启」的对照基线。

#### A3. 只读核对数据库名称、迁移版本、授权和关键数据数量

口令留在容器环境中，不出现在命令行。查询不要选择 `password_hash`。

```powershell
@'
SELECT current_database() AS db, current_user AS db_user, current_setting('server_version') AS version;
SELECT extversion FROM pg_extension WHERE extname = 'vector';
SELECT version, description, checksum, installed_by, success
FROM business.flyway_schema_history
ORDER BY installed_rank;
SELECT COUNT(*) AS history_rows, BOOL_AND(success) AS all_success
FROM business.flyway_schema_history;
SELECT version FROM business.flyway_schema_history WHERE success ORDER BY installed_rank;
SELECT to_regclass('business.employee_invitation') AS invitation_table,
       to_regclass('business.employee_invitation_audit') AS invitation_audit_table;
SELECT column_name
FROM information_schema.columns
WHERE table_schema = 'business' AND table_name = 'app_user'
  AND column_name IN ('status', 'token_version')
ORDER BY column_name;
SELECT version FROM agent.schema_migrations ORDER BY version;
SELECT COUNT(*) AS tenants FROM business.tenant;
SELECT COUNT(*) AS users FROM business.app_user;
SELECT COUNT(*) AS roles FROM business.role;
SELECT COUNT(*) AS role_permissions FROM business.role_permission;
SELECT COUNT(*) AS user_roles FROM business.user_role;
SELECT COUNT(*) AS contracts FROM business.contract;
SELECT COUNT(*) AS stored_files FROM business.stored_file;
SELECT COUNT(*) AS knowledge_documents FROM agent.knowledge_document;
SELECT COUNT(*) AS invitations FROM business.employee_invitation;
SELECT code, status FROM business.tenant ORDER BY code;
SELECT t.code,
       BOOL_OR(r.code = 'contract_manager') AS has_contract_manager,
       BOOL_OR(r.code = 'approver') AS has_approver
FROM business.tenant t
LEFT JOIN business.role r ON r.tenant_id = t.id
GROUP BY t.code
ORDER BY t.code;
SELECT grantee, table_name, privilege_type
FROM information_schema.role_table_grants
WHERE table_schema = 'business'
  AND grantee = 'business_app'
  AND table_name IN ('app_user', 'user_role', 'role', 'role_permission')
ORDER BY table_name, privilege_type;
SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'business'
  AND c.relname IN ('app_user', 'role', 'user_role', 'role_permission', 'employee_invitation')
ORDER BY c.relname;
'@ | docker exec -i day119accept-postgres-1 psql -U day119_admin -d day119_accept -v ON_ERROR_STOP=1 -P pager=off
```

`day119_admin` 是超级用户且 `BYPASSRLS`，只用于跨租户清点，不代表 `business_app` 的可见范围。

进入备份前必须同时满足：

- `current_database()` 为 `day119_accept`。
- PostgreSQL 主版本为 16。
- Flyway 成功版本恰好是 1 至 12，共 12 行，`installed_by` 都是 `business_migrator`。
- V1–V12 校验和与第 3.2 节一致。
- 没有 `success = false` 的历史行。
- 邀请表存在。
- `app_user.status` 和 `app_user.token_version` 存在。
- Agent 迁移仍为 `001`–`009`。
- 五个既有租户都在，且每个租户都有 `contract_manager` 和 `approver`。
- `business_app` 对 `app_user` 有 `SELECT` 和 `UPDATE`，对 `user_role` 有 `SELECT`、`INSERT`、`DELETE`。
- `app_user`、`role`、`user_role`、`role_permission` 仍启用并强制 RLS。
- 若计数与 2026-12-24 邀请验收后记录不同，以当日实测为准，写入记录，并请审查人确认是否继续。

若库名不是 `day119_accept`，或 Flyway 不是成功的 V1–V12，立即停止。不要迁移，不要部署应用。

确认正式进程角色。只看变量是否已设置，不打印变量值：

```powershell
docker exec day119accept-java-1 sh -c 'printf "profile=%s user_set=%s migrator_set=%s\n" "$SPRING_PROFILES_ACTIVE" "${BUSINESS_APP_PASSWORD:+yes}" "${BUSINESS_MIGRATOR_PASSWORD:+yes}"'
```

预期：`profile=prod`，`user_set=yes`，`migrator_set` 为空。

#### A4. 钉住当前 Java 和前端镜像

构建会移动 `enterprise-agent-java:day119` 和 `enterprise-agent-frontend:day119`。先钉住当前镜像：

```powershell
docker tag enterprise-agent-java:day119 enterprise-agent-java:day119-pre-member
docker tag enterprise-agent-frontend:day119 enterprise-agent-frontend:day119-pre-member
docker image inspect enterprise-agent-java:day119-pre-member --format '{{.Id}}'
docker image inspect enterprise-agent-frontend:day119-pre-member --format '{{.Id}}'
```

预期：两个回滚标签的 ID 分别等于 A2 记录的当前运行镜像 ID。`docker tag` 不重建容器。

若本地已存在同名回滚标签，停止，改用审查人指定的新标签名。不要覆盖来历不明的旧标签。不要复用 `day119-pre-invitation` 作为本次回滚标签，因为那是邀请部署前的旧镜像，不含当前已验收的邀请功能。

Python 本次不重建，不必新建 Python 回滚标签。仍须记录当前 Python 镜像 ID 和 StartedAt。

#### A5. 生成部署当日最新备份并校验 SHA-256

确认 A3 通过后，在 `D:\enterprise-agent` 执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\backup\backup-postgres.ps1 -Database day119_accept -OutputDir D:\WindowsTemp\day119accept-pre-member-backup -Container day119accept-postgres-1 -User day119_admin
```

预期输出包含 `BACKUP_OK`、`database=day119_accept`、`format=custom`、`result=success`，以及新的 `path=`、`size_bytes=`、`sha256=`。

然后复核：

```powershell
Get-FileHash -LiteralPath '<A5输出的path>' -Algorithm SHA256
Get-Content -LiteralPath '<A5输出的sha256_file>'
Get-FileHash -LiteralPath 'D:\WindowsTemp\day119accept-pre-invitation-backup\day119_accept-20261224-111515.dump' -Algorithm SHA256
Get-FileHash -LiteralPath 'D:\WindowsTemp\day119accept-v9-current-backup\day119_accept-20261223-133801.dump' -Algorithm SHA256
Get-FileHash -LiteralPath 'D:\WindowsTemp\day119accept-v9-backup\day119_accept-pre-v9.dump' -Algorithm SHA256
```

预期：

- 新文件 SHA-256 与旁路文件一致。
- 新文件大小大于 0，文件头为 `PGDMP`。
- 邀请部署前备份 SHA-256 仍为 `114E603C0E492D64AA86C386C61196A704DA5878F54F67CF81CA7B92BA6872DE`。
- 2026-12-23 V9 备份 SHA-256 仍为 `10F2108697F739EDF82DEA9E0AC99FC32AF0901202964965FC7CE22474C4893F`。
- 历史 dump SHA-256 仍为 `1FE2451C23792B87ADA2244F39B8E01FD4AEA3E322971EA68080D2D022B31732`。

备份失败，或旧备份被改动，立即停止。不得继续构建。

#### A6. 独立恢复部署当日备份

部署当日新备份必须能恢复，才能作为回滚依据。

恢复必须在独立 PostgreSQL 实例进行：

- 新建容器、新建卷、Docker `bridge` 网络。
- 不加入 `day119accept` 网络。
- 不挂载 `day119accept_postgres-data`。
- 不复用 `phase2-v9-current-restore-data`、`phase2-restore-verify-data`、`day119accept-pre-invitation-restore-data`。
- 镜像使用 `pgvector/pgvector:0.8.7-pg16`。
- 恢复前预创建 `business_migrator`、`business_app`、`agent_migrator`、`agent_app`。
- 恢复目标库使用新库名，例如 `day119_accept_premember_restore`。
- 恢复命令使用 `pg_restore -U <临时管理账号> -d <恢复库> --verbose`。
- 管理口令只用于临时实例，不写入发布记录。

建议但须审查人确认的隔离实例身份：

| 项 | 建议值 |
| --- | --- |
| 容器 | `day119accept-pre-member-restore-pg` |
| 数据卷 | `day119accept-pre-member-restore-data` |
| 主机端口 | `127.0.0.1:55683` |
| 恢复库 | `day119_accept_premember_restore` |

主机端口必须避开已占用或历史出现过的端口，包括 `5432`、`55640`、`55680`、`55681`、`55682`、`55721`。仓库中没有独立 restore 脚本。临时容器名、卷名、主机端口和 `docker run` 完整参数，执行前由审查人确认。

恢复后只读核对：

- 可连接恢复库。
- PostgreSQL 16，`vector` 存在。
- Flyway 成功版本为 1 至 12。
- 邀请表存在。
- 租户、用户、角色、角色权限、用户角色、合同、存储文件、知识文档、邀请计数与 A3 一致。
- `app_user`、`role`、`user_role`、`role_permission` 仍启用并强制 RLS。
- 恢复后源 dump 的 SHA-256 不变。

核对完成后停止临时容器，保留卷。不要把任何 dump 恢复到 `day119_accept`。

独立恢复失败则停止，不得进入构建。

#### A7. 阶段 A 结束时的环境保持

备份和只读查询之后，再次记录六个长驻容器的 StartedAt。它们必须与 A2 相同。Java、前端、Python、PostgreSQL、Redis、MinIO 都不应被本次保护步骤重启。

**人工确认 A1–A7 后，才允许阶段 B。**

### 阶段 B：构建含成员管理的 Java 镜像，但先不替换运行中的 Java

`java` 服务没有 `build:`。官方构建命令：

```powershell
cd D:\enterprise-agent\deploy
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml build business-migrate
```

只构建 `business-migrate` 以生成新的 `enterprise-agent-java:day119`。不要构建 Python 或前端，不要启动服务，不要运行 `business-migrate`。

若官方构建失败，立即停止，记录日志，等待审查人决定。不要自行改 Dockerfile，不要自行改用宿主机 JAR 覆盖。

构建后立刻核对：

```powershell
docker image inspect enterprise-agent-java:day119 --format '{{.Id}}'
docker image inspect enterprise-agent-java:day119-pre-member --format '{{.Id}}'
docker inspect day119accept-java-1 --format '{{.Image}} {{.State.StartedAt}}'
```

预期：

- 新标签 ID 不同于 `enterprise-agent-java:day119-pre-member`。
- 运行中 `day119accept-java-1` 仍使用 A2 记录的旧镜像 ID，StartedAt 未变。

然后从新镜像创建临时容器或使用 `docker create` 取出 `/app/app.jar`，确认包含：

- `com/example/enterprise/member/MemberController.class`
- `MemberService.class`
- `MemberRepository.class`
- 邀请类仍在
- `db/migration/V1` 至 `V12` 仍在
- 没有 `V13`

该核对不得启动会连接 `day119_accept` 的新 Java 进程。临时容器核对完成后删除该临时容器，但不要删除镜像，不要动运行中的 `day119accept-java-1`。

**人工确认新 Java 镜像内容正确，且运行中 Java 仍是旧容器后，才允许阶段 C。**

### 阶段 C：本发布不执行数据库迁移

成员管理没有新的 `V*.sql`。本阶段只做确认，不运行迁移。

```powershell
docker ps -a --filter name=day119accept-business-migrate
```

然后重复 A3 中的 Flyway 版本列表查询。

预期：

- 不执行 `docker compose up business-migrate`。
- 不执行宿主机 `spring-boot:run` 的 migrate profile。
- Flyway 仍为 12 行，版本 1 至 12 全部成功。
- 租户、用户、角色、合同、邀请计数与 A3 相同。

若发现有人已经运行了迁移，或历史行数变化，立即停止。

**人工确认阶段 C 后，才允许阶段 D。**

### 阶段 D：应用更新

#### D1. 重建 Java

```powershell
cd D:\enterprise-agent\deploy
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml up -d --no-deps --no-build java
```

`--no-deps` 使这次重建不拉起 `agent-migrate`，也不重建 Python。`--no-build` 使用阶段 B 已构建的镜像。不要对未点名的服务执行 `up`。

确认：

```powershell
docker inspect day119accept-java-1 --format '{{.Image}} {{.State.Status}} {{.State.StartedAt}}'
docker exec day119accept-java-1 curl -fsS http://127.0.0.1:8080/actuator/health
docker logs day119accept-java-1 --since 10m
```

预期：

- 容器镜像 ID 等于阶段 B 的新镜像。
- 健康检查成功，正文含 `"status":"UP"`。
- 启动日志有「business schema 兼容，未执行迁移」。
- 日志没有「数据库未完成迁移」。
- 检索日志时不复制 Token。

同时确认：

- `day119accept-python-1`、`day119accept-postgres-1`、`day119accept-redis-1`、`day119accept-minio-1` 的 StartedAt 仍是阶段 A 的值。
- 前端此时仍是旧页面。旧前端继续把 `/api/` 转到 Java。

用旧前端做一次不记录 Token 的登录探测，只记录 HTTP 状态。再用不记录 Token 的方式确认未登录 `GET /api/v1/members` 返回 401。登录失败则不要发布前端，转入第 7 节。

从新 Java 容器复制 `/app/app.jar`，确认成员管理类仍在。

**人工确认 Java 健康且旧容器已被新镜像替换后，才进入前端发布。**

#### D2. 构建并重建前端

Java 验收通过后再构建前端。不要同时构建 Java 或 Python。

```powershell
cd D:\enterprise-agent\deploy
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml build frontend
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml up -d --no-deps --no-build frontend
```

记录新的 `enterprise-agent-frontend:day119` 镜像 ID。`day119accept-frontend-1` 必须使用这个新 ID。旧 ID 保留在 `enterprise-agent-frontend:day119-pre-member`。

确认：

```powershell
docker inspect day119accept-frontend-1 --format '{{.Image}} {{.State.Status}} {{.State.StartedAt}}'
docker exec day119accept-frontend-1 wget -q -O /dev/null http://127.0.0.1/
docker exec day119accept-frontend-1 sh -c 'ls /usr/share/nginx/html/assets'
```

在容器内检查当前 JS 包是否包含 `/members`、`/api/v1/members`、`成员管理`、`无权管理成员`，并仍包含 `/invitations` 和 `/invite`。`/members`、`/invitations`、`/invite` 应返回 HTTP 200。

浏览器入口：`http://127.0.0.1:18081/`。登录页：`http://127.0.0.1:18081/login`。

#### D3. 明确不更新的服务

必须保持不动：

- `day119accept-python-1`
- `day119accept-postgres-1`
- `day119accept-redis-1`
- `day119accept-minio-1`
- 数据卷 `day119accept_postgres-data`、`day119accept_redis-data`、`day119accept_minio-data`

必须保持退出、不得因本次发布而运行：

- `day119accept-business-migrate-1`
- `day119accept-agent-migrate-1`
- `day119accept-minio-init-1`

需要重建的只有：

- `day119accept-java-1`
- `day119accept-frontend-1`

需要更新的镜像只有：

- `enterprise-agent-java:day119`
- `enterprise-agent-frontend:day119`

阶段 D 结束后再次记录六个长驻容器。只有 Java 和前端的容器 ID / StartedAt 允许变化。三个数据卷 CreatedAt 必须仍为 `2026-12-07T01:55:39Z`。

## 5. 如何避免影响已有合同、租户和用户数据

成员管理发布不改表结构，也不跑迁移。保护已有数据的具体做法：

1. 发布前对当前 `day119_accept` 做 custom dump，并在独立实例恢复验证。旧 V9 dump 只保留，不覆盖，也不当作当前回滚点。
2. 不重建 PostgreSQL 容器，不更换、不删除 `day119accept_postgres-data`。
3. 不运行 `business-migrate` 或 `agent-migrate`。Java 正式进程使用 `BusinessSchemaGuard`，只检查历史，不执行迁移。
4. 只重建 Java 和前端。合同文件对象仍留在原 MinIO 卷，会话相关 Redis 数据仍留在原 Redis 卷。
5. 成员管理接口不删除 `app_user`，不删除合同，不删除邀请。停用只改目标员工的 `status` 和 `token_version`。
6. 部署后验收默认只读打开成员列表、邀请页和合同列表。不改原有演示账号，不上传新合同，不调用真实模型审查。
7. 若必须验证停用，只针对审查人指定的新建测试员工。停用后该员工不能登录，但用户行和角色行仍保留。
8. 查询验收库时不选择 `password_hash`，不打印 Token。
9. 禁止把 `phase2_it` 或任何恢复库的数据导回 `day119_accept`。
10. 禁止 `docker compose down -v`、volume rm 和 prune。

发布过程中，旧 Java 在新镜像构建完成前继续服务。构建标签变化本身不影响正在运行的容器。只有 D1 / D2 的 `up --no-deps --no-build` 会替换对应应用容器。替换窗口内，对应入口会短暂不可用；PostgreSQL、Redis、MinIO 和 Python 保持原进程。

## 6. 失败停止条件

出现下列任一情况，立即停止后续步骤。不临时改密钥，不手工改 Flyway 历史，不跑迁移，不把备份恢复到验收库。

- 第 3 节任一前置条件未满足。
- 引擎或容器状态与阶段 A 预检要求不符。
- 当前库不是 `day119_accept`，或 Flyway 不是恰好成功的 V1–V12。
- `business_app` 缺少更新 `app_user` 或替换 `user_role` 所需授权。
- 任一既有租户缺少 `contract_manager` 或 `approver`。
- 部署当日备份失败，SHA-256 不一致，或旧备份被改动。
- 部署当日备份独立恢复失败。
- 官方 Java 或前端镜像构建失败，或新镜像缺少成员管理类 / 页面字符串。
- 构建后发现 `day119accept-java-1` 或 `day119accept-frontend-1` 已被提前替换。
- 发现 `business-migrate` 或 `agent-migrate` 被运行。
- 新 Java 不健康，或日志出现「数据库未完成迁移」。
- 管理员无法登录。
- 新前端不健康，或包内没有成员管理页面。
- Python、PostgreSQL、Redis、MinIO 的 StartedAt 在发布中发生变化。
- 发现命令作用到了 `enterprise`、`day119_memory_grant_accept`、`phase2_it` 或其他非目标库。
- 第 8 节任一项失败。

## 7. 回滚及数据保护方案

### 7.1 构建前失败

包括预检失败、备份失败、独立恢复失败。

处理：保持原环境不变。不构建，不重建 Java / 前端。

### 7.2 镜像构建失败，或构建后应用尚未替换

处理：保持运行中容器不变。若已经移动了镜像标签，把 `enterprise-agent-java:day119` 和 `enterprise-agent-frontend:day119` 指回 `day119-pre-member`，但不要重建仍在使用旧镜像 ID 的运行容器。

```powershell
docker tag enterprise-agent-java:day119-pre-member enterprise-agent-java:day119
docker tag enterprise-agent-frontend:day119-pre-member enterprise-agent-frontend:day119
```

### 7.3 应用部署失败

成员管理没有数据库结构变更。优先回退应用镜像。

- 仅 Java 失败、前端尚未发布：把 Java 标签指回 `enterprise-agent-java:day119-pre-member`，再执行  
  `docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml up -d --no-deps --no-build java`。  
  旧 Java 含邀请功能，不含成员管理。库仍为 V12，旧 Java 可以启动。
- Java 已成功、前端失败：保持新 Java，把前端标签指回 `enterprise-agent-frontend:day119-pre-member`，只重建 frontend。旧前端没有成员管理页，但登录、邀请和合同列表应仍可用。
- Java 和前端都已替换后失败：两个标签都指回 `day119-pre-member`，再分别 `up -d --no-deps --no-build java` 和 `frontend`。

回退应用不会撤销已经发生的成员管理写入。若验收中已经改过角色或停用过测试员工，这些行会保留。回退前先只读记录这些变化，再决定是否需要数据修复。数据修复必须单独批准，不得用旧 dump 直接覆盖验收库。

回退后确认：

- Java / 前端镜像 ID 回到 A2 记录值。
- `/actuator/health` 为 `UP`，前端首页 200。
- 管理员仍可登录，邀请页和合同列表可用。
- Flyway 仍为 V12。
- Python、PostgreSQL、Redis、MinIO 的 StartedAt 仍与阶段 A 相同。若它们被误重启，先记录，不要为了对齐时间而再次重启数据服务。

### 7.4 恢复部署当日数据库备份

恢复旧备份是最后手段，必须单独批准。禁止自动回滚，禁止在未批准时把任何 dump 恢复到 `day119_accept`。

成员管理发布本身不应改库结构。只有在出现无法用应用回退处理的数据损坏，或审查人认定必须回到发布前数据状态时，才考虑恢复 A5 的当日备份。

如果审查人决定恢复，必须先书面确认会丢失这些数据：

- 备份完成之后、恢复之前写入验收库的全部数据。
- 发布后新建的测试员工、邀请、合同或其他业务写入。
- 发布后发生的角色调整、停用和 `token_version` 变化。
- Redis 会话和 MinIO 对象不在该数据库 dump 中。只恢复数据库不会自动恢复对象存储。

恢复前必须另定维护窗口和数据保护方案，至少包括：

1. 宣布验收环境停止写入。
2. 再做一份恢复前的当前库备份，证明“即将被覆盖的发布后状态”也被保存。
3. 记录恢复将丢失的用户、邀请、合同和成员状态变化。
4. 确认恢复目标只能是验收库，且执行人、批准人和回退负责人明确。
5. 恢复后只读核对 Flyway 回到该份备份对应的 V12，关键计数回到备份时状态。
6. 应用镜像回到与该数据状态匹配的版本。若恢复的是成员管理发布前备份，应用应回到 `day119-pre-member`。
7. 通知使用该环境做过验收的人员：备份之后写入的验收数据会消失。

自定义 dump 不含角色口令。恢复到原验收实例时，现有数据库角色保持不变。不要为了恢复去重建 `day119accept_postgres-data`。不要恢复 2026-12-24 的 V9 dump 来处理成员管理发布失败，因为那会丢掉已经验收的邀请结构和邀请验收数据。

## 8. 部署后健康检查和最小验收

按第 1.7 节执行。建议顺序：

1. 记录六个长驻容器的镜像 ID、StartedAt、健康状态和三个数据卷 CreatedAt。
2. Java `/actuator/health`、前端 `/`、`/login`、`/members`、`/invitations`。
3. 只读确认 Flyway 仍为 V1–V12，关键计数与 A3 相比没有意外减少。
4. 管理员登录。
5. 成员管理页可见，列表只含当前租户。
6. 普通员工无成员管理菜单，直接访问显示无权且保持登录。
7. 员工邀请页和合同列表可用。
8. 未登录成员接口 401。
9. 若审查人指定了测试员工，再验证改角色和停用；否则本次最小验收不做写操作。

验收记录不得包含密码、JWT、邀请令牌或数据库口令。

## 9. 风险和观察项

1. 当前 Docker Engine 未运行，执行日必须先恢复到可核对状态。恢复引擎和 `docker start` 原数据容器需要单独授权。
2. 成员管理代码尚未提交。从脏工作区直接构建，会把未进入 `main` 的源码打进镜像，事后难以用 `HEAD` 复现。
3. `/api/v1/identity/users` 仍对任意已登录用户开放。这是设计已记录的既有缺口，成员管理不依赖它。
4. 角色调整后旧 JWT 仍有效，权限按数据库立即变化。
5. 第一版不能重新启用员工。
6. 授予 `tenant_admin` 时，隔离验收观察到 HTTP 400 消息为「请求参数不合法」，与设计文案「成员角色不合法」不完全相同。角色不会被改写。
7. `archive_mode` 历史值为 `off`。本次未能复核。
8. 最新可用 dump 仍是邀请部署前 V9 备份。
9. 2026-12-24 邀请验收留下的测试账号和邀请记录，本次未连库复核是否仍在。
10. 官方 Java 镜像构建依赖构建期下载 Maven 依赖，存在超时风险。

## 10. 本次未执行事项

- 没有启动 Docker Desktop 或任何容器。
- 没有读取当前运行镜像、容器 ID 或数据库。
- 没有执行备份或恢复。
- 没有构建镜像。
- 没有部署。
- 没有提交或推送 Git。
- 没有读取 `deploy/stack.env`、`.env` 或其它秘密文件。

方案编制完成后停止，等待下一步指令。
