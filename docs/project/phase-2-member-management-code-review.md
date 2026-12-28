# Phase 2 · 成员管理进入独立集成验收前的代码审查

审查时间：2026-12-24 13:52–14:15（Asia/Shanghai）  
仓库：`D:\enterprise-agent`  
分支：`main`  
`HEAD`：`62c88a7`

本次只审查成员管理新增代码及其直接依赖。没有重新开发功能，没有重复执行已经通过的完整测试套件，没有连接或修改 `day119accept`，没有修改 V1–V12，没有部署或重启容器，没有提交或推送 Git。

## 结论

**可以进入独立集成验收。**

对照设计文档检查后，没有发现必须先修复的产品缺陷。四个成员接口都检查 `tenant:manage`，租户只来自已验证 JWT / `TenantContext`，角色调整限制在两个员工角色并做替换，停用在同一条 `UPDATE` 中改状态并增加 `token_version`。前端菜单探测、无权提示、管理员行隐藏操作、成功后刷新和失败提示与设计一致。

这只表示源码可以进入独立集成验收。它不表示已经部署，也不表示 `day119accept` 已经具备成员管理验收条件。

## 1. 审查范围和 Git 工作区状态

审查对象：

- 设计：`docs/project/phase-2-member-management-design.md`
- 实现报告：`docs/project/phase-2-member-management-implementation.md`
- 后端：`backend-java/src/main/java/com/example/enterprise/member/`
- 直接依赖：`TenantContext`、`BearerTokenFilter`、`TenantContextFilter`、`SecurityConfig`、`IdentityService.hasPermission`、`IdentityRepository.applyTenant` / `userHasPermission`、`AuthService.authenticate`、V1 RLS 策略
- 前端：`frontend/src/api/members.ts`、`frontend/src/pages/members/index.tsx`、`frontend/src/layouts/MainLayout.tsx`、`frontend/src/router/index.tsx`、`frontend/src/api/request.ts`
- 相关测试源码：`MemberServiceTest`、`MemberControllerTest`、`Phase2MemberPostgresIT`、`members.test.ts`、`members.test.tsx`

未纳入本次改动、只作为既有边界记录：

- `/api/v1/identity/users` 仍只要求已登录
- 注册、登录、JWT 签发、员工邀请业务逻辑
- Python、Compose、部署配置

Git 工作区：

| 项 | 实际值 |
| --- | --- |
| 分支 | `main`，与 `origin/main` 一致 |
| HEAD | `62c88a74449f530c0f461ed170e5d4dbd790092f` |
| 已修改未暂存 | `frontend/src/auth/RequireAuth.test.tsx`、`frontend/src/layouts/MainLayout.tsx`、`frontend/src/router/index.tsx` |
| 未跟踪 | 成员管理后端与测试、前端成员 API / 页面 / 测试、设计文档、实现报告、本审查报告将写入的路径，以及既有 `docs/project/phase-2-acceptance-environment-recheck.md` |

没有暂存文件。没有改 V1–V12。`docs/project/phase-2-acceptance-environment-recheck.md` 不是本次成员管理产物。

## 2. 设计要求与实际实现对照

### 2.1 权限与租户隔离

| 设计要求 | 实际实现 | 对照结果 |
| --- | --- | --- |
| 四个 API 都要求已登录且具备 `tenant:manage` | `MemberController` 四个方法都取当前 `AuthenticatedUser`。`list` / `get` / `changeRole` / `disable` 都先走 `openManagedTenant`，其中调用 `identity.hasPermission(..., "tenant:manage")`。`SecurityConfig` 对 `/api/v1/members` 走 `anyRequest().authenticated()` | 符合 |
| 无 `tenant:manage` 返回 403「无权管理成员」 | `openManagedTenant` 在权限不足或 `TenantContext` 与 JWT 租户不一致时抛 403 | 符合 |
| 租户只来自 JWT / `TenantContext` | `TenantContext.getTenantId()` 优先取已验证 `AuthenticatedUser.tenantId()`。`BearerTokenFilter` 在 `authenticate` 成功后写入该租户。`TenantContext` 注释和实现都不读 URL、Body 或普通请求头 | 符合 |
| 请求不得指定 `tenantId` | 列表、详情、停用没有 `tenantId` 参数。角色调整请求体只有 `roleCode`，并标注 `@JsonIgnoreProperties(ignoreUnknown = false)`。查询参数 `tenantId` 控制器不绑定 | 符合 |
| 先 `applyTenant`，再按 RLS 读写 | `openManagedTenant` 调用 `identities.applyTenant(tenantId)`，内部是事务内 `set_config('app.tenant_id', ?, true)`。服务方法均 `@Transactional`。`hasPermission` 也会再次 `openTenant()` | 符合 |
| 跨租户 `userId` 不可读、改、停用 | `findMember` 只按 id 查询，依赖 RLS。不可见时 404「用户不存在」。角色替换和停用都先 `requireMember` | 符合 |
| 不返回密码哈希、`token_version` | `MemberView` 只有 `id`、`loginName`、`displayName`、`status`、`roles`、`createdAt`。仓储查询也不选这两列 | 符合 |

