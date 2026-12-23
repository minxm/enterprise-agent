# Phase 2 · 员工邀请进入 main 前的代码变更审查

审查时间：2026-12-23 11:25–11:30（Asia/Shanghai）

本次只审查和整理工作区。没有执行 `git commit`、`git push`、`git reset`、`git checkout` 或 `git clean`。没有删除或覆盖未提交文件。没有修改数据库，没有执行迁移，没有启动、停止或重启容器，没有部署验收环境。没有读取或输出 `deploy/integration/.env`、`deploy/stack.env` 或其他秘密配置。

## 结论

**具备进入 `main` 的条件。**

当前未提交内容都属于员工邀请、V10–V12 迁移、隔离测试环境和对应文档。没有混入其他功能，没有发现必须排除的临时文件或秘密配置。V10、V11、V12 顺序正确，V1–V9 未改。Java、前端、测试与 2026-12-22 的集成测试报告一致。

这只表示源码可以进入 `main`。它不表示验收环境可以部署。`docs/project/phase-2-employee-invitation-deployment-readiness.md` 在 2026-12-23 的结论仍是暂不具备部署条件。

下面几项不阻止入库，但提交时要知情：

1. 2026-12-18 的设计和实现报告仍停在 V10 阶段，没有写 V11、V12。后续报告已经补上。
2. `AuthIntegrationTest`、`IdentityIntegrationTest`、`RegistrationIntegrationTest` 在最近一次邀请回归中未执行，不能算通过。
3. 接受失败后，邀请页会切到错误态，需要重新打开链接才能再试。这不影响令牌存储和租户隔离。

## 1. 当前分支和 Git 状态

核对命令：

```
git rev-parse --abbrev-ref HEAD
git rev-parse HEAD
git rev-parse origin/main
git status
git diff --cached --stat
git diff --stat HEAD
git stash list
git status --short --untracked-files=all
git status --ignored --short -- deploy/integration
```

| 项 | 实际值 |
| --- | --- |
| 分支 | `main` |
| HEAD | `6918565987ad57af531aae00904998914c849109` |
| `origin/main` | 同上 |
| 与远程 | `Your branch is up to date with 'origin/main'` |
| 暂存区 | 空。`no changes added to commit` |
| stash | 空 |
| 已跟踪修改 | 5 个文件，53 行新增，4 行删除 |
| 未跟踪 | 邀请源码、V10–V12、测试、隔离 Compose、项目文档 |

已跟踪修改：

- `backend-java/src/main/java/com/example/enterprise/config/SecurityConfig.java`
- `frontend/src/auth/RequireAuth.test.tsx`
- `frontend/src/layouts/MainLayout.tsx`
- `frontend/src/pages/login/index.tsx`
- `frontend/src/router/index.tsx`

`git diff HEAD -- backend-java/src/main/resources/db/migration/V1` 至 `V9` 无输出。`IdentityService`、JWT、`TenantContext`、Python、`deploy/docker-compose.stack.yml` 均无未提交修改。

工作区里没有看到其他用户或其他功能的未提交文件。本次没有覆盖、丢弃或改写这些现有文件。本报告是新增文件。

## 2. 员工邀请功能涉及的文件清单

对照设计、实现、V10–V12 和测试报告后，本次功能文件如下。实现报告 2026-12-18 的清单没有列出后来增加的 V11、V12、隔离测试环境和 V12 文档；这些文件当前都在工作区中。

### 2.1 修改

| 文件 | 变更 |
| --- | --- |
| `backend-java/src/main/java/com/example/enterprise/config/SecurityConfig.java` | 仅增加 `POST /api/auth/invitations/preview` 与 `/accept` 的 `permitAll` |
| `frontend/src/router/index.tsx` | 公开路由 `/invite`，登录后路由 `/invitations` |
| `frontend/src/layouts/MainLayout.tsx` | 列表接口成功后显示「员工邀请」 |
| `frontend/src/pages/login/index.tsx` | 接受成功后的登录提示 |
| `frontend/src/auth/RequireAuth.test.tsx` | 把 `/invitations` 列入需登录路径 |

### 2.2 新增：迁移

- `backend-java/src/main/resources/db/migration/V10__create_employee_invitation.sql`
- `backend-java/src/main/resources/db/migration/V11__recheck_employee_invitation_state.sql`
- `backend-java/src/main/resources/db/migration/V12__backfill_missing_tenant_employee_roles.sql`

### 2.3 新增：Java

