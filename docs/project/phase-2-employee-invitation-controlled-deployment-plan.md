# Phase 2 · 员工邀请验收环境受控部署方案

编制时间：2026-12-23 15:27–15:45（Asia/Shanghai）  
实际部署记录更新时间：2026-12-24 11:15–11:27（Asia/Shanghai）

第 1–10 节保留 2026-12-23 的方案编制和只读核查。当时没有执行迁移、备份、构建或部署。2026-12-24 已按单独部署任务，在现有 `day119accept` 上完成受控部署和真实验收。实际结果见第 11 节。本次没有提交或推送 Git，没有读取或输出秘密配置。

## 最终结论

**部署成功。**

2026-12-24 已将员工邀请功能部署到现有 `day119accept`。页面入口已可见，真实员工邀请闭环已完成，原有验收数据保持安全。

- 页面入口是否已可见：是。租户管理员登录后可以看到「员工邀请」菜单，并打开 `/invitations`。
- 是否完成真实员工邀请闭环：是。管理员创建邀请后，受邀员工通过真实邀请链接接受邀请，进入租户 `day119`，并分别获得 `contract_manager` 或 `approver`。
- 数据是否保持安全：是。原有 5 个租户、7 个用户、35 份合同、24 个存储文件、14 份知识文档仍在。数据卷 `day119accept_postgres-data` 仍是 `2026-12-07T01:55:39Z`。没有把任何 dump 恢复到 `day119_accept`。
- 仍需人工处理的事项：本地 `main` 仍领先 `origin/main` 2 个提交，尚未推送；本次验收测试账号和邀请记录仍保留在验收库；独立恢复容器已停止，卷保留待人工决定是否清理；合同上传和真实模型审查本次没有执行。

构建成功和服务启动成功没有单独作为验收结论。

## 1. 当前环境核查结果

核查时间：2026-12-23 15:27 之后（Asia/Shanghai）

本次只读。没有启动 Docker Desktop，没有 `docker start`，没有连接数据库。历史报告中的健康状态没有直接沿用为本次实测结果。

### 1.1 本次实测

| 项 | 本次实际结果 |
| --- | --- |
| Docker Client | 29.9.2，context `desktop-linux` |
| Docker Engine | 无法连接。`npipe:////./pipe/dockerDesktopLinuxEngine` 不存在 |
| Docker Desktop 进程 | 未发现 `Docker Desktop`、`com.docker.backend`、`com.docker.service` |
| Docker Desktop 安装路径 | `C:\Users\kongmo\AppData\Local\Programs\DockerDesktop\Docker Desktop.exe` 存在 |
| `http://127.0.0.1:18080/actuator/health` | 无法连接到远程服务器 |
| `http://127.0.0.1:18081/` | 无法连接到远程服务器 |
| `127.0.0.1:55721` | 无法连接到远程服务器 |
| `day119accept` 容器状态 | 未能读取 |
| PostgreSQL / Java / 前端当前版本 | 未能读取 |
| 数据库名是否仍为 `day119_accept` | 未能读取 |
| Flyway 是否仍为 V9 | 未能读取 |
| V10、V11、V12 是否尚未执行 | 未能读取 |

与 2026-12-23 13:39 备份验证报告不一致：当时记录验收栈六个长驻容器仍在运行。本次引擎未运行，业务端口不可达。按任务要求记录实际状态，没有修复，没有启动引擎或容器。

### 1.2 最近一次已记录的验收环境状态

以下内容来自 `docs/project/phase-2-database-backup-restore-verification.md` 在 2026-12-23 13:36–13:39 的记录，以及同日更早的只读部署准备报告。它们是最近一次成功连上环境时的事实，**不是本次实测**。部署执行前必须重新核对。

| 项 | 2026-12-23 13:36–13:39 记录 |
| --- | --- |
| Compose 项目 | `day119accept` |
| Compose 文件 | `deploy/docker-compose.stack.yml` |
| 环境文件 | `deploy/stack.env`（不打印、不提交） |
| Postgres 容器 | `day119accept-postgres-1`，healthy |
| 数据卷 | `day119accept_postgres-data`，CreatedAt `2026-12-07T01:55:39Z` |
| 发布端口 | PostgreSQL `127.0.0.1:55721`，Redis `56521`，MinIO `19021/19022`，Java `18080`，前端 `18081` |
| PostgreSQL 启动时间 | `2026-12-22T08:37:06.586837208Z` |
| 服务端版本 | PostgreSQL 16.15，`vector` 0.8.7 |
| 当前库 | `day119_accept` |
| 业务 Flyway | V1–V9，9 行，全部成功 |
| Agent 迁移 | `001`–`009` |
| 邀请表 | 不存在 |
| 租户 / 用户 / 角色 / 角色权限 | 5 / 7 / 7 / 45 |
| 合同 / 存储文件 / 知识文档 | 35 / 24 / 14 |
| 租户编码 | `day119`、`day120x`、`day121`、`day121x`、`reg-7c1365e375e64b478a1c597f28cc77f7` |

同日 09:38–09:41 的部署准备报告记录的运行镜像，本次未能复核，部署当日必须重测：

| 服务 | 当时镜像 | 当时镜像 ID |
| --- | --- | --- |
| Java | `enterprise-agent-java:day119` | `sha256:c4a405efffa4c4472c42cd665458b06a638a7aed7c13ba169571d4ba65081784` |
| 前端 | `enterprise-agent-frontend:day119` | `sha256:f1e36ddea36706f1019cda3a0c6c6ab67bd90d3134978e560d40580aae64824c` |
| Python | `enterprise-agent-python:day119` | `sha256:b3e44c8cffedbd9266f1f20bfa8a75b97d56d9522898bc0cccfba822d15472f2` |

当时 Java 包只有 V1–V9，没有邀请类。前端资源为 `index-QllfMP_7.js` 和 `index-DDvDeO1V.css`，包内没有邀请页面字符串。

### 1.3 仓库实现与运行环境的关系

员工邀请代码已在本地提交 `920698e`。提交 `920698e` 相对 `6918565` 的文件清单包含 Java 邀请包、V10–V12、前端邀请页和项目文档。没有 Python 源码，没有改 `deploy/docker-compose.stack.yml`。

含 V10–V12 的新 Java 进程由 `BusinessSchemaGuard` 要求历史包含 classpath 中全部 `V*.sql` 版本。把新 Java 直接换到仍为 V9 的库上，进程会因“数据库未完成迁移”拒绝启动。旧 Java 只要求历史包含 V1–V9；`containsAll` 允许库中出现更新版本。因此迁移成功后、新 Java 重建前，旧 Java 可以继续服务。

正式迁移入口是 Compose 服务 `business-migrate`。它与 Java 正式进程共用镜像标签 `enterprise-agent-java:day119`。`application-migrate.yml` 固定用户名为 `business_migrator`，口令来自 `BUSINESS_MIGRATOR_PASSWORD`。Java 正式进程使用 `business_app`，Compose 不向 Java / Python 注入迁移口令。

## 2. Git 和备份资产状态

### 2.1 Git

本次实测：

| 项 | 实际值 |
| --- | --- |
| 当前分支 | `main` |
| `HEAD` | `920698e54779708b997ced7ab04da25e6d468c90` |
| 最新提交说明 | `feat: add phase 2 employee invitation` |
| `origin/main` | `6918565987ad57af531aae00904998914c849109` |
| 相对远程 | `main` 领先 `origin/main` 1 个提交 |
| 已跟踪文件改动 | 无 |
| 未跟踪文件 | `deploy/backup/`，`docs/project/phase-2-database-backup-restore-verification.md` |

核对结论：

- 当前分支是 `main`。
- 最新提交是 `920698e`。
- `origin/main` 仍停留在预期基线 `6918565`。
- 备份脚本和备份验证报告尚未提交。
- 除上述未跟踪文件外，没有其他未提交改动。

本次没有提交，没有推送。

### 2.2 当前 V9 备份

本次对备份文件做了只读核对。没有重新执行备份，没有覆盖任何现有备份。

正式恢复验证使用的当前库备份：

| 项 | 报告值 | 本次实测 |
| --- | --- | --- |
| 路径 | `D:\WindowsTemp\day119accept-v9-current-backup\day119_accept-20261223-133801.dump` | 文件存在 |
| 大小 | 1,314,709 字节 | 1,314,709 字节 |
| 文件时间 | 2026-12-23 13:38:01 | 2026-12-23 13:38:01 |
| SHA-256 | `10F2108697F739EDF82DEA9E0AC99FC32AF0901202964965FC7CE22474C4893F` | 相同 |
| 旁路文件 | `day119_accept-20261223-133801.dump.sha256` | 内容与上述 SHA-256 一致 |
| 文件头 | `PGDMP` | `PGDMP` |