RLS 证据：

- `V1__create_identity.sql` 对 `app_user`、`role`、`user_role`、`role_permission` 均 `ENABLE` 且 `FORCE ROW LEVEL SECURITY`。
- 策略是 `tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid`。`app.tenant_id` 为空时看不到任何租户行，失败方向是关闭而不是放开。
- `MemberRepository.listMembers` / `findMember` / `listRoles` / `findRoleIdByCode` 不在 SQL 里写 `tenant_id`，隔离依赖上述 RLS。`disableMember` 额外带 `tenant_id = ?`。
- `set_config(..., true)` 只在当前事务有效。成员服务方法有 `@Transactional`，因此 `applyTenant` 与后续查询在同一事务、同一业务连接上。
- `IdentityRepository.userHasPermission` 要求目标用户 `status = 'active'`，停用后的管理员即使旧逻辑漏检，也不能再通过 `tenant:manage`。实际请求还会先被 `AuthService.authenticate` 因非 `active` 拒绝。

伪造租户的路径：

- 路径参数是 `userId`，不是租户 id。跨租户 `userId` 在 RLS 下不可见。
- 请求体多传 `tenantId` 时，按当前注解应触发 `HttpMessageNotReadableException`，`GlobalExceptionHandler` 返回 400「请求参数不合法」。
- 即使未知字段被忽略，`MemberService` 仍只使用 JWT 租户，不会改用请求里的值。
- `X-Tenant-Id` 一类请求头没有读取点。

`IdentityController` 没有写角色接口。`POST /api/v1/identity/user-roles/check` 只检查能否关联，不写入。成员接口不能通过其他成员入口授予 `tenant_admin`。

### 2.2 角色调整

| 设计要求 | 实际实现 | 对照结果 |
| --- | --- | --- |
| 只允许 `contract_manager`、`approver` | 请求体 `@Pattern(regexp = "^(contract_manager\|approver)$")`，服务层再次 `requireEmployeeRole`。`tenant_admin` 返回 400「成员角色不合法」 | 符合 |
| 不能调整管理员 | `rejectAdminTarget` 在目标角色含 `tenant_admin` 时返回 409「不能调整管理员角色」 | 符合 |
| 替换而不是追加 | 非幂等路径先 `deleteEmployeeRoles`，删除范围仅 `contract_manager` / `approver`，再 `insertUserRole`。不删 `tenant_admin` 行 | 符合 |
| 已是该角色则成功返回当前详情 | `alreadySingleEmployeeRole`：恰好一个角色且码相同则不写库 | 符合 |
| 异常双员工角色要收成请求中的那一个 | 两个员工角色时 `roles.size() != 1`，会删除员工角色再插入目标角色 | 符合 |
| 缺角色行返回 409，不补建 | `findRoleIdByCode` 为空时 409「成员角色不可用」 | 符合 |
| 已停用员工允许改角色 | `changeRole` 不检查 `status` | 符合 |
| 角色变更不增加 `token_version` | 只改 `user_role` | 符合 |

`IdentityService.assignRole` 仍会追加角色且不限制角色码，但成员管理没有调用它。邀请接受只分配邀请上的员工角色。注册和验收账号初始化给新租户所有者分配 `tenant_admin`，不属于本次成员接口。

### 2.3 成员停用

