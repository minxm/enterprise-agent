# Phase 2 · 成员管理最小实施方案

调查时间：2026-12-24 13:32 之后（Asia/Shanghai）  
仓库：`D:\enterprise-agent`  
分支：`main`  
`HEAD`：`62c88a7`

本次只调查和设计。没有修改业务代码，没有执行数据库迁移，没有改数据，没有部署或重启，没有提交 Git。

## 结论

**可以沿用现有架构实现。不需要为第一版新增表或字段。现有认证链路已经能在用户停用后拒绝旧 JWT，没有必须先重构的认证问题。**

`business.app_user.tenant_id` 非空，登录名唯一约束是 `(tenant_id, login_name)`。没有成员关系表。用户状态已有 `active` / `disabled`。V9 已有 `token_version`。`AuthService.authenticate` 每次请求都重读用户状态和 `token_version`。角色权限每次从数据库读取，不放进 JWT。

第一版成员管理应新增独立的 `/api/v1/members` 接口，并在服务层检查 `tenant:manage`。不要把现有 `/api/v1/identity/users` 直接当成管理接口，因为它目前只要求已登录，不检查 `tenant:manage`。

推荐最小开发范围：当前租户成员列表、成员详情、把普通员工角色改为 `contract_manager` 或 `approver`、停用普通员工，以及对应的前端页面。不做重新启用，不做创建管理员，不做审计平台。

## 1. 当前实现现状及代码证据

### 1.1 用户、租户和身份查询

`V1__create_identity.sql` 创建 `business.tenant`、`business.app_user`、`business.role`、`business.permission`、`business.user_role`、`business.role_permission`。`app_user` 含 `tenant_id`、`login_name`、`password_hash`、`display_name`、`status`。状态检查约束是 `active` / `disabled`。没有锁定次数字段，也没有独立的 lock 状态。

`V9__add_user_token_version.sql` 给 `app_user` 增加 `token_version integer NOT NULL DEFAULT 0`。

`IdentityRepository.listUsers` 读取当前 RLS 可见用户的 `id`、`login_name`、`display_name`、`status`。`findUser` 在列表结果中按 id 过滤。`listRolesForUser` 按 `user_role` 关联读角色。`updateUserStatus` 已存在，但生产代码没有调用它；目前只有 `AuthIntegrationTest` 用它验证停用后不能登录、旧 Token 被拒绝。

`IdentityController` 挂在 `/api/v1/identity`：

| 方法 | 路径 | 现状 |
| --- | --- | --- |
| GET | `/tenant` | 返回当前租户 |
| GET | `/users` | 返回当前租户用户列表，不含角色 |
| GET | `/users/{userId}/roles` | 返回该用户角色 |
| GET | `/roles/{roleId}/permissions` | 返回角色权限 |
| POST | `/user-roles/check` | 只检查能否关联，不写入 |

这些接口要求有效 JWT，但不检查 `tenant:manage`。`docs/project/phase-2-employee-invitation-design.md` 已记录这一缺口，并决定邀请接口自己检查该权限。成员管理沿用同一处理：新接口自己检查权限，本次不顺手改身份查询接口。

前端没有调用 `/api/v1/identity/users`。没有成员列表页，也没有用户管理页。

### 1.2 租户上下文和权限校验

`TenantContext` 优先从已验证的 `AuthenticatedUser.tenantId` 取租户，不读取 URL、Body 或普通请求头里的 `tenantId`。`BearerTokenFilter` 在 JWT 校验成功后 `TenantContext.set(user.tenantId())`。`TenantContextFilter` 在请求结束时清理上下文。

`IdentityRepository.applyTenant` 使用事务内 `set_config('app.tenant_id', ?, true)`。`app_user`、`role`、`user_role`、`role_permission` 均为 `FORCE ROW LEVEL SECURITY`，策略是 `tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid`。

业务权限不靠 Spring Security 角色表达式。`SecurityConfig` 只区分匿名和已登录。邀请管理在 `InvitationService.openManagedTenant` 中检查：

1. 当前用户已认证。
2. `TenantContext` 与 JWT 租户一致。
3. `IdentityService.hasPermission(userId, "tenant:manage")`。

`hasPermission` 要求该用户 `status = 'active'`，再查角色权限。`tenant:manage` 只授予 `tenant_admin`。权限名称是「用户与角色」。

### 1.3 登录、JWT 和停用

`AuthService.login` 要求租户和用户都是 `active`，失败统一为「登录失败」。成功后签发 JWT，声明包含 `sub`、`tenantId`、`ver`。