同目录重复执行产生的第二份备份：

| 项 | 报告值 | 本次实测 |
| --- | --- | --- |
| 路径 | `D:\WindowsTemp\day119accept-v9-current-backup\day119_accept-20261223-133813.dump` | 文件存在 |
| 大小 | 1,314,709 字节 | 1,314,709 字节 |
| SHA-256 | `AC4C4333A4F53CB582944555D7875E0292476970875ED042A811BDA5A2A8F476` | 相同 |
| 旁路文件 | 与该 SHA-256 一致 | 一致 |
| 文件头 | custom | `PGDMP` |

历史 V1–V8 备份仍在，内容和校验和未变：

| 项 | 本次实测 |
| --- | --- |
| 路径 | `D:\WindowsTemp\day119accept-v9-backup\day119_accept-pre-v9.dump` |
| 大小 | 164,926 字节 |
| 文件时间 | 2026-12-14 16:31:31 |
| SHA-256 | `1FE2451C23792B87ADA2244F39B8E01FD4AEA3E322971EA68080D2D022B31732` |
| 文件头 | `PGDMP` |

这份历史 dump 对应 V9 之前，不能作为当前库回滚依据。

### 2.3 独立恢复验证报告

`docs/project/phase-2-database-backup-restore-verification.md` 本次已完整阅读。报告记录：

- 当前 V9 备份成功。
- 正式 dump 的 SHA-256 已记录。
- 独立实例 `phase2-v9-current-restore-pg` 恢复成功，`pg_restore` 退出码 0。
- 恢复库 `day119_accept_v9_restore` 的 Flyway 为 V1–V9，核心计数与备份前一致。
- 恢复后重算 SHA-256 与备份文件一致。
- 临时容器在 2026-12-23 13:39:09 停止，卷保留。

本次因 Docker Engine 未运行，没有复核该恢复容器和卷是否仍在。报告本身覆盖了备份、校验、独立恢复和恢复后对照，内容完整。

### 2.4 备份脚本

路径：`deploy/backup/backup-postgres.ps1`。文件存在。本次没有执行该脚本。

已从脚本正文核对的能力：

- 必须指定 `-Database` 和 `-OutputDir`。
- 可通过 `-Container` 走容器内本地套接字，不需要命令行密码。
- 使用 PostgreSQL 原生 `pg_dump`，custom 格式。
- 文件名：`{database}-{yyyyMMdd-HHmmss}.dump`。
- 目标 dump 或对应 `.sha256` 已存在时拒绝覆盖。
- 成功后写入 SHA-256 旁路文件，并再次重算比对。
- 输出路径、大小、数据库版本、Flyway 版本和执行结果。
- 失败返回非零退出码，并删除本次未完成的新文件。
- 不删除旧备份。

2026-12-23 13:38 的两次实际执行已经证明：重复执行会生成新时间戳文件，旧文件大小、时间和 SHA-256 保持不变。

验收环境推荐命令与该次成功命令一致：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\backup\backup-postgres.ps1 -Database day119_accept -OutputDir D:\WindowsTemp\day119accept-v9-current-backup -Container day119accept-postgres-1 -User day119_admin
```

部署当日应改用新的输出目录，避免与已验证的 13:38 文件混放。目录名由执行人指定，但必须在数据卷和仓库之外。建议：

`D:\WindowsTemp\day119accept-pre-invitation-backup`

该目录本次不存在。是否采用此路径，执行前确认。

## 3. 部署前置条件

下列条件全部满足后，才允许进入阶段 A 的变更步骤。任一未满足就停止。

| 编号 | 条件 | 本次状态 |
| --- | --- | --- |
| P1 | 审查人书面授权执行本方案 | 未授权 |
| P2 | Docker Engine 可用，`day119accept` 六个长驻容器恢复到可核对状态 | 本次引擎未运行。恢复步骤见 3.1，须单独授权 |
| P3 | 只读预检确认库名 `day119_accept`、Flyway V1–V9 全部成功、邀请表不存在 | 本次未能复核 |
| P4 | 部署当日新备份成功，SHA-256 已记录，且不覆盖旧备份 | 执行时完成 |
| P5 | 部署当日新备份已在独立 PostgreSQL 16 实例恢复成功，或审查人书面接受“仅依赖 13:38 已恢复备份”的风险 | 待确认 |
| P6 | 本地构建源是 `920698e` 的工作区内容，Java / 前端源码无未提交改动 | 当前满足。执行前重核 |
| P7 | 备份脚本与恢复验证报告的 Git 状态已被审查人接受 | 当前未提交 |
| P8 | 是否必须先把 `920698e` 推送到 `origin/main` | 待确认 |
| P9 | 当前 Java / 前端镜像 ID 已记录，并在移动标签前钉住回滚标签 | 执行时完成 |
| P10 | `deploy/stack.env` 仍可供 Compose 读取。执行人不打印该文件 | 现场确认 |
| P11 | 验收登录账号可用。口令不写入本方案或发布记录 | 待确认 |
| P12 | 第 7 节回滚边界已被审查人接受，尤其是恢复旧备份会丢失的数据 | 待确认 |

### 3.1 引擎恢复边界

本次没有启动 Docker Desktop。若执行日引擎仍不可用，恢复本身需要单独授权，并且必须遵守既有验收栈规则：

- 先确认 Docker Desktop 已提供 Engine。
- PostgreSQL、Redis、MinIO 没有 restart policy，引擎恢复后通常保持退出。只允许 `docker start` 已有容器 `day119accept-postgres-1`、`day119accept-redis-1`、`day119accept-minio-1`。
- 禁止 recreate 这三个容器，禁止 `docker compose down`，禁止删除卷 `day119accept_postgres-data`、`day119accept_redis-data`、`day119accept_minio-data`。
- Java、Python、前端使用 `unless-stopped`，引擎恢复后可能自行起来。起来后先做只读健康检查，不要因此重建它们。
- `business-migrate`、`agent-migrate`、`minio-init` 应保持退出。不要因为恢复引擎而重新运行迁移。

恢复完成后，必须重新执行第 4.1 节只读预检。预检失败则停止。

### 3.2 目标环境

唯一允许的目标：

| 项 | 允许的值 |
| --- | --- |
| 仓库 | `D:\enterprise-agent` |
| Compose 项目 | `day119accept` |
| Compose 文件 | `deploy/docker-compose.stack.yml` |
| 环境文件 | `deploy/stack.env` |
| 业务数据库 | `day119_accept` |
| Postgres 容器 | `day119accept-postgres-1` |
| Java 容器 | `day119accept-java-1` |
| 前端容器 | `day119accept-frontend-1` |
| Python 容器 | `day119accept-python-1` |
| 迁移服务 | `business-migrate` |
| 迁移账号 | `business_migrator` |
| 应用账号 | `business_app` |
| 只读管理查询账号 | `day119_admin` |

禁止把命令指向 Compose 项目 `enterprise-agent`、数据库 `enterprise`、`day119_memory_grant_accept`、`phase2_it`、`it_day104` 或任何 `it_` 库。禁止 `docker compose down`、`docker compose down -v`、prune、volume rm。禁止不带服务名的 `docker compose build` 或 `docker compose up`。

### 3.3 本地迁移脚本指纹

本次按 Flyway 规则重算：UTF-8 逐行、去掉行结束符后做 CRC32，再转为有符号 32 位整数。V1–V9 与 2026-12-23 上午记录的 `day119_accept` 历史校验和一致。V10–V12 尚未在本次连库核对。

| 文件 | Flyway 校验和 | SHA-256 |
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

V12 校验和 `-1447849604` 与 2026-12-22 隔离库 `phase2_it` 的应用记录相同。本次没有连接 `phase2_it`。

## 4. 逐步部署命令及执行顺序

以下命令全部假定已经获得单独部署授权，并且第 3 节前置条件已经满足。现在不要执行。

每完成一个阶段，把实际输出写入发布记录。口令、Token、邀请明文令牌和 `Authorization` 头不得写入记录。每个阶段结束后设人工确认点。没有确认，不得进入下一阶段。

工作目录除特别说明外，备份命令在仓库根目录执行，Compose 命令在 `D:\enterprise-agent\deploy` 执行。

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
- `HEAD` 为 `920698e54779708b997ced7ab04da25e6d468c90`，或审查人书面接受的后续提交。
- Java 邀请源码、V10–V12、前端邀请页没有未提交改动。
- 若工作区出现与邀请无关的源码改动，停止。

证据：上述命令输出。

#### A2. 只读核对容器、端口和启动时间

```powershell
docker ps -a --filter name=day119accept
docker inspect day119accept-postgres-1 --format "status={{.State.Status}} started={{.State.StartedAt}} image={{.Image}}"
docker inspect day119accept-redis-1 --format "status={{.State.Status}} started={{.State.StartedAt}}"
docker inspect day119accept-minio-1 --format "status={{.State.Status}} started={{.State.StartedAt}}"
docker inspect day119accept-java-1 --format "status={{.State.Status}} started={{.State.StartedAt}} image={{.Image}}"
docker inspect day119accept-python-1 --format "status={{.State.Status}} started={{.State.StartedAt}} image={{.Image}}"
docker inspect day119accept-frontend-1 --format "status={{.State.Status}} started={{.State.StartedAt}} image={{.Image}}"
docker image inspect enterprise-agent-java:day119 --format "java={{.Id}} created={{.Created}}"
docker image inspect enterprise-agent-frontend:day119 --format "frontend={{.Id}} created={{.Created}}"
docker image inspect enterprise-agent-python:day119 --format "python={{.Id}} created={{.Created}}"
```

PowerShell 中 `docker --format` 使用单引号。不要引用容器没有的字段。

预期：

- 六个长驻容器均为 running / healthy。
- 发布端口仍为 `55721`、`56521`、`19021/19022`、`18080`、`18081`。
- `day119accept-java-1` 的镜像 ID 等于当时的 `enterprise-agent-java:day119`。
- `day119accept-frontend-1` 的镜像 ID 等于当时的 `enterprise-agent-frontend:day119`。
- `business-migrate`、`agent-migrate` 没有在运行。

同时记录健康探测：

```powershell
docker exec day119accept-java-1 curl -fsS http://127.0.0.1:8080/actuator/health
docker exec day119accept-frontend-1 wget -q -O /dev/null http://127.0.0.1/
```

宿主机也可探测 `http://127.0.0.1:18080/actuator/health` 和 `http://127.0.0.1:18081/`。若宿主机命令行探测失败，以容器内探测和浏览器结果为准，并在记录中注明。