| 设计要求 | 实际实现 | 对照结果 |
| --- | --- | --- |
| 同一条 UPDATE 完成 `status='disabled'`、`token_version + 1`、`updated_at` | `MemberRepository.disableMember` 就是这一条 SQL | 符合 |
| 不调用 logout / `incrementTokenVersion` | 成员服务和仓储都没有这两处调用。现有加版本方法要求 `status = 'active'`，停用后补调用也不会加版本 | 符合 |
| 不能停用自己 | 目标 id 等于当前用户 id 时 409「不能停用当前账号」 | 符合 |
| 不能停用管理员 | 含 `tenant_admin` 时 409「不能停用管理员账号」 | 符合 |
| 保留唯一管理员检查 | `countActiveTenantAdmins() <= 1 && hasRole(..., tenant_admin)` 仍在。当前会先被管理员判断拦住 | 符合 |
| 只能停用普通员工 | `isOrdinaryEmployee` 要求角色非空且全部是两个员工角色 | 符合 |
| 重复停用 409 | 读到非 `active` 时 409「成员已停用」。并发下更新行数不为 1 时再读状态，已停用同样 409 | 符合 |
| 停用后旧 JWT 失效，重新登录失败 | `AuthService.authenticate` 要求用户 `active` 且 `token_version` 等于 Token 的 `ver`。停用同时改这两项。登录也拒绝非 `active` 用户 | 符合 |
| 更新条件含当前租户、目标 id、当前仍为 `active` | SQL `where` 含 `id`、`tenant_id`、`status = 'active'`，并限制 `token_version` 范围 | 符合 |

并发停用：两个请求同时停用同一员工时，只有一条 `UPDATE ... WHERE status = 'active'` 能更新 1 行。另一条得到 0 行后看到 `disabled`，返回 409。不会出现状态已停用但 `token_version` 未增加的中间提交，因为两列在同一条语句里更新。

### 2.4 前端

| 设计要求 | 实际实现 | 对照结果 |
| --- | --- | --- |
| `/members` 受登录保护 | 路由挂在 `RequireAuth` 下 | 符合 |
| 侧栏入口紧挨「员工邀请」 | `navigationItems` 先加成员项，再加邀请项 | 符合 |
| 成员菜单独立探测，不改邀请探测 | 两个独立 `useEffect`：`listMembers()` 与 `listInvitations()`。邀请失败只影响邀请菜单 | 符合 |
| 普通员工直接访问显示无权，不登出 | 列表 403 时 `setAccess('forbidden')`，页面显示「无权管理成员」。`request.ts` 只在 HTTP 401 时 `expireAccessToken()` | 符合 |
| 管理员行不显示改角色和停用 | `isTenantAdmin` 为真时操作列返回 `null` | 符合 |
| 普通员工可改角色；仅启用员工显示停用 | 非管理员行渲染两个员工角色选项和「调整角色」。`status === 'active'` 才显示「停用」 | 符合 |
| 停用或改角色成功后刷新列表 | 两处都走 `refreshMembersAfter`，成功后 `setItems` | 符合 |
| 失败给出错误，不静默 | 变更失败 `setError(...)`。列表保留原 `items`。加载失败也会写入错误文案 | 符合 |

角色下拉选项常量只有 `contract_manager` / `approver`，页面不能选出 `tenant_admin`。

## 3. 发现的问题及严重程度

**没有必须在独立集成验收前修复的产品缺陷。**

下面几项是审查中看到的限度，不构成“修复后再验收”：

1. **低：伪造 `tenantId` 的 Mock 断言偏宽。**  
   文件：`backend-java/src/test/java/com/example/enterprise/member/MemberControllerTest.java`，`forgedTenantIdDoesNotChangeTheAuthenticatedTenant`。  
   该用例接受 400 或 200。无论实际是拒绝未知字段，还是忽略后继续调用服务，租户都不会改成请求中的值。这是测试没有钉死状态码，不是租户可被伪造。  
   复现：带 `{"roleCode":"approver","tenantId":"<其他租户>"}` 调用角色调整。预期是 400，或 200 且仍作用于 JWT 租户。

2. **低：员工 403 的自动化覆盖集中在列表接口。**  
   `MemberService.list` / `get` / `changeRole` / `disable` 都调用同一个 `openManagedTenant`。`MemberServiceTest.employeeCannotManageMembers` 和 `Phase2MemberPostgresIT.employeeCannotManageMembersAndAdminSeesOnlyCurrentTenant` 只打了列表。源码路径一致，不把它判为权限缺口。独立集成验收仍应对四个 HTTP 接口分别用普通员工 Token 打一次。

