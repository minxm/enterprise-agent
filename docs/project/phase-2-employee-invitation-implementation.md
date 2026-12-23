# Phase 2 · 员工邀请实现

实现时间：2026-12-18

依据 `docs/project/phase-2-employee-invitation-design.md` 和当前代码完成邀请闭环。没有执行数据库迁移，没有连接验收库改数据，没有部署或重启，没有提交 Git。

## 结论

**实现完成，可以进入独立数据库集成测试。**

代码、V10 迁移和单元测试已经齐。验收库还没有 V10。新的 Java 进程在启动时会核对 Flyway 版本，未迁移前不能把这次构建换成正在运行的服务。

## 1. 修改文件清单

新增：

- `backend-java/src/main/resources/db/migration/V10__create_employee_invitation.sql`
- `backend-java/src/main/java/com/example/enterprise/invitation/InvitationTokens.java`
- `backend-java/src/main/java/com/example/enterprise/invitation/InvitationRequests.java`
- `backend-java/src/main/java/com/example/enterprise/invitation/InvitationViews.java`
- `backend-java/src/main/java/com/example/enterprise/invitation/InvitationRepository.java`
- `backend-java/src/main/java/com/example/enterprise/invitation/InvitationService.java`
- `backend-java/src/main/java/com/example/enterprise/invitation/InvitationController.java`
- `backend-java/src/main/java/com/example/enterprise/invitation/InvitationAcceptanceController.java`
- `backend-java/src/test/java/com/example/enterprise/invitation/InvitationServiceTest.java`
- `frontend/src/api/invitations.ts`
- `frontend/src/auth/invitation.ts`
- `frontend/src/auth/invitation.test.ts`
- `frontend/src/pages/invitations/index.tsx`
- `frontend/src/pages/invitations/invitations.test.tsx`
- `frontend/src/pages/invite/index.tsx`

修改：

- `backend-java/src/main/java/com/example/enterprise/config/SecurityConfig.java`
- `frontend/src/router/index.tsx`
- `frontend/src/layouts/MainLayout.tsx`
- `frontend/src/pages/login/index.tsx`
- `frontend/src/auth/RequireAuth.test.tsx`

没有改 `IdentityService`、`TenantContext`、JWT、角色表或 Python。

## 2. V10 迁移说明

`V10__create_employee_invitation.sql` 只新增两张表。

`business.employee_invitation` 保存邀请 ID、`tenant_id`、登录名、角色码、令牌 SHA-256、创建人、状态、过期时间、接受时间 `used_at`、撤销时间 `revoked_at`、接受后的用户 ID 和创建时间。角色检查只允许 `contract_manager` 和 `approver`。同一租户、同一登录名只能有一条 `pending`。令牌摘要全局唯一。

状态检查是 `DEFERRABLE INITIALLY DEFERRED`。接受时可以先把行标成已接受并写入 `used_at`，随后再写入新用户 ID。提交时两者必须同时存在。创建用户或分配角色失败会回滚这次认领。

`business.employee_invitation_audit` 只允许插入。动作是 `invitation.create`、`invitation.revoke`、`invitation.accept`。明细只有登录名和角色码。

两张表都 `FORCE ROW LEVEL SECURITY`，策略与 `app_user` 相同。`business_app` 对邀请表可查、插、改，不能删；对审计表可查、插，不能改、不能删。

本次没有执行这条迁移。

## 3. API 接口清单

| 方法与路径 | 认证 | 权限 | 作用 |
| --- | --- | --- | --- |
| `POST /api/v1/invitations` | JWT | `tenant:manage` | 创建。响应含一次性 `invitePath` |
| `GET /api/v1/invitations` | JWT | `tenant:manage` | 当前租户列表。过期的 `pending` 显示为 `expired` |
| `POST /api/v1/invitations/{id}/revoke` | JWT | `tenant:manage` | 撤销未接受且未过期的邀请 |
| `POST /api/auth/invitations/preview` | 无 | 无 | 按租户编码和令牌预览 |
| `POST /api/auth/invitations/accept` | 无 | 无 | 认领邀请并建号 |

创建体只有 `loginName`、`roleCode`。接受体是 `tenantCode`、`token`、`displayName`、`password`，可选 `loginName` 只做核对。未知字段拒绝。列表和审计不返回令牌或摘要。

有效期由服务端写成 7 天。

## 4. 前端页面和路由

- `/invite` 在登录保护之外。从 hash 读取 `租户编码.令牌`，预览后只填写姓名和密码。不能改企业或角色。
- `/invitations` 在现有 `MainLayout` 内。能创建、看状态、复制链接、撤销未接受的邀请。
- 侧栏「员工邀请」只在邀请列表接口成功后出现。没有 `tenant:manage` 时接口返回 403，菜单不出现，直接打开页面也只显示无权。
- 接受成功后进入登录页，并提示企业编码和登录名。登录页原有的企业注册成功提示还在。