- `backend-java/src/main/java/com/example/enterprise/invitation/InvitationAcceptanceController.java`
- `backend-java/src/main/java/com/example/enterprise/invitation/InvitationController.java`
- `backend-java/src/main/java/com/example/enterprise/invitation/InvitationRepository.java`
- `backend-java/src/main/java/com/example/enterprise/invitation/InvitationRequests.java`
- `backend-java/src/main/java/com/example/enterprise/invitation/InvitationService.java`
- `backend-java/src/main/java/com/example/enterprise/invitation/InvitationTokens.java`
- `backend-java/src/main/java/com/example/enterprise/invitation/InvitationViews.java`
- `backend-java/src/test/java/com/example/enterprise/invitation/InvitationServiceTest.java`
- `backend-java/src/test/java/com/example/enterprise/config/Phase2InvitationPostgresIT.java`

`BusinessSchemaGuard` 按 classpath 中全部 `V*.sql` 收集版本，加入 V10–V12 后不必改 Guard 代码。

### 2.4 新增：前端

- `frontend/src/api/invitations.ts`
- `frontend/src/auth/invitation.ts`
- `frontend/src/auth/invitation.test.ts`
- `frontend/src/pages/invite/index.tsx`
- `frontend/src/pages/invitations/index.tsx`
- `frontend/src/pages/invitations/invitations.test.tsx`

### 2.5 新增：隔离测试环境

- `deploy/integration/docker-compose.phase2-it.yml`
- `deploy/integration/.env.example`

### 2.6 新增：文档

- `docs/project/phase-2-employee-invitation-design.md`
- `docs/project/phase-2-employee-invitation-implementation.md`
- `docs/project/phase-2-employee-invitation-test-environment.md`
- `docs/project/phase-2-employee-invitation-integration-test.md`
- `docs/project/phase-2-employee-invitation-deployment-readiness.md`
- `docs/project/phase-2-tenant-default-role-initialization-design.md`
- `docs/project/phase-2-tenant-default-role-initialization-implementation.md`
- `docs/project/phase-2-employee-invitation-main-integration-review.md`（本报告）

没有遗漏实现和测试所依赖的源码文件。V11、V12 和 `Phase2InvitationPostgresIT` 都在未跟踪清单中。

## 3. 无关改动、秘密和潜在冲突

| 检查 | 结果 |
| --- | --- |
| 其他功能改动 | 无。5 个已跟踪 diff 都只服务邀请入口、路由、菜单和登录提示 |
| Python / Agent / 验收 Compose | 无未提交修改 |
| 临时文件、测试数据、构建产物 | 未跟踪清单中没有 `.log`、`dist`、验收脚本或结果 JSON |
| `deploy/integration/.env` | 存在于本机，但被 `.gitignore:5:.env` 忽略。`git status --ignored` 显示 `!! deploy/integration/.env`。本次没有读取该文件 |
| `.env.example` | 只有 `replace-me` 占位符和库名、端口，不含真实口令 |
| 文档中的口令 | 只出现环境变量名，没有写出真实值 |
| 与 `origin/main` 的冲突 | 当前 `main` 与远程相同，工作区改动都基于 `6918565`，没有需要先合并的远程新提交 |

`Phase2InvitationPostgresIT` 固定目标为 `127.0.0.1:55640/phase2_it`，并要求 `PHASE2_IT_DATABASE`、`POSTGRES_DB`、`POSTGRES_PORT`、`POSTGRES_HOST` 同时匹配。测试类里的口令是邀请用例夹具，不是验收环境口令。

潜在冲突不在 Git 合并，而在发布顺序：含 V10–V12 的 Java 包进入构建后，`BusinessSchemaGuard` 会要求目标库历史包含这些版本。把代码合入 `main` 不会自动迁移 `day119_accept`。

## 4. V10–V12 迁移检查

本地脚本按 Flyway 规则计算校验和：UTF-8 逐行、去掉行结束符后做 CRC32，再转为有符号 32 位整数。