`AuthService.authenticate` 每次请求检查：

- 租户存在且 `active`
- 用户存在且 `active`
- 用户 `tenant_id` 与 Token 一致
- 用户 `token_version` 与 Token 的 `ver` 一致

因此，只把 `app_user.status` 改为 `disabled`，下一次带旧 JWT 的请求就会在过滤器阶段失败，返回 401「未认证」。`AuthIntegrationTest.disabledUserRejectsAnExistingToken` 已覆盖这一点。前端 `request.ts` 只在 HTTP 401 时清除 access token 并跳转登录页。

`POST /api/auth/logout` 调用 `AuthRepository.incrementTokenVersion`。该方法要求用户仍是 `active`，且 `token_version < 2147483647`。`AuthIntegrationTest.disabledOrOverflowingVersionDoesNotAdvance` 证明：用户已停用后，再调用现有加版本方法不会增加 `token_version`。

会话模型是无状态 JWT。`SecurityConfig` 使用 `SessionCreationPolicy.STATELESS`。没有服务端 Session 表。

### 1.4 员工邀请和角色分配

邀请创建、列表、撤销要求 `tenant:manage`。可邀请角色只有 `contract_manager` 和 `approver`。接受邀请时，`InvitationService.accept` 在邀请租户内 `createUser`，再 `assignRole`。`assignRole` 只插入 `user_role`，不删除旧角色，也不限制角色码。生产路径上：

- 注册和验收账号初始化给新用户分配 `tenant_admin`
- 邀请接受给新用户分配邀请上的员工角色

当前没有对外的角色调整接口，也没有对外的用户停用接口。`IdentityService.assignRole` 不能直接拿来做成员改角色，因为它会允许再插入 `tenant_admin`，而且不会替换已有员工角色。

`user_role` 主键是 `(user_id, role_id)`，因此数据库允许多角色。复合外键阻止跨租户分配。第一版成员管理按「普通员工当前只有一个员工角色」处理，这与邀请接受结果一致。

### 1.5 前端现状

`MainLayout` 对已登录用户展示工作台、合同管理、智能审核、审批中心、知识与合同、长期记忆。员工邀请菜单只在 `listInvitations()` 成功后出现。普通员工调用邀请列表得到 403 时，菜单隐藏，页面不会因此登出。

路由在 `frontend/src/router/index.tsx`。已登录业务页包括 `/invitations` 和公开页 `/invite`。`RequireAuth` 只检查本地是否有 access token。邀请页使用 Ant Design 的 `Table`、`Form`、`Select`、`Alert`。角色文案是「合同管理员」「审批人」。

## 2. 当前用户、租户、角色和权限模型

| 对象 | 规则 |
| --- | --- |
| 租户 | `business.tenant`。`code` 全局唯一。状态 `active` / `disabled`。无 RLS |
| 用户 | 一个 `app_user` 只属于一个租户。`UNIQUE (id, tenant_id)`。状态 `active` / `disabled` |
| 登录名 | 同一租户内唯一。不同租户可以有相同登录名，但是不同用户行 |
| 角色 | 每租户固定三角色：`tenant_admin`、`contract_manager`、`approver` |
| 权限 | `tenant_admin` 含 `tenant:manage` 及合同、审批、条款、记忆权限。`contract_manager` 为 `contract:read/write/submit`。`approver` 为 `contract:read`、`approval:decide` |
| 成员关系 | 不存在 membership 表。成员就是当前租户的 `app_user` |

V10–V12 增加邀请表、修正邀请状态函数，并为缺少员工角色的租户补齐 `contract_manager` 和 `approver`。它们不改变用户单租户模型，也不改变 `app_user.status`。

`business_app` 对 `business_migrator` 在 `business` schema 中新建的表，默认获得 `SELECT, INSERT, UPDATE, DELETE`。V10 对邀请表单独收回了 `DELETE`。身份表沿用默认授权。`AuthIntegrationTest` 已用业务连接删除 `user_role`。第一版角色替换可以使用删除再插入，或更新 `user_role.role_id`。实现时仍要在真实库核对 `user_role` 的 `UPDATE`/`DELETE` 权限。

## 3. 成员列表 API 设计

`GET /api/v1/members`

- 必须已登录。
- 必须具备 `tenant:manage`。否则 403「无权管理成员」。
- 租户只取自 JWT / `TenantContext`。忽略请求中的 `tenantId`。
- 先 `applyTenant`，再按 RLS 读取当前租户全部 `app_user`。
- 不返回 `password_hash`、`token_version`。
- 不提供按其他租户过滤的参数。

建议响应字段：

