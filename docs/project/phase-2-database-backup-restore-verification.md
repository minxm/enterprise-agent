# Phase 2 · 验收数据库备份与独立恢复演练

本次更新时间：2026-12-23 13:36–13:39（Asia/Shanghai）

本次为当前验收库 `day119_accept` 建立可恢复的 V9 基线备份，补上可重复执行的备份脚本，并在全新独立 PostgreSQL 实例中恢复验证。没有执行 V10、V11、V12。没有部署 Java 或前端。没有重启验收环境服务。没有修改验收库数据或结构。没有删除旧备份。没有执行 Docker volume 删除、prune 或清理。没有读取或输出秘密配置。没有 Git push。

员工邀请功能已在本地 `main`，commit `920698e`。备份验证与是否部署该功能分开记录。

## 结论

**当前 V9 数据库备份成功，独立实例恢复成功，恢复后的核心数据与备份前一致，Flyway 为 V9。**

正式备份文件：

`D:\WindowsTemp\day119accept-v9-current-backup\day119_accept-20261223-133801.dump`

SHA-256：`10F2108697F739EDF82DEA9E0AC99FC32AF0901202964965FC7CE22474C4893F`

2026-12-14 的历史 dump 仍保留，内容和校验和未变。它对应 V1–V8，不能代替当前库备份。

本次只完成备份机制和恢复验证。没有据此执行迁移或应用部署。

## 1. 备份前只读核对

核对时间：2026-12-23 13:36–13:38（Asia/Shanghai）

连接方式：容器 `day119accept-postgres-1` 内本地套接字，账号 `day119_admin`，库 `day119_accept`。没有读取 `deploy/stack.env`、仓库 `.env` 或 `deploy/integration/.env`。

| 项 | 实际值 |
| --- | --- |
| 当前库 | `day119_accept` |
| 当前用户 | `day119_admin` |
| 容器 | `day119accept-postgres-1`，healthy |
| 数据卷 | `day119accept_postgres-data`，CreatedAt `2026-12-07T01:55:39Z` |
| 发布端口 | `127.0.0.1:55721` |
| PostgreSQL 启动时间 | `2026-12-22T08:37:06.586837208Z` |
| 服务端版本 | PostgreSQL 16.15 |
| `pg_dump` | 16.15 |
| `vector` | 0.8.7 |
| `archive_mode` | `off` |
| 业务 Flyway | V1–V9，9 行，全部成功。最高版本 9 |
| Agent 迁移 | `001`–`009` |
| 租户 | 5 |
| 用户 | 7 |
| 角色 | 7 |
| 角色权限 | 45 |
| 用户角色 | 5 |
| 合同 | 35 |
| 存储文件 | 24 |
| 合同文件 | 22 |
| 合同版本 | 22 |
| 审批任务 | 22 |
| 审批审计 | 38 |
| 会话 | 11 |
| 知识文档 | 14 |
| `app_user.token_version` | 存在 |
| 邀请表 | 不存在 |
| 用户表 | `business` 14 张，`agent` 11 张 |
| 库大小 | 16 MB |
| 租户编码 | `day119`、`day120x`、`day121`、`day121x`、`reg-7c1365e375e64b478a1c597f28cc77f7`，均为 `active` |
| D: 可用空间 | 约 129.6 GB |
| 容器数据盘可用空间 | 约 940 GB |

现有备份：仅历史文件 `D:\WindowsTemp\day119accept-v9-backup\day119_accept-pre-v9.dump`。大小 164,926 字节，时间 2026-12-14 16:31:31，SHA-256 `1FE2451C23792B87ADA2244F39B8E01FD4AEA3E322971EA68080D2D022B31732`。仓库当时没有备份脚本。新备份写入新目录，没有覆盖该文件。

## 2. 备份脚本

路径：`deploy/backup/backup-postgres.ps1`

能力：

- 必须指定 `-Database` 和 `-OutputDir`
- 可通过 `-Container` 走 Docker 容器内本地套接字，也可在本机 `pg_dump` / `psql` 可用时走主机连接
- 使用 PostgreSQL 原生 `pg_dump`，custom 格式
- 文件名：`{database}-{yyyyMMdd-HHmmss}.dump`
- 目标文件或对应 `.sha256` 已存在时拒绝覆盖
- 成功后写入 SHA-256 旁路文件
- 输出路径、大小、数据库版本、Flyway 版本和执行结果
- 不接受命令行密码参数。Docker 模式不使用密码。主机模式只读取环境变量 `PGPASSWORD`，不打印该值
- 失败返回非零退出码
- 不删除旧备份