证据：容器 ID、镜像 ID、StartedAt、健康检查结果。这些值是后续“未误重启”的对照基线。

#### A3. 只读核对数据库名称、迁移版本和关键数据数量

口令留在容器环境中，不出现在命令行：

```powershell
@'
SELECT current_database() AS db, current_user AS db_user, current_setting('server_version') AS version;
SELECT extversion FROM pg_extension WHERE extname = 'vector';
SELECT version, description, checksum, installed_by, success
FROM business.flyway_schema_history
ORDER BY installed_rank;
SELECT MAX(version) AS max_version, COUNT(*) AS history_rows, BOOL_AND(success) AS all_success
FROM business.flyway_schema_history;
SELECT to_regclass('business.employee_invitation') AS invitation_table,
       to_regclass('business.employee_invitation_audit') AS invitation_audit_table;
SELECT version FROM agent.schema_migrations ORDER BY version;
SELECT COUNT(*) AS tenants FROM business.tenant;
SELECT COUNT(*) AS users FROM business.app_user;
SELECT COUNT(*) AS roles FROM business.role;
SELECT COUNT(*) AS role_permissions FROM business.role_permission;
SELECT COUNT(*) AS user_roles FROM business.user_role;
SELECT COUNT(*) AS contracts FROM business.contract;
SELECT COUNT(*) AS stored_files FROM business.stored_file;
SELECT COUNT(*) AS knowledge_documents FROM agent.knowledge_document;
SELECT code, status FROM business.tenant ORDER BY code;
'@ | docker exec -i day119accept-postgres-1 psql -U day119_admin -d day119_accept -v ON_ERROR_STOP=1 -P pager=off
```

再核四个历史租户和注册租户的角色：

```powershell
@'
SELECT t.code,
       COUNT(DISTINCT u.id) AS users,
       COUNT(DISTINCT r.id) AS roles,
       COUNT(rp.permission_id) AS role_permissions,
       BOOL_OR(r.code = 'contract_manager') AS has_contract_manager,
       BOOL_OR(r.code = 'approver') AS has_approver
FROM business.tenant t
LEFT JOIN business.app_user u ON u.tenant_id = t.id
LEFT JOIN business.role r ON r.tenant_id = t.id
LEFT JOIN business.role_permission rp ON rp.role_id = r.id
GROUP BY t.code
ORDER BY t.code;
SELECT t.code, r.code, r.id, r.name,
       ARRAY_AGG(p.code ORDER BY p.code) AS permissions
FROM business.tenant t
JOIN business.role r ON r.tenant_id = t.id
JOIN business.role_permission rp ON rp.role_id = r.id
JOIN business.permission p ON p.id = rp.permission_id
GROUP BY t.code, r.code, r.id, r.name
ORDER BY t.code, r.code;
'@ | docker exec -i day119accept-postgres-1 psql -U day119_admin -d day119_accept -v ON_ERROR_STOP=1 -P pager=off
```

`day119_admin` 是超级用户且 `BYPASSRLS`，只用于跨租户清点，不代表 `business_app` 的可见范围。查询不要选择 `password_hash`。

进入备份前必须同时满足：

- `current_database()` 为 `day119_accept`。
- PostgreSQL 主版本为 16。
- Flyway 成功版本恰好是 1 至 9，`installed_by` 都是 `business_migrator`。
- V1–V9 校验和与第 3.3 节一致。
- 没有 `success = false` 的历史行。
- 邀请表不存在。
- Agent 迁移仍为 `001`–`009`。
- 五个既有租户都在。若计数与 13:38 记录不同，以当日实测为准，写入记录，并请审查人确认是否继续。
- `day119`、`day120x`、`day121`、`day121x` 的角色现状写入记录。2026-12-23 上午的记录是这四个租户只有 `tenant_admin`。

若库名不是 `day119_accept`，或 Flyway 已不是 V9，立即停止。不要迁移，不要部署应用。

确认正式进程角色。只看变量是否已设置，不打印变量值：

```powershell
docker exec day119accept-java-1 sh -c 'printf "profile=%s user_set=%s migrator_set=%s\n" "$SPRING_PROFILES_ACTIVE" "${BUSINESS_APP_PASSWORD:+yes}" "${BUSINESS_MIGRATOR_PASSWORD:+yes}"'
```

预期：`profile=prod`，`user_set=yes`，`migrator_set` 为空。

#### A4. 钉住当前 Java 和前端镜像

构建会移动 `enterprise-agent-java:day119` 和 `enterprise-agent-frontend:day119`。正在运行的容器仍使用创建时的镜像 ID，直到该容器被重建。先钉住当前镜像：

```powershell
docker tag enterprise-agent-java:day119 enterprise-agent-java:day119-pre-invitation
docker tag enterprise-agent-frontend:day119 enterprise-agent-frontend:day119-pre-invitation
docker image inspect enterprise-agent-java:day119-pre-invitation --format "{{.Id}}"
docker image inspect enterprise-agent-frontend:day119-pre-invitation --format "{{.Id}}"
```

预期：两个回滚标签的 ID 分别等于 A2 记录的当前运行镜像 ID。`docker tag` 不重建容器。

若本地已存在同名回滚标签，停止，改用审查人指定的新标签名。不要覆盖来历不明的旧标签。

Python 本次不重建，不必为邀请发布新建 Python 回滚标签。仍须记录当前 Python 镜像 ID 和 `StartedAt`。

#### A5. 生成部署当日最新备份并校验 SHA-256