| 字段 | 来源 |
| --- | --- |
| `id` | `app_user.id` |
| `loginName` | `app_user.login_name` |
| `displayName` | `app_user.display_name` |
| `status` | `app_user.status`，`active` 或 `disabled` |
| `roles` | 该用户当前角色码和名称列表 |
| `createdAt` | `app_user.created_at` |

列表包含管理员和已停用员工，便于管理员看到完整现状。排序按 `login_name`，与现有 `listUsers` 一致。第一版不做分页、搜索和筛选。当前验收租户成员数量很小。

未登录返回 401。已登录但无 `tenant:manage` 返回 403。

## 4. 成员详情 API 设计

`GET /api/v1/members/{userId}`

- 权限与列表相同。
- `userId` 必须是当前租户可见用户。其他租户的用户 id 在 RLS 下不可见，返回 404「用户不存在」。
- 响应字段与列表单项相同。
- 不返回密码哈希、Token 版本、邀请令牌。

详情接口用于页面确认和后续操作前读取。第一版页面也可以只用列表数据完成改角色和停用，但详情接口仍应提供，以满足「查看成员基本信息、角色和账号状态」。

## 5. 角色调整 API 设计

`POST /api/v1/members/{userId}/role`

请求体只接受：

```json
{ "roleCode": "contract_manager" }
```

或 `"approver"`。不接受 `roleId`、`tenantId`、`tenant_admin`。

处理规则：

1. 调用者必须具备 `tenant:manage`。
2. 目标用户必须属于当前租户且当前可见。否则 404。
3. 目标用户当前角色包含 `tenant_admin` 时拒绝，返回 409「不能调整管理员角色」。管理员不能通过本接口被降为员工，也不能给任何人授予 `tenant_admin`。
4. `roleCode` 只能是 `contract_manager` 或 `approver`。其他值返回 400「成员角色不合法」。
5. 目标租户必须仍有对应角色行。缺失时返回 409「成员角色不可用」。不在本接口里补建角色。
6. 在同一事务中，把该用户现有的员工角色替换为请求中的角色。不改 `tenant_admin` 行；按第 3 条，管理员根本不会进入替换。
7. 若目标已经是该角色，返回当前成员详情，视为成功。
8. 不修改 `tenant_id`、登录名、密码、显示名、状态。
9. 不创建用户，不接受邀请，不改邀请记录。

角色变更后，旧 JWT 仍然有效，因为认证只验证用户仍为 `active` 且 `token_version` 匹配。权限每次查库，所以新角色立即生效。`AuthIntegrationTest.removingAPermissionKeepsAuthenticationAndRejectsTheOperation` 已证明：去掉角色后，原 Token 仍能通过认证，但失去对应业务权限后接口返回 403。第一版角色调整沿用这一行为，不为此增加 `token_version`，也不改 JWT 结构。

已停用员工允许改角色。改角色不恢复登录能力。停用用户的 `hasPermission` 仍为 false。

## 6. 成员停用 API 设计

`POST /api/v1/members/{userId}/disable`

无请求体业务字段。不接受 `status`、`tenantId`。

处理规则：

1. 调用者必须具备 `tenant:manage`。
2. 目标用户必须属于当前租户。否则 404。
3. 不能停用自己。目标 id 等于当前用户 id 时返回 409「不能停用当前账号」。
4. 不能停用 `tenant_admin`。返回 409「不能停用管理员账号」。
5. 若当前租户只剩一个 `active` 的 `tenant_admin`，该管理员本来就会被第 4 条拒绝。实现时仍要保留「不能停用当前租户唯一的管理员账号」这一检查，防止以后出现非管理员判断遗漏。
6. 只能停用当前租户内的普通员工，即角色为 `contract_manager` 或 `approver`、且不是 `tenant_admin` 的用户。
7. 已是 `disabled` 时返回 409「成员已停用」。
8. 在同一条更新中把 `status` 设为 `disabled`，同时 `token_version = token_version + 1`，并更新 `updated_at`。更新条件包含当前租户、目标 id、当前仍为 `active`。
9. 不删除用户，不删除 `user_role`，不删除合同、邀请或审计行。
10. 第一版不提供重新启用接口。

不能复用 `AuthService.logout` 或 `incrementTokenVersion` 作为停用后的补救步骤。那两个方法都要求用户仍是 `active`。停用必须自己在同一更新里增加 `token_version`。

停用成功后：

- 该员工不能再登录。
- 已持有的 JWT 在下一次请求被 `authenticate` 拒绝，返回 401。
- 即使以后另行恢复为 `active`，停用前签发的 JWT 也会因 `ver` 不匹配而失效。
- 前端收到 401 后清除本地 Token 并回到登录页。