本次实际命令：

```
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\backup\backup-postgres.ps1 -Database day119_accept -OutputDir D:\WindowsTemp\day119accept-v9-current-backup -Container day119accept-postgres-1 -User day119_admin
```

重复执行验证：

| 次 | 结果 | 文件 | SHA-256 |
| --- | --- | --- | --- |
| 第 1 次，2026-12-23 13:38:01 | 成功，退出码 0 | `day119_accept-20261223-133801.dump` | `10F2108697F739EDF82DEA9E0AC99FC32AF0901202964965FC7CE22474C4893F` |
| 第 2 次，2026-12-23 13:38:13 | 成功，退出码 0，新时间戳文件 | `day119_accept-20261223-133813.dump` | `AC4C4333A4F53CB582944555D7875E0292476970875ED042A811BDA5A2A8F476` |
| 失败路径，容器名不存在 | 失败，退出码 1 | 未生成新文件 | 无 |

第 2 次执行后，第 1 份 dump 的大小、时间和 SHA-256 未变。历史 `day119_accept-pre-v9.dump` 也未变。两份当前库 dump 大小相同，SHA-256 不同，这是 custom 格式归档时间戳不同造成的，不影响恢复。正式恢复验证使用第 1 份。

## 3. 当前 V9 备份

| 项 | 实际值 |
| --- | --- |
| 路径 | `D:\WindowsTemp\day119accept-v9-current-backup\day119_accept-20261223-133801.dump` |
| 大小 | 1,314,709 字节 |
| 文件时间 | 2026-12-23 13:38:01 |
| SHA-256 | `10F2108697F739EDF82DEA9E0AC99FC32AF0901202964965FC7CE22474C4893F` |
| 旁路文件 | `day119_accept-20261223-133801.dump.sha256` |
| 归档创建时间 | 2026-12-23 05:38:01 UTC |
| 源库名 | `day119_accept` |
| 格式 | CUSTOM，Dump Version 1.15-0，gzip |
| TOC 条目 | 245 |
| 导出端 / 源库 | PostgreSQL 16.15，`pg_dump` 16.15 |
| 脚本报告 Flyway | 9 |
| 文件头 | `PGDMP` |
| `pg_restore --list` | 可读 |

归档包含 schema `business`、`agent`，扩展 `vector`，当前 25 张用户表及其数据、约束、索引、外键、RLS、策略和 ACL。含 `business.flyway_schema_history` 和 `agent.schema_migrations`。不含 `CREATE ROLE`、角色口令、WAL、MinIO 和 Redis。

备份过程只执行只读查询和 `pg_dump`。没有对验收库执行写 SQL。

## 4. 当前备份的独立恢复验证

临时实例与验收环境、历史恢复实例都隔离：

| 项 | 值 |
| --- | --- |
| 容器 | `phase2-v9-current-restore-pg` |
| 数据卷 | `phase2-v9-current-restore-data`，新建 |
| 网络 | Docker `bridge`，未加入 `day119accept` 网络 |
| 端口 | `127.0.0.1:55681` |
| 镜像 | `pgvector/pgvector:0.8.7-pg16` |
| 管理账号 | `restore_admin`，口令仅用于本次临时实例，未写入本报告 |
| 恢复目标库 | `day119_accept_v9_restore` |
| 挂载验收卷 | 否。未挂载 `day119accept_postgres-data` |
| 复用历史恢复卷 | 否。未使用 `phase2-restore-verify-data` |

步骤：

1. 2026-12-23 13:38 创建独立卷并启动临时容器。
2. 等待 `pg_isready` 成功。
3. 创建 `vector` 扩展和四个非超级用户角色。
4. 创建空库 `day119_accept_v9_restore`。
5. 把第 1 份当前 dump 复制进临时容器 `/tmp`。源文件未改。
6. 2026-12-23 13:38:46 开始 `pg_restore -U restore_admin -d day119_accept_v9_restore --verbose`。
7. 2026-12-23 13:38:49 结束，退出码 0。
8. 只读核对恢复库。
9. 2026-12-23 13:39:09 停止临时容器。卷保留，便于复核。没有删除容器或卷。