| 版本 | 文件 | 校验和 | 与既有记录 |
| --- | --- | --- | --- |
| 1 | `V1__create_identity.sql` | 947618984 | 与 2026-12-23 验收库历史一致 |
| 2 | `V2__create_stored_file.sql` | -1190895524 | 同上 |
| 3 | `V3__create_contract.sql` | -1640215735 | 同上 |
| 4 | `V4__create_contract_version.sql` | 48515833 | 同上 |
| 5 | `V5__create_agent_conversation.sql` | -1268021835 | 同上 |
| 6 | `V6__grant_tenant_memory_permissions.sql` | -1355605372 | 同上 |
| 7 | `V7__create_approval_task.sql` | -1515158655 | 同上 |
| 8 | `V8__bind_approval_review.sql` | 2075061639 | 同上 |
| 9 | `V9__add_user_token_version.sql` | -716747109 | 同上 |
| 10 | `V10__create_employee_invitation.sql` | -15985656 | 与 2026-12-22 隔离库记录一致 |
| 11 | `V11__recheck_employee_invitation_state.sql` | -304100141 | 同上 |
| 12 | `V12__backfill_missing_tenant_employee_roles.sql` | -1447849604 | 与 2026-12-22 隔离库记录一致 |

本次没有连接 `phase2_it` 或 `day119_accept` 复核库内校验和。上表的“既有记录”来自此前报告，本地文件本次重新计算后一致。

### 4.1 顺序

Flyway 版本号是 10、11、12，接在已提交的 V9 之后。不能跳过 V10 只执行 V11，也不能在 V11 之前依赖接受事务提交。V12 依赖已有的 `business.role`、`business.role_permission`、`business.permission` 和 `business.tenant`，这些由 V1 建立。

### 4.2 V10

只新增对象，不改现有业务表：

- `business.employee_invitation`、`business.employee_invitation_audit`
- 角色检查只允许 `contract_manager`、`approver`
- `token_hash char(64)`，检查小写十六进制
- 同一租户同一登录名只能有一条 `pending`
- 复合外键依赖 V1 已有的 `app_user (id, tenant_id)`
- 两张新表 `FORCE ROW LEVEL SECURITY`，策略与现有租户表相同
- `business_app` 对邀请表 `SELECT/INSERT/UPDATE`，收回 `DELETE`；对审计表 `SELECT/INSERT`，收回 `UPDATE/DELETE`

V10 的状态函数按 `NEW` 行图像检查。延迟触发器会排队中间图像，所以接受流程需要 V11。

### 4.3 V11

只 `CREATE OR REPLACE FUNCTION business.employee_invitation_state_ok()`，触发时重读最终行。不改表结构，不改 V10 文件。`CREATE OR REPLACE` 保留 V10 授给 `business_app` 的 `EXECUTE`。

### 4.4 V12

- 先确认四个员工权限码存在
- 暂时关闭 `business.role`、`business.role_permission` 的 RLS，与 V6 相同
- 只插入缺失的 `contract_manager`、`approver`
- 只给本次 `RETURNING` 的新角色写标准权限
- 结束时重新 `ENABLE` 并 `FORCE` RLS
- 脚本中没有 `UPDATE`、`DELETE`、`user_role`、`tenant_admin`、`flyway_schema_history`

V12 不修补已经存在但权限漂移的角色。这与设计一致。

### 4.5 历史兼容

V1–V9 工作区内容与 HEAD 相同，校验和与验收库已执行历史一致。因此已有库的下一跳是 V10，然后 V11、V12，不会重跑身份表或改已有用户、合同、审批行。正式迁移账号仍是 `business_migrator`。

## 5. Java、前端、测试和文档一致性

| 主题 | 代码 | 文档 / 测试 |
| --- | --- | --- |
| 管理接口 | `InvitationController`：`POST/GET /api/v1/invitations`，`POST /api/v1/invitations/{id}/revoke` | 设计与实现报告路径一致 |
| 公开接口 | `InvitationAcceptanceController`：`POST /api/auth/invitations/preview`、`/accept` | `SecurityConfig` 只放开这两条 POST |
| 权限 | `InvitationService.openManagedTenant` 检查 `tenant:manage` | 设计要求邀请接口自己检查该权限 |
| 请求体 | 创建只有 `loginName`、`roleCode`；未知字段拒绝 | 实现报告一致 |
| 令牌 | 32 字节 URL-safe Base64，库中只存 SHA-256 十六进制 | V10 列类型和检查一致 |
| 链接 | `/invite#{tenantCode}.{token}` | 前端从 hash 解析，不写入存储 |
| 接受事务 | 条件认领、建号、赋角色、回写用户、写审计 | 失败回滚；缺角色返回「邀请角色不可用」 |
| 前端菜单 | 列表成功才显示入口；403 显示无权 | 实现报告一致。设计稿仍写“所有登录用户看到同一组菜单”，那是实现前的现状 |
| 角色权限 | V12 与 `IdentityService` 映射相同 | V12 实现报告一致 |