确认 A3 通过后，在 `D:\enterprise-agent` 执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\backup\backup-postgres.ps1 -Database day119_accept -OutputDir D:\WindowsTemp\day119accept-pre-invitation-backup -Container day119accept-postgres-1 -User day119_admin
```

预期输出包含：

- `BACKUP_OK`
- `database=day119_accept`
- `flyway_version=9`
- `format=custom`
- `result=success`
- 新的 `path=`、`size_bytes=`、`sha256=`

然后复核：

```powershell
Get-FileHash -LiteralPath '<A5输出的path>' -Algorithm SHA256
Get-Content -LiteralPath '<A5输出的sha256_file>'
Get-Item -LiteralPath 'D:\WindowsTemp\day119accept-v9-current-backup\day119_accept-20261223-133801.dump'
Get-FileHash -LiteralPath 'D:\WindowsTemp\day119accept-v9-current-backup\day119_accept-20261223-133801.dump' -Algorithm SHA256
Get-FileHash -LiteralPath 'D:\WindowsTemp\day119accept-v9-backup\day119_accept-pre-v9.dump' -Algorithm SHA256
```

预期：

- 新文件 SHA-256 与旁路文件一致。
- 新文件大小大于 0，文件头为 `PGDMP`。
- 13:38 正式备份 SHA-256 仍为 `10F2108697F739EDF82DEA9E0AC99FC32AF0901202964965FC7CE22474C4893F`。
- 历史 dump SHA-256 仍为 `1FE2451C23792B87ADA2244F39B8E01FD4AEA3E322971EA68080D2D022B31732`。

备份失败，或旧备份被改动，立即停止。不得继续构建或迁移。

#### A6. 独立恢复部署当日备份

`archive_mode` 在 13:38 记录中为 `off`，不能做时间点恢复。部署当日新备份必须能恢复，才能作为回滚依据。

恢复必须在独立 PostgreSQL 实例进行，要求与 2026-12-23 演练相同：

- 新建容器、新建卷、Docker `bridge` 网络。
- 不加入 `day119accept` 网络。
- 不挂载 `day119accept_postgres-data`。
- 不复用 `phase2-v9-current-restore-data` 或 `phase2-restore-verify-data`。
- 镜像使用 `pgvector/pgvector:0.8.7-pg16`。
- 恢复前预创建 `business_migrator`、`business_app`、`agent_migrator`、`agent_app`。自定义 dump 不含 `CREATE ROLE`。
- 恢复目标库使用新库名，不使用 `day119_accept` 作为该临时实例上的业务库名也可以，但必须与验收库隔离。
- 恢复命令使用报告已记录的形式：`pg_restore -U <临时管理账号> -d <恢复库> --verbose`。
- 管理口令只用于临时实例，不写入发布记录。

仓库中没有独立的 restore 脚本。临时容器名、卷名、主机端口和 `docker run` 完整参数，执行前由审查人确认。本方案不臆造未写入仓库的启动命令。主机端口必须避开已占用端口；`55680`、`55681`、`55721`、`55640` 已在历史记录中出现过。

恢复后只读核对：

- 可连接恢复库。
- PostgreSQL 16，`vector` 存在。
- Flyway V1–V9 全部成功，最高版本 9。
- 邀请表不存在。
- 租户、用户、角色、角色权限、合同、存储文件、知识文档计数与 A3 一致。
- 恢复后源 dump 的 SHA-256 不变。

核对完成后停止临时容器，保留卷。不要把任何 dump 恢复到 `day119_accept`。

独立恢复失败则停止，不得进入迁移。

#### A7. 阶段 A 结束时的环境保持

备份和只读查询之后，再次记录六个长驻容器的 StartedAt。它们必须与 A2 相同。Java、前端、Python、PostgreSQL、Redis、MinIO 都不应被本次保护步骤重启。

**人工确认 A1–A7 后，才允许阶段 B。**

### 阶段 B：构建含邀请功能的 Java 镜像，但先不替换运行中的 Java

`business-migrate` 与 Java 正式进程共用 `enterprise-agent-java:day119`。必须先构建出含 V10–V12 的镜像，再迁移，最后才重建 Java。构建之后不能执行会重建 Java 的 Compose 命令。

官方构建命令：

```powershell
cd D:\enterprise-agent\deploy
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml build business-migrate
```

只构建 `business-migrate`。不要构建 Python 或前端，不要启动服务。

2026-12-17 曾出现官方 Dockerfile 在构建阶段访问 `repo.maven.apache.org` 超时，随后改用宿主机 Maven 打包再基于旧镜像封装。该路径不是本次默认步骤。若官方构建失败，立即停止，记录日志，等待审查人决定是否授权备用构建方式。不要自行改 Dockerfile，不要自行改用宿主机 JAR 覆盖。

构建后立刻核对：

```powershell
docker image inspect enterprise-agent-java:day119 --format "{{.Id}}"
docker inspect day119accept-java-1 --format "{{.Image}} {{.State.StartedAt}}"
```

预期：

- 新标签 ID 不同于 `enterprise-agent-java:day119-pre-invitation`。
- `day119accept-java-1` 的镜像 ID 和 StartedAt 仍等于阶段 A 的旧值。

从新镜像取出 JAR，不启动 Java 进程：

```powershell
$cid = docker create --entrypoint sh enterprise-agent-java:day119
docker cp "${cid}:/app/app.jar" "$env:TEMP\invitation-release-app.jar"
docker rm $cid
```

Java 镜像内没有 `jar` 或 `unzip`。用本机 JDK 的 `jar` 或 .NET `ZipFile` 列出 `BOOT-INF/classes/db/migration/`。预期包含 `V1` 至 `V12` 各一份。抽出 V10、V11、V12 后计算 SHA-256，必须等于第 3.3 节。类文件中应能看到 `InvitationService`、`InvitationController`、`InvitationAcceptanceController`。检查完删除临时 JAR 副本。镜像本身保留。

若新镜像缺少 V10–V12 或邀请类，停止。不要迁移。运行中的 Java 继续使用旧镜像。

**人工确认新镜像 ID、迁移文件摘要和“Java 容器未被替换”后，才允许阶段 C。**

### 阶段 C：数据库迁移

正式入口只有 Compose 服务 `business-migrate`。禁止用 `business_app` 执行 Flyway。禁止用超级用户执行 Flyway。禁止手工对 `day119_accept` 执行 V10、V11、V12 SQL。禁止 `flyway repair`、`clean`，禁止改 `business.flyway_schema_history`。

`BusinessFlyway.migrate()` 会按版本顺序执行全部待执行迁移。当前库若仍为 V9，一次成功运行会按 V10 → V11 → V12 执行，成功日志应为「新执行 3 个版本」。当前 runner 没有按单版本暂停的参数。不要为了“每个版本停一次”去改代码或手工拆脚本。每个版本的结果在迁移进程结束后立刻按历史表逐条核对。

只运行 `business-migrate`。必须加 `--no-deps`，避免把已经在运行的 Postgres 卷进同一次 `up`，从而在迁移容器退出时被 `--abort-on-container-exit` 停掉。

```powershell
cd D:\enterprise-agent\deploy
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml up --no-deps --exit-code-from business-migrate --abort-on-container-exit business-migrate
```

不要执行 `agent-migrate`。不要执行 `up -d java`。不要执行不带服务名的 `up`。不要加会重建 Postgres 的选项。

成功标准：

- 进程退出码是 0。
- 日志有「business schema 迁移完成，新执行 3 个版本」。
- 若日志是「没有待执行的迁移」，说明目标库不是预期的 V9，立即停止。
- 若新执行版本数不是 3，立即停止。
- 日志不出现口令或 JDBC 连接串。

随后只读核对 `day119_accept`：

```powershell
@'
SELECT version, description, checksum, installed_by, success, installed_on
FROM business.flyway_schema_history
ORDER BY installed_rank;
SELECT to_regclass('business.employee_invitation') AS invitation_table,
       to_regclass('business.employee_invitation_audit') AS invitation_audit_table;
SELECT relname, relrowsecurity, relforcerowsecurity
FROM pg_class
WHERE relname IN ('employee_invitation', 'employee_invitation_audit', 'role', 'role_permission', 'user_role', 'app_user');
SELECT has_table_privilege('business_app', 'business.employee_invitation', 'SELECT') AS inv_select,
       has_table_privilege('business_app', 'business.employee_invitation', 'INSERT') AS inv_insert,
       has_table_privilege('business_app', 'business.employee_invitation', 'UPDATE') AS inv_update,
       has_table_privilege('business_app', 'business.employee_invitation', 'DELETE') AS inv_delete;
SELECT has_table_privilege('business_app', 'business.employee_invitation_audit', 'SELECT') AS aud_select,
       has_table_privilege('business_app', 'business.employee_invitation_audit', 'INSERT') AS aud_insert,
       has_table_privilege('business_app', 'business.employee_invitation_audit', 'UPDATE') AS aud_update,
       has_table_privilege('business_app', 'business.employee_invitation_audit', 'DELETE') AS aud_delete;
SELECT has_table_privilege('business_app', 'business.flyway_schema_history', 'SELECT') AS hist_select,
       has_table_privilege('business_app', 'business.flyway_schema_history', 'INSERT') AS hist_insert;