`pg_restore` 日志显示 schema、扩展、表、数据、约束、索引、触发器、外键、RLS、策略和 ACL 均已创建。没有报错。

恢复后验证：

| 检查 | 备份前验收库 | 恢复库 |
| --- | --- | --- |
| 可连接 | `day119_accept` | `day119_accept_v9_restore`，用户 `restore_admin` |
| 服务端 | PostgreSQL 16.15，`vector` 0.8.7 | 相同 |
| 核心表 | `business` 14，`agent` 11 | 相同 |
| Flyway | V1–V9，9 行，全部成功 | 相同。最高版本 9 |
| Agent 迁移 | `001`–`009` | 相同 |
| 租户 | 5 | 5 |
| 用户 | 7 | 7 |
| 角色 | 7 | 7 |
| 角色权限 | 45 | 45 |
| 用户角色 | 5 | 5 |
| 合同 | 35 | 35 |
| 存储文件 | 24 | 24 |
| 合同文件 | 22 | 22 |
| 合同版本 | 22 | 22 |
| 审批任务 | 22 | 22 |
| 审批审计 | 38 | 38 |
| 会话 | 11 | 11 |
| 知识文档 | 14 | 14 |
| 租户编码 | 五个 `active` 租户 | 相同 |
| `token_version` | 有 | 有 |
| 邀请表 | 无 | 无 |
| RLS | `app_user`、`role`、`role_permission`、`user_role` 启用且 FORCE；`tenant` 无 RLS | 相同 |
| 备份 SHA-256 | `10F2108697F739EDF82DEA9E0AC99FC32AF0901202964965FC7CE22474C4893F` | 恢复后重算一致 |

恢复库 Flyway 明细：

| 版本 | 说明 | 校验和 | 执行时间 |
| --- | --- | --- | --- |
| 1 | create identity | 947618984 | 2026-12-07 01:57:31 |
| 2 | create stored file | -1190895524 | 2026-12-07 01:57:31 |
| 3 | create contract | -1640215735 | 2026-12-07 01:57:31 |
| 4 | create contract version | 48515833 | 2026-12-07 01:57:31 |
| 5 | create agent conversation | -1268021835 | 2026-12-07 01:57:31 |
| 6 | grant tenant memory permissions | -1355605372 | 2026-12-07 01:57:31 |
| 7 | create approval task | -1515158655 | 2026-12-07 01:57:31 |
| 8 | bind approval review | 2075061639 | 2026-12-07 01:57:31 |
| 9 | add user token version | -716747109 | 2026-12-14 08:32:47 |

没有版本 10、11、12。

## 5. 备份后验收环境复核

| 项 | 结果 |
| --- | --- |
| `day119accept-postgres-1` | 仍 healthy，`StartedAt` 仍是 `2026-12-22T08:37:06.586837208Z` |
| 数据卷 | 仍是 `day119accept_postgres-data` |
| Java / 前端 / Python 启动时间 | 未变 |
| 验收库 Flyway | 仍为 9 |
| 租户 / 用户 | 仍为 5 / 7 |
| 邀请表 | 仍不存在 |
| 历史 dump SHA-256 | 仍为 `1FE2451C23792B87ADA2244F39B8E01FD4AEA3E322971EA68080D2D022B31732` |

## 6. 历史备份记录（2026-12-14，V1–V8）

以下内容保留 2026-12-23 11:31–11:49 的历史调查和恢复演练结果。该 dump 仍然存在，但不能代替第 3 节的当前库备份。

核查时间：2026-12-23 11:31–11:49（Asia/Shanghai）

当时只调查现有备份，并在独立临时 PostgreSQL 实例中恢复验证。没有对 `day119_accept` 执行备份、迁移、恢复或写操作。没有重启验收容器。没有覆盖或删除现有备份文件。

当时结论：**不具备安全部署的备份条件。** 现存唯一备份可以在独立实例中完整恢复，但它是 2026-12-14 的 V9 前快照。

### 6.1 历史备份清单