## 7. 前端页面和入口设计

新增已登录路由 `/members`，页面标题「成员管理」。

入口放在现有侧栏，紧挨「员工邀请」。显示条件与邀请菜单相同：当前用户能成功调用成员列表，即具备 `tenant:manage`。普通员工直接打开 `/members` 时，页面显示「无权管理成员」，与邀请页「无权管理员工邀请」同一交互。403 不触发登出。

页面沿用邀请页风格：`Typography.Title`、`Alert`、`Table`、`Select`、`Button`。

列表列：

- 登录账号
- 姓名
- 角色
- 账号状态：启用 / 停用
- 操作

操作：

- 普通员工且状态为启用或停用时，可选择「合同管理员」或「审批人」并提交角色调整。
- 普通员工且状态为启用时，显示「停用」。
- 当前登录管理员自己、以及其他 `tenant_admin`，不显示改角色和停用。
- 已停用员工不显示「停用」。第一版不显示「启用」。

不在工作台新增模块卡片。不改邀请页，不改接受邀请页，不改合同、审核、审批页面。

`MainLayout` 现有邀请菜单探测可以保持不变。成员菜单单独用成员列表接口探测，避免改动已验收的邀请入口逻辑。

## 8. 是否需要数据库迁移及原因

**第一版不需要数据库迁移。**

原因：

- 不需要 membership 表。
- `app_user.status` 已支持 `disabled`。
- `token_version` 已存在。
- 角色码和 `user_role` 已能表达员工角色替换。
- 不新增权限码。继续使用 `tenant:manage`。
- 不新增审计表。任务明确不做成员操作审计平台扩展。
- 当前库已是 V12。成员管理不依赖新的邀请结构。

因此也不需要为成员管理单独更新 `BusinessSchemaGuard`。新 Java 仍要求历史包含现有 `V*.sql`。若实现阶段发现 `business_app` 不能更新 `app_user` 或不能替换 `user_role`，再单独评估是否补一条只含授权的迁移。按当前默认授权和现有测试，这不是预期前置条件。

V1–V12 文件保持不变。

## 9. JWT 和现有会话失效方案

当前没有服务端 Session。所谓会话失效，就是让已签发 JWT 不能再通过 `AuthService.authenticate`。

停用必须同时做到：

1. `status = 'disabled'`。`authenticate` 发现非 `active` 后返回空，过滤器不建立认证，接口 401。
2. `token_version` 加一。这样即使后续有人把状态改回 `active`，旧 Token 的 `ver` 也不再匹配。
3. 登录接口继续拒绝 `disabled` 用户。

只改前端入口不够。停用后的员工即使保留旧页面和旧 Token，下一次 API 请求也必须失败。

角色调整不使 JWT 失效。认证继续成功，业务接口按新的数据库权限允许或拒绝。这与现有「权限不进 JWT、每次查库」的模型一致。若把角色调整也做成强制重新登录，会扩大到认证行为变更，超出第一版范围。

现有缺口但不是本功能前置阻塞：

- `/api/v1/identity/users` 对任意已登录用户开放。成员管理不依赖它，也不在第一版修改它。
- `JdbcApprovalStore.hasPermission` 不检查用户 `status`。正常请求会先经过 `authenticate`，停用用户到不了审批存储。第一版不改审批存储。

这两项记录为既有风险，不纳入本次开发。

## 10. 租户隔离与越权测试方案

真实 PostgreSQL 测试应复用 `Phase2InvitationPostgresIT` 的方式：只连隔离库，应用账号为 `business_app`，迁移账号为 `business_migrator`。不要连接 `day119accept`。Mock 测试不能代替真实库隔离结果。

至少覆盖：

| 编号 | 场景 | 预期 |
| --- | --- | --- |
| 1 | 未登录访问四个成员接口 | 401 |
| 2 | `contract_manager` 或 `approver` 访问四个成员接口 | 403 |
| 3 | 租户 A 管理员列出成员 | 只看到租户 A 用户 |
| 4 | 租户 A 管理员读取、改角色、停用租户 B 用户 id | 404，租户 B 数据不变 |
| 5 | 请求携带其他 `tenantId` 或 `X-Tenant-Id` | 仍只作用于 Token 租户 |
| 6 | 把员工角色改为 `tenant_admin` | 400 |
| 7 | 调整管理员角色 | 409 |
| 8 | 员工角色在 `contract_manager` 与 `approver` 之间切换 | 成功，权限码随新角色变化 |
| 9 | 管理员停用自己 | 409 |
| 10 | 停用管理员 | 409 |
| 11 | 停用普通员工后，该员工旧 JWT 访问业务接口 | 401 |
| 12 | 停用后该员工重新登录 | 401「登录失败」 |
| 13 | 停用后 `token_version` 比停用前大 1 | 成立 |
| 14 | 跨租户 RLS：租户 B 上下文看不到租户 A 用户，更新行数为 0 | 成立 |
| 15 | 邀请创建、接受、撤销和合同列表 | 与成员管理实现前行为一致 |