'@ | docker exec -i day119accept-postgres-1 psql -U day119_admin -d day119_accept -v ON_ERROR_STOP=1 -P pager=off
```

每个迁移完成后的预期：

| 版本 | 说明 | 校验和 | 执行者 | success |
| --- | --- | --- | --- | --- |
| 10 | create employee invitation | -15985656 | business_migrator | t |
| 11 | recheck employee invitation state | -304100141 | business_migrator | t |
| 12 | backfill missing tenant employee roles | -1447849604 | business_migrator | t |

同时必须满足：

- V1–V9 的校验和、执行者与迁移前相同。
- 历史共 12 行，全部成功，最高版本 12。
- `business.employee_invitation` 和 `business.employee_invitation_audit` 存在。
- 两张邀请表以及 `role`、`role_permission`、`user_role`、`app_user` 均为 RLS 启用且 FORCE。
- `business_app` 对邀请表可 SELECT / INSERT / UPDATE，不可 DELETE。
- `business_app` 对审计表可 SELECT / INSERT，不可 UPDATE / DELETE。
- `business_app` 对 Flyway 历史表只有 SELECT。
- 合同、用户、租户计数与阶段 A 相同。V10、V11 不改这些业务行。
- Agent 迁移仍为 `001`–`009`。
- `day119accept-java-1` 的镜像 ID 和 StartedAt 仍是阶段 A 的旧值。
- PostgreSQL、Redis、MinIO、Python 的 StartedAt 仍是阶段 A 的旧值。

然后核对 V12 对四个历史租户和注册租户的影响：

```powershell
@'
SELECT t.code, r.code, r.id, r.name,
       ARRAY_AGG(p.code ORDER BY p.code) AS permissions
FROM business.tenant t
JOIN business.role r ON r.tenant_id = t.id
JOIN business.role_permission rp ON rp.role_id = r.id
JOIN business.permission p ON p.id = rp.permission_id
GROUP BY t.code, r.code, r.id, r.name
ORDER BY t.code, r.code;
SELECT COUNT(*) AS roles FROM business.role;
SELECT COUNT(*) AS role_permissions FROM business.role_permission;
SELECT COUNT(*) AS user_roles FROM business.user_role;
SELECT t.code
FROM business.tenant t
WHERE NOT EXISTS (
    SELECT 1 FROM business.role r
    WHERE r.tenant_id = t.id AND r.code = 'contract_manager'
) OR NOT EXISTS (
    SELECT 1 FROM business.role r
    WHERE r.tenant_id = t.id AND r.code = 'approver'
);
'@ | docker exec -i day119accept-postgres-1 psql -U day119_admin -d day119_accept -v ON_ERROR_STOP=1 -P pager=off
```

V12 的预期：

- 只补齐缺失的 `contract_manager` 和 `approver`。
- 不覆盖已有角色和权限。
- 不改 `tenant_admin`，不写 `user_role`。
- `day119`、`day120x`、`day121`、`day121x` 若迁移前确实只有 `tenant_admin`，则每个租户新增这两个角色。
- 新增 `contract_manager` 的权限只能是 `contract:read`、`contract:write`、`contract:submit`。
- 新增 `approver` 的权限只能是 `contract:read`、`approval:decide`。
- 注册租户 `reg-7c1365e375e64b478a1c597f28cc77f7` 若迁移前已有三个标准角色，则角色 ID 和权限集合保持不变。
- 迁移前已有角色的 ID、名称和权限集合与阶段 A 记录一致。
- 没有任何租户再缺少 `contract_manager` 或 `approver`。
- 用户角色计数与阶段 A 相同。

若阶段 A 实测发现四个历史租户的角色现状已经与上午记录不同，V12 的新增数量以“只补缺失角色”为准，不得按“必须新增 8 个角色”强行解释。已有角色仍必须保持不变。

任何迁移失败，或上述核对失败，立即停止。不继续部署应用。不擅自重跑，不手工补历史，不删表。

**人工确认阶段 C 后，才允许阶段 D。**

### 阶段 D：应用更新

#### D1. 重建 Java

只有阶段 C 确认完成后才执行。此时库已是 V12，新 Java 才能通过 `BusinessSchemaGuard`。

```powershell
cd D:\enterprise-agent\deploy
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml up -d --no-deps --no-build java
```

`--no-deps` 使这次重建不拉起 `agent-migrate`，也不重建 Python。`--no-build` 使用阶段 B 已构建的镜像。

确认：

```powershell
docker inspect day119accept-java-1 --format "{{.Image}} {{.State.Status}} {{.State.StartedAt}}"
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

用旧前端做一次不记录 Token 的登录探测，只记录 HTTP 状态。登录失败则不要发布前端，转入第 7 节。

Java 必须更新到包含员工邀请功能的提交版本。核对方法：从新容器复制 `/app/app.jar`，确认邀请类和 V10–V12 仍在。

**人工确认 Java 健康且旧容器已被新镜像替换后，才进入前端发布。**

#### D2. 构建并重建前端

Java 验收通过后再构建前端。不要同时构建 Java 或 Python。

```powershell
cd D:\enterprise-agent\deploy
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml build frontend
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml up -d --no-deps --no-build frontend
```

记录新的 `enterprise-agent-frontend:day119` 镜像 ID。`day119accept-frontend-1` 必须使用这个新 ID。旧 ID 保留在 `enterprise-agent-frontend:day119-pre-invitation`。

确认：

```powershell
docker inspect day119accept-frontend-1 --format "{{.Image}} {{.State.Status}} {{.State.StartedAt}}"
docker exec day119accept-frontend-1 wget -q -O /dev/null http://127.0.0.1/
docker exec day119accept-frontend-1 sh -c 'ls /usr/share/nginx/html/assets'
```

前端必须更新到包含邀请管理和接受邀请页面的版本。在容器内检查当前 JS 包是否包含 `/invite`、`/api/v1/invitations`、`/api/auth/invitations/preview`、`/api/auth/invitations/accept`。`frontend/nginx.conf` 对 `/` 使用 `try_files $uri $uri/ /index.html`，因此 `/invite` 和 `/invitations` 由前端路由处理。

浏览器入口：`http://127.0.0.1:18081/`。登录页：`http://127.0.0.1:18081/login`。

#### D3. 明确不更新的服务

- Python 没有相关改动。不重建、不重启 `day119accept-python-1`，不运行 `agent-migrate`。
- 不重启 PostgreSQL、Redis、MinIO。
- 不重建 `minio-init`。
- 不修改 `deploy/docker-compose.stack.yml`、`deploy/stack.env`、`deploy/stack.auth.env`。

阶段 D 结束后再次记录六个长驻容器。只有 Java 和前端的容器 ID / StartedAt 允许变化。

### 阶段 E：部署后验收

按第 8 节清单执行。不要重复执行已经完成的独立集成测试。`Phase2InvitationPostgresIT` 和 `phase2_it` 回归不是本次验收环境部署的替代证据，也不在本次重跑。

## 5. 每一步的预期结果和验收证据

| 步骤 | 预期结果 | 验收证据 |
| --- | --- | --- |
| A1 | 构建源为已审查的邀请提交 | `git rev-parse HEAD`、`git status` |
| A2 | 六个长驻容器健康，镜像和启动时间已记录 | `docker inspect`、健康检查 |
| A3 | 库为 `day119_accept`，Flyway 恰好 V1–V9，邀请表不存在 | psql 输出、关键计数、五租户角色清单 |
| A4 | 回滚标签指向当前运行镜像 | 回滚标签 ID 与运行容器 Image 一致 |
| A5 | 新备份成功且旧备份未变 | `BACKUP_OK`、大小、SHA-256、旁路文件 |
| A6 | 新备份可在独立实例恢复到 V9 | `pg_restore` 退出码、恢复库计数、源文件哈希不变 |
| B | 新 Java 镜像含 V10–V12 和邀请类，运行中 Java 仍是旧镜像 | 新镜像 ID、JAR 清单、运行容器 Image / StartedAt |
| C | Flyway 到 V12，三版本均成功，V12 只补缺失角色 | 退出码 0、日志「新执行 3 个版本」、历史表、角色对照 |
| D1 | 新 Java 健康，schema 兼容，基础设施未重启 | 健康检查、启动日志、其他容器 StartedAt |
| D2 | 新前端健康，包内含邀请路由和接口 | 镜像 ID、资源清单、包内字符串、首页 HTTP 200 |
| E | 第 8 节 11 项通过 | 浏览器和只读 SQL 记录，不含口令和令牌 |

## 6. 失败停止条件

出现下列任一情况，立即停止后续步骤。不临时改密钥，不手工改 Flyway 历史，不跑 Agent 迁移，不把备份恢复到验收库。

- 第 3 节任一前置条件未满足。
- 引擎或容器状态与阶段 A 预检要求不符。
- 当前库不是 `day119_accept`，或 Flyway 不是恰好成功的 V1–V9。
- 部署当日备份失败，SHA-256 不一致，或旧备份被改动。
- 部署当日备份独立恢复失败，且审查人没有书面接受跳过该项。
- 官方 Java 镜像构建失败，或新镜像缺少 V10–V12 / 邀请类。
- 构建后发现 `day119accept-java-1` 已被替换。
- `business-migrate` 退出码不是 0。
- 迁移日志不是「新执行 3 个版本」。
- V10、V11、V12 任一版本缺失、失败、校验和不符，或执行者不是 `business_migrator`。
- V12 后仍有租户缺少 `contract_manager` 或 `approver`。
- V12 改写了迁移前已有角色的 ID、名称或权限。
- 迁移后邀请表权限或 RLS 与第 4 节阶段 C 不符。
- 新 Java 不健康，或日志出现「数据库未完成迁移」。
- 管理员无法登录。
- 新前端不健康，或包内没有邀请页面。
- 发现命令作用到了 `enterprise`、`day119_memory_grant_accept`、`phase2_it` 或其他非目标库。
- 第 8 节任一项失败。