| 项 | 实际值 |
| --- | --- |
| 路径 | `D:\WindowsTemp\day119accept-v9-backup\day119_accept-pre-v9.dump` |
| 大小 | 164,926 字节 |
| 文件时间 | 2026-12-14 16:31:31 |
| SHA-256 | `1FE2451C23792B87ADA2244F39B8E01FD4AEA3E322971EA68080D2D022B31732` |
| 归档创建时间 | 2026-12-14 08:31:31 UTC |
| 源库名 | `day119_accept` |
| 格式 | CUSTOM，Dump Version 1.15-0，gzip |
| TOC 条目 | 245 |
| 对应业务 Flyway | 恢复后为 V1–V8，全部成功。无 V9 |
| 对应 Agent 迁移 | 恢复后为 `001`–`008`。无 `009` |
| `app_user.token_version` | 恢复后不存在 |
| 邀请表 | 恢复后不存在 |

当时仓库中没有 `pg_dump` 备份脚本。`docs/operations/jwt-token-version-release.md` 只规定发布前人工备份。`docs/project/phase-registration-enterprise-self-service.md` 记录了这份 dump，并写明当时没有做独立实例恢复演练。

当时当前验收库只读对照：Flyway V1–V9，租户 5，用户 7，`token_version` 存在。历史恢复库是 Flyway V1–V8，租户 4，用户 6，无 `token_version`。

### 6.2 历史备份完整性

`pg_restore --list` 可读。归档包含当时的 schema、`vector`、业务表、Agent 表、数据、约束、索引、外键、RLS 和 ACL。不含数据库角色本身、角色口令、WAL、MinIO 和 Redis。

### 6.3 历史 dump 的独立恢复

| 项 | 值 |
| --- | --- |
| 容器 | `phase2-restore-verify-pg` |
| 数据卷 | `phase2-restore-verify-data`，新建，未挂载 `day119accept_postgres-data` |
| 网络 | Docker `bridge` |
| 端口 | `127.0.0.1:55680` |
| 镜像 | `pgvector/pgvector:0.8.7-pg16` |
| 恢复目标库 | `day119_accept_restore` |

2026-12-23 11:32:17 开始恢复，11:32:18 结束，退出码 0。恢复后可连接，核心表 25 张，Flyway V1–V8 全部成功，租户 4，用户 6，角色 4，角色权限 32，用户角色 4，合同 24，知识文档 7。租户编码为 `day119`、`day120x`、`day121`、`day121x`。

该历史恢复证明旧文件可恢复，也证明它停在 V9 之前。临时容器 `phase2-restore-verify-pg` 当时已停止，卷保留。本次当前库恢复没有使用该容器或该卷。

## 7. 当前备份机制仍有的限制

1. 验收库 `archive_mode` 仍为 `off`，不能做时间点恢复。
2. 库 dump 不含角色口令、MinIO 和 Redis。数据库恢复后，应用仍依赖现有角色和对象存储。
3. 目前没有定期备份任务。脚本可重复执行，但需要人工或外部调度触发。
4. 自定义格式 dump 不含 `CREATE ROLE`。恢复到全新实例前，需要先创建 `business_migrator`、`business_app`、`agent_migrator`、`agent_app`。

## 8. 完成标准对照

| 标准 | 结果 |
| --- | --- |
| 当前 V9 数据库备份成功 | 满足 |
| 备份文件 SHA-256 已记录 | 满足 |
| 独立实例恢复成功 | 满足 |
| 恢复后的核心数据与备份前核对结果一致 | 满足 |
| Flyway 版本为 V9 | 满足 |
| 备份脚本可重复执行且不会覆盖旧文件 | 满足 |

## 9. 本次未做的事

- 没有执行 V10、V11、V12
- 没有把任何 dump 恢复到验收库
- 没有部署 Java 或前端
- 没有重启验收服务
- 没有删除历史备份、当前备份、临时卷或临时容器
- 没有提交或推送 Git

当前恢复容器 `phase2-v9-current-restore-pg` 已停止，卷 `phase2-v9-current-restore-data` 仍保留。历史恢复容器 `phase2-restore-verify-pg` 仍停止，卷 `phase2-restore-verify-data` 仍保留。验收栈六个长驻容器仍在运行。
