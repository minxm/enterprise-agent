# Phase 2 · 成员管理实现

实现时间：2026-12-24 13:36–13:49（Asia/Shanghai）  
仓库：`D:\enterprise-agent`  
分支：`main`  
`HEAD`：`62c88a7`

依据 `docs/project/phase-2-member-management-design.md` 完成成员管理第一版。没有新增数据库迁移，没有修改 V1–V12，没有连接或修改 `day119accept`，没有部署或重启 Docker，没有提交或推送 Git。

## 结论

**开发与隔离库测试已完成，具备进入独立集成验收的条件。本次没有部署，验收环境仍未包含成员管理。**

四个成员接口、管理员页面和侧栏入口已经落地。真实 PostgreSQL 测试只连接 `127.0.0.1:55640/phase2_it`。Mock 测试、跳过测试和真实库测试分开记录。跳过结果不算通过。

## 1. 实际新增和修改文件

新增：

- `backend-java/src/main/java/com/example/enterprise/member/MemberController.java`
- `backend-java/src/main/java/com/example/enterprise/member/MemberService.java`
- `backend-java/src/main/java/com/example/enterprise/member/MemberRepository.java`
- `backend-java/src/main/java/com/example/enterprise/member/MemberRequests.java`
- `backend-java/src/main/java/com/example/enterprise/member/MemberViews.java`
- `backend-java/src/test/java/com/example/enterprise/member/MemberServiceTest.java`
- `backend-java/src/test/java/com/example/enterprise/member/MemberControllerTest.java`
- `backend-java/src/test/java/com/example/enterprise/config/Phase2MemberPostgresIT.java`
- `frontend/src/api/members.ts`
- `frontend/src/api/members.test.ts`
- `frontend/src/pages/members/index.tsx`
- `frontend/src/pages/members/members.test.tsx`
- `docs/project/phase-2-member-management-implementation.md`

修改：

- `frontend/src/layouts/MainLayout.tsx`
- `frontend/src/router/index.tsx`
- `frontend/src/auth/RequireAuth.test.tsx`

没有修改 `IdentityController`、`IdentityService`、`TenantContext`、JWT 签发、注册登录、员工邀请业务代码、Python 服务、Compose 文件和 V1–V12 迁移。`docs/project/phase-2-member-management-design.md` 与既有未跟踪文件 `docs/project/phase-2-acceptance-environment-recheck.md` 保持原样，本次没有改它们。

## 2. 四个 API 的实现情况

| 方法与路径 | 认证 | 权限 | 实现情况 |
| --- | --- | --- | --- |
| `GET /api/v1/members` | JWT | `tenant:manage` | 已实现。返回当前租户成员，按 `login_name` 排序 |
| `GET /api/v1/members/{userId}` | JWT | `tenant:manage` | 已实现。当前租户不可见用户返回 404「用户不存在」 |
| `POST /api/v1/members/{userId}/role` | JWT | `tenant:manage` | 已实现。请求体只接受 `roleCode` 为 `contract_manager` 或 `approver` |
| `POST /api/v1/members/{userId}/disable` | JWT | `tenant:manage` | 已实现。只停用当前租户普通员工 |

响应字段为 `id`、`loginName`、`displayName`、`status`、`roles`、`createdAt`。角色项只有 `code` 和 `name`。列表和详情不返回 `password_hash`、`token_version`。

角色调整规则：

- `tenant_admin` 不能作为目标角色，返回 400「成员角色不合法」。
- 目标用户含 `tenant_admin` 时返回 409「不能调整管理员角色」。
- 目标租户缺少对应角色行时返回 409「成员角色不可用」，不补建角色。
- 已是该单一员工角色时直接返回当前详情。
- 否则先删除该用户的 `contract_manager` / `approver` 行，再插入请求中的员工角色。删除范围不包含 `tenant_admin`。
- 异常双员工角色会被收成请求中的那一个员工角色。真实库用例 `abnormalDoubleEmployeeRolesAreCollapsedWithoutTouchingAdmin` 已覆盖。

停用规则：

- 不能停用当前登录用户，返回 409「不能停用当前账号」。
- 不能停用管理员，返回 409「不能停用管理员账号」。
- 保留「不能停用当前租户唯一的管理员账号」检查。
- 只能停用角色全部为普通员工角色的用户。
- 已停用成员再次停用返回 409「成员已停用」。
- 不删除用户、角色、合同或邀请记录。没有重新启用接口。

未登录访问由 `SecurityConfig` 的 `anyRequest().authenticated()` 拒绝，控制器在缺少 `AuthenticatedUser` 时也返回 401「未认证」。普通员工调用成员服务返回 403「无权管理成员」。

## 3. 权限与租户隔离实现

成员接口沿用邀请管理的检查顺序：

1. 当前用户已认证。
2. `TenantContext` 必须与 JWT 中的租户一致。
3. `IdentityRepository.applyTenant` 在事务内执行 `set_config('app.tenant_id', ?, true)`。
4. `IdentityService.hasPermission(userId, "tenant:manage")`。该权限只属于 `tenant_admin`。