## 7. 回滚及数据保护方案

### 7.1 迁移前失败

包括预检失败、备份失败、独立恢复失败、镜像构建失败、镜像内容核对失败。

处理：保持原环境不变。不迁移，不重建 Java / 前端。若已经移动了镜像标签，把 `enterprise-agent-java:day119` 和 `enterprise-agent-frontend:day119` 指回 `day119-pre-invitation`，但不要重建仍在使用旧镜像 ID 的运行容器。

### 7.2 V10–V12 迁移过程中失败

处理：

- 停止后续操作。
- 不重建 Java，不发布前端。旧 Java 继续服务。
- 立即只读记录 `business.flyway_schema_history` 全部行，包括 `success = false` 的行。
- 记录邀请表是否存在，以及四个历史租户的角色现状。
- 不擅自修复，不重跑 `business-migrate`，不手工执行剩余 SQL，不 `repair`，不删除失败历史行。
- 将 Flyway 状态提交审查人，另行决定。

PostgreSQL 中单条迁移失败时，该版本本身回滚；已经成功的前序版本会留在历史中。因此失败后库可能停在 V10 或 V11。这是必须现场记录的状态，不能假设仍是 V9。

### 7.3 数据库迁移成功、应用部署失败

V10、V11 只新增邀请表和状态函数。V12 只插入缺失角色和这些新角色的标准权限。没有向下迁移脚本。

处理顺序：

1. 保持数据库在已成功到达的版本。
2. 分析新 Java 或新前端的构建、启动、健康检查和登录失败原因。
3. 优先修复应用部署，再按阶段 D 重建对应服务。
4. 不能直接假设可以回滚数据库。

应用层回退：

- 仅 Java 失败、前端尚未发布：把 Java 标签指回 `enterprise-agent-java:day119-pre-invitation`，再执行  
  `docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml up -d --no-deps --no-build java`。  
  旧 Java 的守卫只要求 V1–V9，库中已有 V10–V12 时仍可启动。邀请接口会回到未部署状态。
- 前端失败：把前端标签指回 `enterprise-agent-frontend:day119-pre-invitation`，只重建 frontend。
- 回退应用不会删除邀请表，也不会撤销 V12 写入的角色行。

旧 Java 回到 V12 库之后，不得再次运行当前标签上的 `business-migrate`，除非该标签仍指向含 V10–V12 的新镜像。回退后的 `enterprise-agent-java:day119` 若已指回旧镜像，再次运行 `business-migrate` 会使用旧包。

### 7.4 恢复 V9 备份

恢复旧备份是最后手段，必须单独批准。禁止自动回滚，禁止在未批准时把任何 dump 恢复到 `day119_accept`。

如果审查人决定恢复部署当日、迁移前的 V9 备份，必须先书面确认会丢失这些数据：

- 备份完成之后、恢复之前写入验收库的全部数据。
- 若迁移已经执行：V10 创建的邀请表和审计表，以及其中全部邀请、接受、撤销记录。
- 若 V12 已经执行：为缺失角色补齐的 `contract_manager`、`approver` 及其标准权限行。
- 迁移后新建的员工账号、登录会话，以及这些账号产生的合同、文件、审批、知识库操作。
- 备份完成之后发生的合同上传、审查、审批和其他业务写入。
- Redis 会话和 MinIO 对象不在该数据库 dump 中。只恢复数据库不会自动恢复对象存储，也不会自动清理已经成为孤儿的对象。

恢复前必须另定维护窗口和数据保护方案，至少包括：

1. 宣布验收环境停止写入。
2. 再做一份恢复前的当前库备份，证明“即将被覆盖的迁移后状态”也被保存。
3. 记录恢复将丢失的邀请、新用户和业务计数。
4. 确认恢复目标只能是验收库，且执行人、批准人和回退负责人明确。
5. 恢复后只读核对 Flyway 回到 V9、邀请表不存在、关键计数回到该份备份对应状态。
6. 应用镜像回到与 V9 匹配的 `day119-pre-invitation`。
7. 通知使用邀请功能做过验收的人员：这些验收数据会消失。

自定义 dump 不含角色口令。恢复到原验收实例时，现有数据库角色保持不变。不要为了恢复去重建 `day119accept_postgres-data`。

2026-12-14 的 `day119_accept-pre-v9.dump` 停在 V8，不得用于本次回滚。

### 7.5 回滚命令边界

允许在批准后使用的应用回退动作只有：回拨镜像标签，以及 `--no-deps --no-build` 重建 Java 或 frontend。

禁止：

- 未经批准恢复旧备份。
- `DROP TABLE` 删除邀请表。
- 删除 Flyway 版本 10、11、12 的历史行。
- 手工删除 V12 插入的角色。
- `docker compose down -v`、volume rm、prune。
- 为回滚而重启或重建 PostgreSQL、Redis、MinIO、Python。

## 8. 最小部署后验收清单

使用事先确认可用的验收账号。发布记录只写 HTTP 状态、租户编码、角色码、权限码和是否拒绝。不记录口令、Token、邀请明文令牌。邀请链接只记录路径形态是否为 `/invite#{tenantCode}.{token}`，令牌本身用“已出现 / 未出现”记录。

建议至少覆盖一个历史租户，例如 `day119`，以及另一个租户做隔离对照。具体管理员登录名待确认，执行前由账号保管人提供，不从秘密文件抄入口令到报告。

| 编号 | 验收项 | 预期 | 证据 |
| --- | --- | --- | --- |
| 1 | 管理员登录 | 使用具备 `tenant:manage` 的租户管理员登录成功，进入工作台 | 浏览器结果，HTTP 状态 |
| 2 | 管理员创建员工邀请 | 在 `/invitations` 创建邀请成功。角色只能选合同管理员或审批人。建议各建一条，登录名使用本次验收专用且当前租户尚不存在的名字 | 列表出现 pending 记录 |
| 3 | 邀请链接包含正确租户编码和令牌 | 链接形态为 `/invite#{当前租户编码}.{令牌}`。页面展示的企业、登录名、角色与创建时一致 | 链接形态、预览页字段。不记录令牌原文 |
| 4 | 员工接受邀请并成功创建账号 | 打开邀请链接，设置符合规则的密码后接受成功。密码规则：12 至 72 位，含大小写字母、数字和符号 | 接受成功提示 |
| 5 | 员工登录 | 使用邀请时的租户编码、登录名和新密码登录成功 | 登录后进入工作台 |
| 6 | 员工所属租户正确 | 员工看到的租户与邀请租户一致，不能进入其他租户数据 | 页面租户信息；只读 SQL 核对该 `app_user.tenant_id` |
| 7 | 员工角色符合白名单 | 接受后角色只能是 `contract_manager` 或 `approver`，不能是 `tenant_admin` | 只读 SQL 查询该用户角色码 |
| 8 | `contract_manager` 和 `approver` 权限正确 | `contract_manager` 具备 `contract:read`、`contract:write`、`contract:submit`，不具备 `approval:decide` 和 `tenant:manage`。`approver` 具备 `contract:read`、`approval:decide`，不具备 `contract:write`、`contract:submit` 和 `tenant:manage`。员工访问 `/invitations` 不能管理邀请 | 权限查询或实际操作的允许 / 拒绝结果 |
| 9 | 重复使用邀请令牌被拒绝 | 同一邀请链接再次接受失败，不创建第二个用户 | 错误提示；该登录名仍只有一个用户 |
| 10 | 跨租户访问隔离正常 | 租户 A 的管理员看不到租户 B 的邀请。租户 A 的员工看不到租户 B 的合同。使用另一租户编码加本邀请令牌不能预览或接受 | 拒绝结果；只读 SQL 证明邀请行仍属于原租户 |
| 11 | 原有合同查询、上传、审查和审批没有回归 | 用原管理员或原业务账号完成一次合同列表查询、一次上传、一次审查入口和一次审批列表或待办查看。不要求本次重跑真实模型全量审查；若审查会调用外部模型，先确认是否允许，不允许则记录为“入口可打开、未发起模型调用” | 各步骤成功或明确记录未调用模型的原因 |

补充观察，不替代上表：