3. **低：前端页面测试主要覆盖静态 `MembersScreen`。**  
   `members.test.tsx` 验证无权文案、管理员行和角色选项，但没有挂载 `MembersPage` 去模拟 `listMembers` 返回 403。`MembersPage` 源码与邀请页同一写法：403 设为 forbidden，其它错误显示文案。独立集成验收需要用普通员工账号直接打开 `/members` 看是否仍保持登录。

这些都不是为了完善而新增的需求，也不要求本次改代码。

## 4. 已执行的针对性测试及结果

本次审查没有重跑实现阶段已经通过的完整套件，包括：全量 Vitest、前端生产构建、`Phase2MemberPostgresIT`、`Phase2InvitationPostgresIT`、邀请 Mock 回归。那些结果仍以 `docs/project/phase-2-member-management-implementation.md` 为准。Mock 通过不能代替真实 PostgreSQL 验收。跳过不能算通过。

本次只跑了与租户伪造、未登录和响应脱敏直接相关的 MockMvc：

| 测试 | 类型 | 通过 | 失败 | 跳过 |
| --- | --- | --- | --- | --- |
| `MemberControllerTest` | MockMvc，无数据库 | 3 | 0 | 0 |

命令：`MemberControllerTest`。Maven 退出码 0。时间：2026-12-24 14:14（Asia/Shanghai）。

覆盖：

- 未登录 `GET /api/v1/members` 返回 401「未认证」
- 角色调整请求携带伪造 `tenantId` 时，测试通过；该断言允许 400 或 200
- 列表响应不含 `passwordHash`、`tokenVersion`、`token_version`

本次没有连接 `phase2_it`，也没有连接 `day119accept`。因此本报告中的隔离、停用后 `token_version`、旧 JWT 失效，依据是源码对照，以及实现报告里已经记录的真实库结果，不是本次新跑的 PostgreSQL 验收。

实现报告记录、本次未复跑的真实库结果，仅作背景，不记作本次审查通过项：

- 目标 `127.0.0.1:55640/phase2_it`
- `Phase2MemberPostgresIT` 8 通过
- 身份 `business_app`，非超级用户
- Flyway V1–V12，`executed=0`

## 5. 未覆盖的风险

1. `/api/v1/identity/users` 仍可被普通员工读取本租户用户基本信息。这是设计已记录的既有缺口，成员管理不依赖它，本次不修。
2. 角色调整后旧 JWT 仍有效，权限按数据库立即变化。符合设计。
3. 同一员工被两个管理员并发改成不同角色时，当前实现没有行锁。在默认 `READ COMMITTED` 下，理论上可能交错成两个员工角色。设计要求的是单次请求内替换，没有要求并发改角色测试。下一次角色调整会按异常多角色路径收拢。独立集成验收若要加做，应作为观察项，而不是本次必须先改的缺陷。
4. 停用后的 HTTP 401 依赖现有 `BearerTokenFilter`：`authenticate` 返回空则不建立认证，未登录请求由安全配置返回 401。实现阶段真实库验证的是 `authenticate` 为空和重新登录 401，没有拉起完整过滤器链。
5. 已发出且未过期的内部调用票据不在本次范围。
6. 前端 Vitest 是静态 markup，不是浏览器验收。
7. `AuthIntegrationTest`、`IdentityIntegrationTest`、`RegistrationIntegrationTest` 本次未跑，不能算通过。
8. 当前运行中的验收 Java / 前端仍是邀请部署版本，不含成员管理。独立集成验收需要另行部署指令。成员管理不需要新迁移。
9. `token_version` 达到上限时，停用更新行数为 0，返回「停用未能完成」，用户保持启用。这与现有登出加版本的上限处理同类，实际账号到不了这个值。

## 6. 最终结论

**可以进入独立集成验收。**

理由：

- 设计中的权限、租户来源、RLS、角色替换、管理员保护和单条停用更新，都能在当前源码中对上。
- 没有发现请求可改写租户、可授予 `tenant_admin`、可停用自己或管理员、或停用后旧 JWT 仍能通过 `authenticate` 的实现缺口。
- 前端菜单、无权页、管理员行和失败提示与设计一致，403 不会走登出。
- 本次针对性 MockMvc 3 项通过。没有把 Mock 或未复跑的真实库结果混写成这次的 PostgreSQL 验收。

独立集成验收仍需下一步指令。本次到审查和本报告为止，没有改业务代码，没有部署，没有提交 Git。