租户只取自已验证 JWT 写入的 `TenantContext`。控制器和请求体都不接收业务 `tenantId`。`ChangeMemberRoleRequest` 使用 `@JsonIgnoreProperties(ignoreUnknown = false)`。查询和更新都走 RLS：`app_user`、`role`、`user_role` 仍是 `FORCE ROW LEVEL SECURITY`。

真实库结果：

- 租户 A 管理员列表只看到本租户管理员和员工，看不到租户 B 登录名。
- 租户 A 管理员读取、改角色、停用租户 B 用户 id，均返回 404，租户 B 角色和状态不变。
- 租户 A 上下文查询租户 B 用户行数为 0；对租户 B 用户执行停用更新行数为 0。
- 连接身份为 `database=phase2_it user=business_app rolsuper=false`，JDBC 目标 `127.0.0.1:55640/phase2_it`。

`MemberControllerTest.forgedTenantIdDoesNotChangeTheAuthenticatedTenant` 在请求体和查询参数中放入伪造 `tenantId`。若未知字段被拒绝则返回 400 且不调用服务；若请求进入服务，传入的仍是已认证管理员的租户。列表接口带伪造 `tenantId` 查询参数时仍返回 200，且响应不含 `passwordHash`、`tokenVersion`。

## 4. 停用和 JWT 失效实现

停用使用单条更新，不调用 `AuthService.logout` 或 `AuthRepository.incrementTokenVersion`。现有加版本方法要求用户仍为 `active`，停用后再调用不会增加版本。

```sql
update business.app_user
set status = 'disabled',
    token_version = token_version + 1,
    updated_at = now()
where id = ?
  and tenant_id = ?
  and status = 'active'
  and token_version >= 0
  and token_version < 2147483647
```

更新行数必须为 1。成功后：

- `status` 为 `disabled`。
- `token_version` 比停用前大 1。
- `AuthService.authenticate` 因用户非 `active` 且版本不匹配返回空。`BearerTokenFilter` 据此不建立认证，后续业务请求为 401。
- 该员工重新登录失败，返回 401。
- 再次停用仍为 409，`token_version` 不再增加。

角色调整不增加 `token_version`，也不改 JWT。权限每次查库，切换到 `approver` 后该员工获得 `approval:decide`，失去 `contract:write`。

## 5. 前端页面和入口

- 新增已登录路由 `/members`，挂在现有 `RequireAuth` 和 `MainLayout` 下。
- 侧栏「成员管理」紧挨「员工邀请」之前。成员菜单单独调用 `listMembers()` 探测；邀请菜单仍只根据 `listInvitations()` 显示或隐藏。
- 页面标题「成员管理」。列表列：登录账号、姓名、角色、账号状态、操作。
- 管理员行不显示角色选择、调整角色和停用。
- 普通员工可在「合同管理员」「审批人」之间调整角色。
- 仅启用状态的普通员工显示「停用」。已停用员工仍可改角色，不显示停用，也不显示启用。
- 角色调整和停用成功后都通过 `refreshMembersAfter` 重新拉取列表。
- 操作失败把错误写入页面 `Alert`，不静默吞掉。
- 普通员工直接打开 `/members` 时，列表接口 403，页面显示「无权管理成员」。`request.ts` 只在 HTTP 401 时清除登录态，403 不会登出。

生产构建产物 `frontend/dist/assets/index-DPc7z4xX.js` 含 `/members`、`/api/v1/members`、`成员管理`、`无权管理成员`、`调整角色`。该构建没有部署到 `day119accept`。

## 6. 测试执行结果

执行时间：2026-12-24 13:47–13:49（Asia/Shanghai）。未连接 `day119accept`、`day119_accept`、生产库或 `it_day104`。

### 6.1 Java Mock / 无数据库测试

命令：`MemberServiceTest,MemberControllerTest,InvitationServiceTest,JwtServiceTest,TenantContextTest`

| 测试类 | 类型 | 通过 | 失败 | 跳过 |
| --- | --- | --- | --- | --- |
| `MemberServiceTest` | Mock | 12 | 0 | 0 |
| `MemberControllerTest` | MockMvc | 3 | 0 | 0 |
| `InvitationServiceTest` | Mock 回归 | 16 | 0 | 0 |
| `JwtServiceTest` | 无数据库回归 | 10 | 0 | 0 |
| `TenantContextTest` | 无数据库回归 | 5 | 0 | 0 |
| 合计 | | 46 | 0 | 0 |

Maven 退出码 0。这些结果不是真实 PostgreSQL 通过。

### 6.2 真实 PostgreSQL 集成测试

目标：`127.0.0.1:55640/phase2_it`。容器 `phase2-it-postgres` 当时为 `Up 22 hours (healthy)`。本次没有启动、停止或重启 Docker。

加载 `deploy/integration/.env` 后补上测试要求的 `PHASE2_IT_DATABASE=phase2_it` 和 `POSTGRES_HOST=127.0.0.1`。报告不记录口令。