- Java `GET /actuator/health` 为 UP。
- 前端首页 HTTP 200。
- Python、PostgreSQL、Redis、MinIO 仍健康，且 StartedAt 未被本次应用发布改变。
- 未登录访问 `GET /api/v1/invitations` 仍应拒绝。部署后该接口存在，不能再用 401 本身证明“尚未部署”。

验收失败则停止，按第 6、7 节处理。不要为了让清单变绿而改库、改角色或重跑迁移。

## 9. 尚未解决的风险

1. **本次没有现场复核验收环境。** Docker Engine 未运行，业务端口不可达。13:39 报告中的健康状态可能已经变化。执行前必须恢复到可核对状态并重做阶段 A。
2. **备份脚本和恢复验证报告尚未提交。** 执行时可以使用工作区中的脚本，但发布基线不完整。是否先提交，由审查人决定。本次不提交。
3. **`920698e` 尚未推送。** 本地镜像构建不依赖远程，但远程基线仍是不含邀请功能的 `6918565`。是否先推送，待确认。
4. **部署当日必须重新备份。** 13:38 备份只证明当时库可恢复。其后若有写入，旧备份不能代表部署当时的数据。
5. **部署当日新备份的独立恢复尚未做。** 本方案把它列为前置条件。若审查人接受跳过，必须书面记录风险。
6. **仓库没有 restore 脚本。** 独立恢复的完整 `docker run` 参数未写入仓库，执行前待确认。
7. **官方 Java 镜像构建可能再次遇到 Maven 下载超时。** 失败后只能停止并升级决策，不能自行改构建方式。
8. **`archive_mode=off`。** 不能做时间点恢复。备份间隔内的写入只能靠最新 dump 保护。
9. **dump 不含角色口令、MinIO 和 Redis。** 数据库恢复后，应用仍依赖现有角色和对象存储。
10. **Flyway 一次执行三个版本。** 中途失败时必须按历史表判断停在哪一版，不能假设回到 V9。
11. **应用回退不等于数据库回退。** 旧 Java 可以在 V12 库上运行，但邀请表和新角色会保留。
12. **验收账号和口令未在本次确认。** 第 8 节需要可用的管理员和对照租户账号。
13. **合同审查可能调用外部模型。** 回归项 11 若要做真实审查，需另行确认是否允许模型调用。
14. **邀请接受失败后，页面会进入错误态。** 实现上需要重新打开链接才能重试。这不影响主路径，但验收时不要把一次失败后的停留页误判为链接永久失效。
15. **四个历史租户的角色现状必须在执行日重查。** 上午记录是它们只有 `tenant_admin`。若之后被其他脚本改过，V12 的新增数量会变化，但“不覆盖已有角色”的规则不变。
16. **`business-migrate` 与 Java 共用标签。** 构建后若误执行会重建 Java 的 Compose 命令，新进程会在 V9 库上因守卫失败而起不来。
17. **当前恢复容器和卷的存续状态本次未能复核。** 不影响已核对的 dump 文件本身，但执行独立恢复前要确认不会误用或误删这些保留对象。

## 10. 本次未做的事

- 没有启动 Docker Desktop 或任何容器
- 没有执行 V10、V11、V12
- 没有执行新的数据库备份
- 没有构建或替换镜像
- 没有部署 Java 或前端
- 没有修改验收数据库
- 没有删除备份、容器或数据卷
- 没有提交或推送 Git
- 没有读取 `deploy/stack.env`、仓库 `.env` 或 `deploy/integration/.env`

本方案编制完成后停止，等待人工审查和单独部署授权。

## 11. 2026-12-24 实际部署记录

执行时间：2026-12-24 11:15–11:27（Asia/Shanghai）  
目标环境：现有 Compose 项目 `day119accept`  
目标库：`day119_accept`  
构建源：本地 `main`，`HEAD` `d76d4c05bd2bedbf8fe71a7b4d27784060085a82`，包含员工邀请提交 `920698e`

本次是正式受控部署。没有删除、重置或替换原有数据卷。没有执行 `docker compose down -v`、volume rm 或 prune。没有把旧备份恢复到验收库。没有为通过验收修改员工邀请业务逻辑或测试。没有重建 Python。没有提交或推送 Git。

### 11.1 部署前基线

预检时六个长驻容器均为 healthy。发布端口仍为 PostgreSQL `127.0.0.1:55721`、Redis `56521`、MinIO `19021/19022`、Java `18080`、前端 `18081`。Postgres 仍挂载 `day119accept_postgres-data`。

| 项 | 部署前实测 |
| --- | --- |
| 当前库 | `day119_accept` |
| PostgreSQL / `vector` | 16.15 / 0.8.7 |
| 业务 Flyway | V1–V9，9 行，全部成功，执行者均为 `business_migrator` |
| V1–V9 校验和 | 与第 3.3 节一致 |
| Agent 迁移 | `001`–`009` |
| 邀请表 | 不存在 |
| 租户 / 用户 / 角色 / 角色权限 / 用户角色 | 5 / 7 / 7 / 45 / 5 |
| 合同 / 存储文件 / 知识文档 | 35 / 24 / 14 |
| 租户编码 | `day119`、`day120x`、`day121`、`day121x`、`reg-7c1365e375e64b478a1c597f28cc77f7`，均为 `active` |
| 历史四租户角色 | 仅 `tenant_admin` |
| 注册租户角色 | 已有三个标准角色 |
| 运行中 Java 镜像 | `sha256:c4a405efffa4c4472c42cd665458b06a638a7aed7c13ba169571d4ba65081784`，JAR 仅含 V1–V9，无邀请类 |
| 运行中前端镜像 | `sha256:f1e36ddea36706f1019cda3a0c6c6ab67bd90d3134978e560d40580aae64824c`，资源 `index-QllfMP_7.js`，无邀请字符串 |
| Python 镜像 | `sha256:b3e44c8cffedbd9266f1f20bfa8a75b97d56d9522898bc0cccfba822d15472f2` |
| Java profile | `prod`，已设置 `BUSINESS_APP_PASSWORD`，未设置 `BUSINESS_MIGRATOR_PASSWORD` |

回滚标签在构建前钉住：

- `enterprise-agent-java:day119-pre-invitation` = `sha256:c4a405efffa4c4472c42cd665458b06a638a7aed7c13ba169571d4ba65081784`
- `enterprise-agent-frontend:day119-pre-invitation` = `sha256:f1e36ddea36706f1019cda3a0c6c6ab67bd90d3134978e560d40580aae64824c`

### 11.2 最新备份与独立恢复

备份命令使用仓库脚本，输出目录在仓库和数据卷之外：

`D:\WindowsTemp\day119accept-pre-invitation-backup\day119_accept-20261224-111515.dump`

| 项 | 实际值 |
| --- | --- |
| 大小 | 1,314,709 字节 |
| 文件时间 | 2026-12-24 11:15:16 |
| SHA-256 | `114E603C0E492D64AA86C386C61196A704DA5878F54F67CF81CA7B92BA6872DE` |
| 旁路文件 | 与上述 SHA-256 一致 |
| 数据库 | `day119_accept` |
| 脚本报告 Flyway | 9 |
| 格式 | custom，文件头 `PGDMP` |
| 结果 | `BACKUP_OK` |

旧备份未被改动：

- `day119_accept-20261223-133801.dump` SHA-256 仍为 `10F2108697F739EDF82DEA9E0AC99FC32AF0901202964965FC7CE22474C4893F`
- `day119_accept-pre-v9.dump` SHA-256 仍为 `1FE2451C23792B87ADA2244F39B8E01FD4AEA3E322971EA68080D2D022B31732`

独立恢复实例：

| 项 | 值 |
| --- | --- |
| 容器 | `day119accept-pre-invitation-restore-pg` |
| 数据卷 | `day119accept-pre-invitation-restore-data`，新建 |
| 网络 | Docker `bridge`，未加入 `day119accept` |
| 端口 | `127.0.0.1:55682` |
| 镜像 | `pgvector/pgvector:0.8.7-pg16` |
| 恢复库 | `day119_accept_preinv_restore` |
| 挂载验收卷 | 否 |
| `pg_restore` 退出码 | 0 |

恢复后核对：PostgreSQL 16.15，`vector` 0.8.7，Flyway V1–V9 全部成功，邀请表不存在，租户 5、用户 7、角色 7、角色权限 45、用户角色 5、合同 35、存储文件 24、知识文档 14。五个租户编码与备份前一致。`app_user`、`role`、`role_permission`、`user_role` 仍启用并 FORCE RLS。恢复后源 dump SHA-256 不变。临时容器已于 2026-12-24 11:16:16 停止，卷保留。没有把该 dump 恢复到 `day119_accept`。