文档时间线：

| 文档 | 日期 | 当时范围 | 与当前代码 |
| --- | --- | --- | --- |
| 设计 | 2026-12-18 | V10 方案 | 主流程仍成立。未写 V11、V12 |
| 实现 | 2026-12-18 | V10 代码 | 文件清单未列 V11、V12。第 10 节仍写 V10 尚未在任何库执行 |
| 测试环境 | 2026-12-18 | 建立 `phase2_it` | 与当前 Compose 和示例环境文件一致 |
| V12 设计 / 实现 | 2026-12-22 | 角色补齐 | 与当前 V12 脚本一致 |
| 集成测试 | 2026-12-22 | V12 后回归 | 与当前测试类方法一致 |
| 部署准备 | 2026-12-23 | 验收环境只读核查 | 结论是暂不具备部署条件，与“代码可入 main”分开 |

这些过时句子是历史记录，不是缺文件。若希望文档与当前代码完全同步，应另开任务更新 2026-12-18 的设计和实现报告，而不是在本次审查里改写它们。

## 6. 现有测试证据

以 `docs/project/phase-2-employee-invitation-integration-test.md`（2026-12-22）为准。本次审查没有重跑测试。

| 类别 | 报告结果 | 本次是否重跑 |
| --- | --- | --- |
| 源码检查 | 完成 | 本次重新核对了文件和关键路径 |
| `InvitationServiceTest` | 16 通过，失败 0，跳过 0 | 未重跑 |
| `JwtServiceTest` | 10 通过 | 未重跑 |
| `TenantContextTest` | 5 通过 | 未重跑 |
| `Phase2InvitationPostgresIT` | 15 通过，失败 0，跳过 0 | 未重跑 |
| 前端 Vitest | 28 个文件，137 通过 | 未重跑 |
| 前端生产构建 | 退出码 0 | 未重跑 |
| `AuthIntegrationTest` | 未执行 | 未执行 |
| `IdentityIntegrationTest` | 未执行 | 未执行 |
| `RegistrationIntegrationTest` | 未执行 | 未执行 |
| 浏览器端到端 | 未执行 | 未执行 |

`InvitationServiceTest` 当前仍有 16 个业务用例。`Phase2InvitationPostgresIT` 当前仍包含迁移历史、邀请闭环、缺角色回滚、V12 回归、并发和租户隔离等方法，与报告描述相符。

Mock 通过不能代替真实 PostgreSQL。真实库证据只覆盖 `phase2_it`，不覆盖验收库。未执行的全量身份集成测试不能写成已经通过。对“代码进入 main”而言，邀请专项测试和隔离库回归已经具备；对“部署验收环境”而言，还要另做备份、迁移和发布。

## 7. 是否具备进入 main 的条件

**具备。**

依据：

1. 工作区改动全部属于本次功能，没有无关文件或其他用户改动需要拆开。
2. 应入库的源码、迁移、测试、隔离环境示例和文档都在。
3. 秘密文件已被忽略，示例文件不含真实口令。
4. V1–V9 未改，V10–V12 顺序和内容与已通过的隔离库验证一致。
5. Java、前端和测试与当前实现一致。
6. 2026-12-22 的真实 PostgreSQL 邀请回归结论为通过。

不具备的是验收部署，不是代码入库。部署仍缺：当前库可恢复备份、以 `business_migrator` 执行 V10–V12、再替换 Java 和前端。

## 8. 建议的提交范围和说明

本次没有提交。若确认入库，建议一次提交包含第 2 节全部文件，并排除：

- `deploy/integration/.env`
- 任何 `.env`、`deploy/stack.env`
- 本地构建产物和测试日志

建议提交说明：

```
Add tenant employee invitations and backfill missing employee roles.

Admins can invite contract managers and approvers without changing the
single-tenant user model. Persist only invitation token digests, keep
accept and revoke inside the current tenant, and add V10-V12 so existing
databases can create the invitation tables and restore missing employee
roles without rewriting roles that already exist.
```

提交后仍不要部署 `day119accept`，也不要把这次合并当成迁移已经执行。

## 9. 本次未做的事

- 没有 `git add`、`commit` 或 `push`
- 没有改邀请实现、迁移或测试
- 没有重跑 Mock、Vitest、真实 PostgreSQL 或生产构建
- 没有连接 `phase2_it` 或 `day119_accept`
- 没有改验收环境

审查结束后，原有未提交文件都还在。新增的只有本报告。