| 测试类 | 通过 | 失败 | 跳过 |
| --- | --- | --- | --- |
| `Phase2MemberPostgresIT` | 8 | 0 | 0 |
| `Phase2InvitationPostgresIT` | 15 | 0 | 0 |
| 合计 | 23 | 0 | 0 |

库身份：

- 邀请套件：`PHASE2_DB_IDENTITY database=phase2_it user=business_app rolsuper=false server_version=16.15 (Debian 16.15-1.pgdg12+2) jdbc_target=127.0.0.1:55640/phase2_it`
- 成员套件：`PHASE2_MEMBER_DB_IDENTITY database=phase2_it user=business_app rolsuper=false jdbc_target=127.0.0.1:55640/phase2_it`
- Flyway：`PHASE2_MIGRATION executed=0 repeat=0 versions=[1:true, 2:true, 3:true, 4:true, 5:true, 6:true, 7:true, 8:true, 9:true, 10:true, 11:true, 12:true]`

成员真实库覆盖：员工 403、管理员只看本租户、跨租户 404、不能授予或调整管理员、员工角色替换、异常双角色收拢、不能停用自己/管理员/已停用成员、停用后 `token_version + 1`、旧认证失效、重新登录失败、邀请创建接受仍可用、RLS 隐藏并拒绝更新外租户用户。

无 `PHASE2_IT_DATABASE` 和数据库口令时，同一对集成类结果为通过 0、失败 0、跳过 23。该次跳过不是真实库通过。

### 6.3 前端 Vitest

`npm test` 退出码 0。`Test Files 30 passed (30)`，`Tests 144 passed (144)`，失败 0，跳过 0。

其中成员相关：

- `frontend/src/pages/members/members.test.tsx`：5 通过。覆盖管理员列表和操作、员工无菜单且页面显示无权、角色选项只有两个员工角色、管理员行无改角色和停用、已停用员工无停用按钮、操作错误可见。
- `frontend/src/api/members.test.ts`：2 通过。停用成功后重新拉列表；失败不拉列表。
- `frontend/src/auth/RequireAuth.test.tsx`：`/members` 已纳入未登录跳转登录页。
- `frontend/src/pages/invitations/invitations.test.tsx`：5 通过，邀请页面回归。

Vitest 使用静态 markup，不是浏览器端到端验收。

### 6.4 前端生产构建

`npm run build` 退出码 0。`tsc --noEmit` 与 `vite build` 成功。产物：

- `dist/assets/index-DPc7z4xX.js` 1,404.12 kB
- `dist/assets/index-DDvDeO1V.css` 1.66 kB

仅有既有的 chunk 体积警告。构建产物未部署。

### 6.5 未运行或不能当作通过的测试

- `AuthIntegrationTest`、`IdentityIntegrationTest`、`RegistrationIntegrationTest` 需要开发数据源、Redis 和 `BUSINESS_APP_PASSWORD`。本次没有跑，不能记为通过。
- 未执行无凭据的全量 `mvn test` 作为成员管理通过依据。缺少数据源口令时，部分 Spring 上下文测试会失败或跳过，那些结果与本次成员功能无关。
- 没有在浏览器中打开 `/members` 做人工验收。
- 没有对 `day119accept` 做部署后验收。

## 7. 未完成事项和风险

未完成、且本次明确不做：

- 重新启用员工。
- 部门、组织架构、批量导入。
- 成员操作审计平台。
- 部署 Java / 前端，或改 `day119accept`。
- 修复既有 `/api/v1/identity/users` 对任意已登录用户开放的缺口。

风险：

1. `/api/v1/identity/users` 仍不检查 `tenant:manage`。成员管理不依赖它。
2. 角色调整后旧 JWT 仍有效，只是权限立即按数据库变化。页面在操作后重新拉列表。
3. 已发出且未过期的内部调用票据不在本次清理范围。停用后该用户不能再通过 Java 业务接口发起新请求。
4. 第一版不能重新启用。恢复需另开任务。
5. `Phase2MemberPostgresIT` 与邀请套件一样，会在 `phase2_it` 留下测试租户。没有清理该库，也没有动 `phase2-it-postgres-data`。
6. 真实库停用后的 JWT 失效是通过 `AuthService.authenticate` 返回空来证明的，没有再拉起完整 HTTP 过滤器链。现有 `BearerTokenFilter` 在认证为空时不建立登录态。
7. 当前运行中的验收 Java / 前端仍是邀请部署版本，不含成员管理。把本次构建换上去之前，需要单独的集成验收指令。成员管理不需要新迁移，但仍要替换应用进程才能对外提供接口。

## 8. 是否具备进入独立集成验收的条件

**具备。**

理由：

- 四个 API、权限检查、RLS 隔离、角色替换和单条停用更新已经实现。
- 隔离库 `phase2_it` 上成员 8 项、邀请回归 15 项全部通过，Flyway 仍为 V1–V12 且 `executed=0`。
- 前端 Vitest 144 项和生产构建通过。
- 不需要新迁移，也不需要改 V1–V12。

独立集成验收仍需下一步指令。本次到开发、测试和本报告为止，没有部署，没有提交 Git。