公开的预览和接受用 `fetch`，不带 JWT，不把令牌写入 `sessionStorage`。

## 5. 从创建到接受

1. 租户管理员提交登录名和员工角色。服务端用 JWT 里的租户和用户，并检查 `tenant:manage`。
2. 本租户已有该登录名，或已有未过期的待处理邀请，则拒绝。已过期的待处理行先标成 `expired`。
3. 生成 32 字节令牌。响应里的链接是 `/invite#{tenantCode}.{token}`。管理员复制后自行发送。
4. 员工打开链接。服务端用租户编码找到租户，设置 `app.tenant_id`，再按令牌摘要查找。
5. 邀请仍有效时，条件更新把它标成已接受。只有更新到一行才继续。
6. 接受过程会清掉调用方的登录态，再把租户上下文设成邀请上的租户，然后调用现有 `IdentityService.createUser` 和 `assignRole`。登录名和角色都来自行内，不来自客户端。
7. 写入接受用户 ID 和 `invitation.accept` 审计。员工再到登录页用该企业编码登录。

## 6. 令牌安全存储

令牌是 `SecureRandom` 的 32 字节，URL-safe Base64、无填充。数据库只存这段字符串 UTF-8 的 SHA-256 小写十六进制，列类型 `char(64)`，并检查只能是 64 位小写十六进制。

明文只出现在创建响应和员工浏览器的 hash 里。不进表、不进审计、不进异常文案。密码仍用现有 BCrypt，不拿来做令牌查找。

## 7. 并发控制

接受先执行：

```sql
update business.employee_invitation
set status = 'accepted', used_at = now()
where id = ?
  and status = 'pending'
  and used_at is null
  and accepted_user_id is null
  and revoked_at is null
  and expires_at > now()
```

影响行数不是 1 就停止，不建用户。第二个请求会等到第一行锁释放，再看到已接受或已过期。

`create`、`revoke`、`preview`、`accept` 都是一个 `@Transactional`。认领、建号、赋角色、补用户 ID 和审计在同一个事务里。后面任一步抛错，认领一并回滚，不会留下已接受但没有用户、或有用户但没有角色的结果。

## 8. 租户隔离

管理接口的租户来自 JWT。`tenant:manage` 不成立则 403。撤销时 RLS 看不到别的租户的邀请，返回不存在。

公开接口只接收租户编码。先查无 RLS 的 `business.tenant`，再 `set_config`，然后按摘要查询。改掉编码后，另一租户的邀请不可见，文案仍是「邀请无效」。

接受建号前会清掉已有认证，避免 `IdentityService.createUser` 沿用调用方 JWT 里的租户。新用户属于邀请上的租户。

## 9. 测试执行结果

Java，未连接数据库：

- `InvitationServiceTest`：16 项通过。覆盖管理员创建、员工拒绝、角色白名单、只存摘要、接受后的租户和角色、拒绝 `tenant_admin`、过期、撤销、已使用、错误令牌、跨租户、建号失败不写审计、赋角色失败不绑定、并发只有一次成功、同租户重名拒绝，以及 V10 脚本里的 RLS、授权和角色约束。
- `JwtServiceTest`：10 项通过。
- `TenantContextTest`：5 项通过。

这些测试用模拟仓库验证调用顺序和失败后的停止点。它们不能代替 PostgreSQL 上的锁、RLS 和事务回滚。

前端：

- `npx tsc --noEmit` 通过。
- `npm test`：28 个文件、137 项通过。包含邀请页面、登录、注册和路由保护。

没有跑 Python 测试，这次没有改 Python。

没有跑 `RegistrationIntegrationTest`、`IdentityIntegrationTest`、`AuthIntegrationTest`。它们会启动 dev 配置并核对 Flyway 版本。当前验收库没有 V10，启动检查会认为迁移未完成。按本次限制，没有为了跑这些测试去迁移验收库。

## 10. 未完成事项和已知风险

- V10 尚未在任何库执行。独立集成测试要先在测试库迁移，再验证真实的行锁、RLS 和回滚。
- 正在运行的服务仍是迁移前的构建。这次没有替换它。
- 接受失败没有单独的审计行。现有审计要求操作者已经是 `app_user`，失败发生在建号之前，而且失败事务不能留下审计。失败只通过现有身份异常处理记下不含令牌的原因。
- 预览用应用时钟判断过期，认领用数据库 `now()`。时钟偏差很大时，以数据库更新结果为准。
- 其他租户里的同名登录名仍是另一个用户。邀请不会把同一个人加入第二个租户。

## 明确结论

实现完成，可以进入独立数据库集成测试。