### 11.3 镜像构建与 V10–V12 迁移

官方命令构建 `business-migrate` 成功。新 Java 镜像：

`enterprise-agent-java:day119` = `sha256:3fa1cb548d07862759d41e9ca14febd34bd7684dc90dce542abcce06e7d9d2b0`

新 JAR 含 V1–V12，以及 `InvitationService`、`InvitationController`、`InvitationAcceptanceController`。V10、V11、V12 的 SHA-256 与第 3.3 节一致。构建后、迁移前，运行中 Java 仍是旧镜像，`StartedAt` 未变。

迁移命令只运行 `business-migrate`。退出码 0。日志：`business schema 迁移完成，新执行 3 个版本`。

| 版本 | 说明 | 校验和 | 执行者 | success | 执行时间 |
| --- | --- | --- | --- | --- | --- |
| 10 | create employee invitation | -15985656 | business_migrator | t | 2026-12-24 03:18:22 UTC |
| 11 | recheck employee invitation state | -304100141 | business_migrator | t | 2026-12-24 03:18:23 UTC |
| 12 | backfill missing tenant employee roles | -1447849604 | business_migrator | t | 2026-12-24 03:18:23 UTC |

V1–V9 校验和与执行者未变。历史共 12 行，全部成功。`business.employee_invitation` 与 `business.employee_invitation_audit` 已存在，RLS 启用且 FORCE。`business_app` 对邀请表可 SELECT / INSERT / UPDATE，不可 DELETE；对审计表可 SELECT / INSERT，不可 UPDATE / DELETE；对 Flyway 历史表只有 SELECT。

迁移后、应用更新前：租户 5、用户 7、合同 35、存储文件 24、知识文档 14 未变。角色变为 15，角色权限变为 65，用户角色仍为 5。四个历史租户各补齐 `contract_manager` 与 `approver`，新增权限分别为 `contract:read/write/submit` 和 `contract:read`、`approval:decide`。原有 `tenant_admin` 的 ID 和权限未变。注册租户三个角色 ID 未变。没有任何租户再缺少这两个角色。

`MAX(version)` 对文本列会得到 `9`，不能当作最高版本。实际历史已包含版本 10、11、12。

### 11.4 应用更新

只重建了 Java 和前端。Python、PostgreSQL、Redis、MinIO 的 `StartedAt` 与镜像未因本次发布改变。三个原有数据卷 CreatedAt 仍为 `2026-12-07T01:55:39Z`。

| 服务 | 部署后镜像 | 容器 | 状态 |
| --- | --- | --- | --- |
| Java | `sha256:3fa1cb548d07862759d41e9ca14febd34bd7684dc90dce542abcce06e7d9d2b0` | `day119accept-java-1`，StartedAt `2026-12-24T03:18:46.673671341Z` | healthy，`/actuator/health` 为 UP |
| 前端 | `sha256:07f0effac1df32e3ec3623fc48d587103abc89b2df0fb040d506a8a146054f55` | `day119accept-frontend-1`，StartedAt `2026-12-24T03:21:19.610447458Z` | healthy，首页 HTTP 200 |
| Python | 仍为 `sha256:b3e44c8cffedbd9266f1f20bfa8a75b97d56d9522898bc0cccfba822d15472f2` | StartedAt 仍为 `2026-12-24T02:05:35.406848427Z` | healthy |

Java 启动日志：`business schema 兼容，未执行迁移`。新容器 JAR 仍含邀请类和 V10–V12。前端资源为 `index-DCM0fknd.js` 和 `index-DDvDeO1V.css`，包内含 `/invite`、`/api/v1/invitations`、`/api/auth/invitations/preview`、`/api/auth/invitations/accept`。`/invitations` 与 `/invite` 均返回 HTTP 200。未登录访问 `GET /api/v1/invitations` 返回 401。

Java 更新后、前端仍为旧页面时，租户 `day119` 管理员登录返回 HTTP 200。

### 11.5 真实验收

验收使用真实运行中的 `day119accept`，浏览器为 Microsoft Edge。登录口令未写入本记录。邀请明文令牌未写入本记录。

| 项 | 结果 |
| --- | --- |
| Java 健康 | UP |
| 前端 HTTP | 首页、`/invitations`、`/invite` 均为 200 |
| Flyway | V12，12 行全部成功 |
| 原有数据 | 5 租户、原 7 用户、35 合同、24 存储文件、14 知识文档仍在 |
| 管理员入口 | `day119` / `day119` 登录后可见「员工邀请」，`/invitations` 可打开 |
| 角色选项 | 页面只能选「合同管理员」和「审批人」。提交 `tenant_admin` 返回 400 |
| 创建邀请 | 管理员创建了合同管理员邀请和审批人邀请。链接形态为 `/invite#day119.{token}`，令牌已出现 |
| 接受入口 | 打开邀请链接后，预览页显示企业、登录账号和角色 |
| 真实接受 | `invitecm20261224b` 接受后登录成功，属于 `day119`，角色 `contract_manager`，权限为 `contract:read`、`contract:write`、`contract:submit` |
| 审批人接受 | `inviteap20261224b` 接受后属于 `day119`，角色 `approver`，权限为 `contract:read`、`approval:decide` |
| 普通员工限制 | 上述两名员工以及 `day120reader` 都看不到邀请菜单；访问邀请列表或创建接口返回 403；员工页显示「无权管理员工邀请」 |
| 令牌复用 | 同一邀请链接再次打开不再出现接受按钮。再次调用接受接口返回 409「邀请已使用」 |
| 跨租户 | 用 `day120x` 预览 `day119` 邀请被拒绝。`day120x` 管理员列表看不到 `day119` 的邀请 |
| 核心页面 | 管理员可打开合同管理、智能审核、审批中心、知识与合同。合同列表接口返回 200 |

接受成功后的登录页提示在自动化断言中没有稳定捕获到，但随后使用邀请账号登录成功，数据库中对应邀请状态为 `accepted`，并写有 `invitation.accept` 审计。闭环以登录结果和数据库记录为准。

为避免制造不必要的正式业务数据，本次没有上传新合同，也没有发起真实模型审查。审查和审批只验证了页面可打开。

### 11.6 遇到的问题及处理

1. 浏览器登录按钮实际文本是「登 录」，退出按钮是「退 出」。验收脚本改为按这个可见文本点击。没有改业务代码。
2. 管理员登录后，邀请菜单要等列表接口成功后才出现。验收改为等待菜单出现后再判断。
3. 第一次创建邀请后，角色下拉和表格单元格都有「合同管理员」文本。验收改为只点击下拉选项。没有改页面实现。
4. 前两次脚本中断时，留下了 `invitecm20261224` 和 `inviteap20261224` 两条 pending 邀请。确认它们是本次验收创建、且尚未被接受后，由 `day119` 管理员撤销。撤销后这两条状态为 `revoked`，没有删除其他邀请或用户。

### 11.7 验收后数据

| 项 | 验收后 |
| --- | --- |
| 租户 | 5，原编码均在 |
| 用户 | 9。原 7 个用户仍在，新增 `invitecm20261224b`、`inviteap20261224b` |
| 用户角色 | 7。新增两名员工各有一条角色 |
| 合同 / 存储文件 / 知识文档 | 35 / 24 / 14 |
| 邀请 | 4 条：2 条 accepted，2 条 revoked |
| 邀请审计 | create 4，accept 2，revoke 2 |

测试账号和邀请均使用 `invite*` 登录名，便于识别。本次没有删除这些已接受账号。

### 11.8 未完成项目和风险

1. 本地 `main` 仍领先 `origin/main`，`920698e` 和 `d76d4c0` 尚未推送。
2. 本方案文件和 `docs/project/phase-2-acceptance-environment-recheck.md` 仍是未跟踪文件。
3. 合同上传、文件关联和真实模型审查没有在本次重跑。
4. `archive_mode` 仍为 off，不能做时间点恢复。
5. 最新 dump 不含角色口令、MinIO 和 Redis。
6. 独立恢复容器 `day119accept-pre-invitation-restore-pg` 已停止，卷 `day119accept-pre-invitation-restore-data` 仍保留。历史恢复容器和卷也仍保留。
7. 验收测试账号、已接受邀请和已撤销邀请仍留在 `day119_accept`。若要清理，需另行确认不会影响其他数据。
8. 应用回退可以回到 `day119-pre-invitation` 镜像，但不会自动撤销 V10–V12。恢复旧备份仍须单独批准。

### 11.9 结论

**部署成功。**

- 页面入口已可见。
- 真实员工邀请闭环已完成。
- 原有验收数据保持安全。
- 仍需人工决定：是否推送 Git、是否保留或清理验收测试数据、是否清理已停止的独立恢复容器和卷。