前端测试覆盖：管理员能看到成员菜单和列表；普通员工看不到菜单，直接打开页面看到无权提示；角色下拉只有两个员工角色；管理员行没有停用按钮。

`IdentityIntegrationTest`、`AuthIntegrationTest`、`InvitationServiceTest`、`Phase2InvitationPostgresIT` 和 `frontend/src/pages/invitations/invitations.test.tsx` 可继续作为回归，不改它们的既有断言，除非实现时发现必须补充成员管理用例。

## 11. 最小实施任务清单

1. 新增成员查询、角色替换、停用所需的仓储方法。列表和详情带角色。停用使用「状态改为 disabled 且 token_version 加一」的单条更新。
2. 新增成员服务。统一检查登录、租户上下文和 `tenant:manage`。落实不能改管理员、不能授予 `tenant_admin`、不能停用自己、不能停用管理员。
3. 新增 `MemberController`，路径 `/api/v1/members`。请求体不接收 `tenantId`。
4. 补充 Java 单元测试和真实 PostgreSQL 隔离测试。
5. 新增前端 `api/members.ts`、`/members` 页面、路由和侧栏入口。
6. 补充前端页面测试。
7. 回归邀请、登录、合同查询相关测试。
8. 本阶段不写部署，不执行迁移，不改 `day119accept`。

不在本次实施中修改 `IdentityController`、JWT 签发格式、邀请服务、注册服务、Python 服务和 Compose 文件。

## 12. 验收标准和潜在风险

### 12.1 验收标准

- 租户管理员能打开成员管理页，看到当前租户成员的登录名、姓名、角色和状态。
- 管理员能把普通员工角色改为合同管理员或审批人，且不能选出或提交 `tenant_admin`。
- 管理员能停用普通员工。停用后该员工不能登录，旧 JWT 访问业务接口返回 401。
- 管理员不能停用自己，不能停用管理员。
- 普通员工不能调用成员管理接口，也看不到菜单。
- 一个租户的管理员不能查看或修改另一个租户的成员。
- 员工邀请和合同查询主路径保持可用。
- 响应和日志不出现密码哈希、JWT 或邀请明文令牌。

### 12.2 潜在风险

1. 现有 `/api/v1/identity/users` 仍可被普通员工读取本租户用户基本信息。第一版成员管理不修复该缺口。
2. 角色调整后旧 JWT 仍有效，只是权限立即变化。页面若缓存了旧角色，需要在操作后重新拉列表。
3. 已发出、尚未过期的内部调用票据不在本次清理范围内。停用后该用户不能再通过 Java 业务接口发起新请求。
4. 若实现时先改 `status` 再调用现有 `incrementTokenVersion`，版本不会增加。必须在同一更新中完成。
5. `user_role` 允许同一用户多个角色。第一版按邀请产生的单员工角色替换。若遇到同时具有两个员工角色的异常数据，应在事务中收成请求中的那一个员工角色，且不得留下 `tenant_admin` 变更。
6. 第一版不能重新启用员工。停用是管理动作，恢复需另开任务。
7. 默认表权限包含 `DELETE`。成员管理不得删除 `app_user`。角色替换若删除 `user_role`，删除范围必须限制在目标用户的员工角色行。

## 最终结论

- **是否可以沿用现有架构实现：** 可以。继续使用单用户单租户、`tenant:manage`、RLS 和现有三角色模型。
- **是否需要数据库迁移：** 第一版不需要。现有 `status`、`token_version`、角色和用户角色表已经够用。
- **是否存在必须先解决的认证问题：** 没有。停用后旧 JWT 会被现有 `authenticate` 拒绝。实现时必须同时增加 `token_version`，并且不能依赖现有登出加版本方法。
- **推荐的最小开发范围：** 成员列表、成员详情、普通员工角色调整、普通员工停用，以及管理员页面和入口。不做重新启用，不做管理员任免，不改邀请和认证主流程。

设计完成后停止，等待下一步开发指令。
