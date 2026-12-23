# Phase 2 · 员工邀请最小实施方案

调查时间：2026-12-18

本次只调查和设计。没有修改业务代码，没有执行数据库迁移，没有改数据，没有部署或重启，没有提交 Git。

## 结论

**可以按现有架构直接实现。**

`business.app_user.tenant_id` 非空，登录名唯一约束是 `(tenant_id, login_name)`。没有成员关系表，一个用户行只属于一个租户。这和 `docs/architecture/system-architecture.md` 的「第一阶段一个用户只属于一个租户」，以及 `docs/project/project-completion-audit.md` §6 排除「一名用户多个租户」一致。

员工邀请不需要成员关系表，不需要改 JWT，也不需要账号切换。管理员在当前租户创建邀请；员工接受时，服务端在该租户新建 `app_user`，并分配邀请上已经写死的员工角色。同租户已有同名登录名则拒绝。其他租户里的同名登录名仍是另一条用户，不并入本次邀请。

下面有一处既有缺口，不构成本功能的前置阻塞：`IdentityController` 的查询接口没有检查 `tenant:manage`。邀请的创建、列表和撤销必须自己检查该权限。本次不顺手改身份查询接口。

## 1. 当前用户和租户数据模型

依据 `backend-java/src/main/resources/db/migration/V1__create_identity.sql` 和 `V9__add_user_token_version.sql`。

| 表 | 作用 | 租户约束 |
| --- | --- | --- |
| `business.tenant` | 租户。`code` 全局唯一，状态 `active` / `disabled` | 无 RLS。登录和注册先按 `code` 找到租户 |
| `business.app_user` | 用户。`tenant_id` 非空，`UNIQUE (tenant_id, login_name)`，`UNIQUE (id, tenant_id)` | `FORCE ROW LEVEL SECURITY` |
| `business.role` | 角色。`UNIQUE (tenant_id, code)`，`code` 只能是 `tenant_admin`、`contract_manager`、`approver` | 同上 |
| `business.permission` | 全局权限码，无 `tenant_id` | 无 RLS |
| `business.user_role` | 用户与角色。复合外键 `(user_id, tenant_id)`、`(role_id, tenant_id)` | 同上 |
| `business.role_permission` | 角色与权限 | 同上 |

RLS 策略都是 `tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid`。`IdentityRepository.applyTenant` 和 `AuthRepository.applyTenant` 用事务内 `set_config('app.tenant_id', ?, true)` 写入该值。

`app_user` 另有 `token_version`（V9，默认 0）。登出时加一，JWT 的 `ver` 不匹配则拒绝。邀请不改这一列。

不存在 `membership`、`user_tenant` 或等价表。同一 `login_name` 可以出现在不同租户，但是不同的 `app_user.id`，密码也各自保存。

## 2. 当前 IdentityService 能力

`IdentityService` 在 `dev`、`prod`、`bootstrap-account` 下可用。公开方法：

| 方法 | 行为 |
| --- | --- |
| `createTenant` | 插入租户，`applyTenant`，并为三个固定角色写入 `role` 与 `role_permission` |
| `createUser` | 只在 `TenantContext` 的当前租户插入 `active` 用户。密码经 `PasswordHasher`（BCrypt）保存 |
| `assignRole` | 当前租户内，用户和角色都必须可见，然后插入 `user_role`。重复则 409 |
| `currentTenant` / `listUsers` / `listRoles` / `listPermissions` | 先 `applyTenant`，再按 RLS 读取 |
| `hasPermission` | 查当前租户内该用户是否拥有权限码。权限不放进 JWT，每次查库 |
| `checkUserRole` | 只判断能否关联，不写入 |

`createUser` 不接收 `tenantId`。租户来自 `TenantContext.require()`：已登录请求用 JWT 里的 `AuthenticatedUser.tenantId`；未登录的注册流程在建租户后 `TenantContext.set`，结束时 `clear`。注释写明不读 URL、Body 或普通请求头里的 tenantId。

`IdentityController`（`/api/v1/identity`）只有查询和关联检查，没有创建用户或分配角色的对外接口。注册是唯一会调用 `createUser` 和 `assignRole` 的现有业务入口，并且固定分配 `tenant_admin`。

登录在 `AuthService.login`：先 `findTenantByCode`（租户表无 RLS），租户必须 `active`，再 `applyTenant`，然后按登录名找用户。失败统一为「登录失败」。

## 3. 当前角色和权限模型

角色码由数据库检查约束固定，不能在运行时新增角色。

| 角色 | 权限 |
| --- | --- |
| `tenant_admin` | `tenant:manage`、`contract:read`、`contract:write`、`contract:submit`、`approval:decide`、`policy:manage`、`memory:read_tenant`、`memory:manage_tenant` |
| `contract_manager` | `contract:read`、`contract:write`、`contract:submit` |
| `approver` | `contract:read`、`approval:decide` |

`tenant:manage` 的权限名称是「用户与角色」。只有 `tenant_admin` 拥有它。合同管理员和审批人不能管理用户。

业务接口在服务层调用 `IdentityService.hasPermission`（或审批存储上的同等查询），不靠 Spring Security 的角色表达式。`SecurityConfig` 只区分匿名与已登录：`POST /api/auth/login`、`POST /api/auth/register` 等 `permitAll`，其余 `/api/**` 要带有效 JWT。

前端 `RequireAuth` 只检查本地是否有 access token。`MainLayout` 对所有已登录用户展示同一组菜单：工作台、合同管理、智能审核、审批中心、知识与合同、长期记忆。没有用户管理页，菜单也不按权限隐藏。

邀请沿用 `tenant:manage`，不新增权限码，不新增角色。

## 4. 邀请业务流程

管理员手动复制链接。不做邮件或短信。

### 4.1 创建

1. 已登录用户调用创建接口。服务端只从 JWT / `TenantContext` 取 `tenant_id` 和创建人。
2. 没有 `tenant:manage` 则 403。
3. 请求体只有被邀请登录名和角色码。角色码只能是 `contract_manager` 或 `approver`。`tenant_admin`、未知角色、以及任何 `tenantId`、`userId`、权限列表都拒绝。
4. 登录名规则与注册相同：`^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$`。
5. 当前租户已有该登录名则 409，不发邀请。
6. 同一租户、同一登录名已有未过期的 `pending` 邀请则 409。已过期的 `pending` 先在同一事务里标成 `expired`，再插入新行。已撤销、已接受的旧行保留。
7. 生成 32 字节 `SecureRandom` 令牌，做 URL-safe Base64（无填充）。数据库只存该字符串 UTF-8 的 SHA-256 小写十六进制。响应当次返回一次完整链接，之后列表不再返回令牌。
8. 过期时间由服务端写成当前时间加 7 天。客户端不能指定。
9. 写入 `invitation.create` 审计。明细不含令牌。

链接形状：`{前端源}/invite#{tenantCode}.{token}`。令牌放在 hash，不进路径和 query，避免进访问日志。`tenantCode` 不是秘密，登录页本来就要填它。

### 4.2 打开与接受

接受接口与注册一样允许未登录。员工不能凭请求参数选择租户。

1. `POST` 体携带 `tenantCode` 和 `token`。未知字段拒绝。不接受 `tenantId`、`roleCode`、`loginName` 作为建号依据。
2. 用租户编码查 `business.tenant`。不存在、已禁用，或随后按令牌摘要找不到邀请，都返回同一个「邀请无效」。不区分是编码错了还是令牌错了。
3. 找到租户后 `set_config`，再按摘要查询。改掉链接里的租户编码后，RLS 看不到另一租户的邀请，结果仍是「邀请无效」。
4. 摘要命中之后才区分状态：已过期、已撤销、已使用。过期以 `expires_at <= now()` 为准，不依赖定时任务。
5. 预览只返回租户名称、被邀请登录名、角色名称、过期时间。不返回令牌、密码或用户主键。
6. 接受时条件更新：`status = 'pending' AND used_at IS NULL AND expires_at > now()`。更新行数为 0 则失败，邀请保持原状。成功分支把状态写成 `accepted` 并写入 `used_at`。
7. 建号只用邀请行上的 `login_name` 和 `role_code`，调用现有 `IdentityService.createUser` 与 `assignRole`。密码规则与 `RegistrationRequest` 相同：12 至 72 位可见 ASCII，含大小写、数字和符号。姓名由员工在接受页填写，最长 80。
8. 若客户端额外提交了 `loginName` 且与邀请行不一致，直接拒绝，不用它建号。
9. 成功后写 `invitation.accept` 审计，操作者是刚创建的用户。前端转到登录页，并带上租户编码和登录名，与注册完成页相同。不在接受响应里签发 JWT，避免另做一条发证路径。

同租户已有账号不能靠邀请「再加入一次」。创建阶段已经 409；若并发下用户被另建出来，`UNIQUE (tenant_id, login_name)` 使接受事务回滚，邀请仍为 `pending`。

其他租户的同名账号不参与核对。接受只会在邀请所属租户新建一行用户。员工之后用该租户编码登录，不能用这次邀请切换到别的企业。

### 4.3 撤销与再次邀请

- 撤销要求 `tenant:manage`，且邀请属于当前租户、状态为 `pending`、尚未过期。条件更新为 `revoked`。已使用、已过期、已撤销返回冲突。
- 再次邀请是新的一行、新的令牌。旧链接在撤销或过期后不能再用。
- 撤销写 `invitation.revoke` 审计，操作者是当前管理员。

## 5. 邀请数据表设计

下一版迁移：`V10__create_employee_invitation.sql`。只新增表，不改 `app_user`、角色约束或 JWT。

### `business.employee_invitation`

| 列 | 约束 |
| --- | --- |
| `id uuid` | 主键 |
| `tenant_id uuid` | 非空，引用 `business.tenant`。另有 `UNIQUE (id, tenant_id)`，供审计复合外键 |
| `login_name text` | 非空，与注册同一格式 |
| `role_code text` | `CHECK (role_code IN ('contract_manager', 'approver'))` |
| `token_hash char(64)` | SHA-256 十六进制，`UNIQUE`。不保存明文 |
| `created_by uuid` | 非空。外键 `(created_by, tenant_id)` → `app_user (id, tenant_id)` |
| `status text` | `pending`、`accepted`、`revoked`、`expired` |
| `expires_at timestamptz` | 非空 |
| `used_at timestamptz` | 可空。仅 `accepted` 时非空 |
| `accepted_user_id uuid` | 可空。外键 `(accepted_user_id, tenant_id)` → `app_user (id, tenant_id)`。仅接受后填写 |
| `created_at timestamptz` | 默认 `now()` |

状态检查：

- `pending`：`used_at` 与 `accepted_user_id` 都为空。
- `accepted`：两者都非空。
- `revoked`、`expired`：两者都为空。

部分唯一索引：

```sql
CREATE UNIQUE INDEX employee_invitation_one_pending
    ON business.employee_invitation (tenant_id, login_name)
    WHERE status = 'pending';
```

`now()` 不能放进索引谓词。过期行要在创建替代邀请时改成 `expired`，索引才允许新的 `pending`。列表展示时，`pending` 且 `expires_at <= now()` 也显示为已过期；接受与撤销仍用条件更新拒绝它。

`ENABLE` 且 `FORCE ROW LEVEL SECURITY`，策略与 `app_user` 相同。`REVOKE ALL FROM PUBLIC`。`GRANT SELECT, INSERT, UPDATE ON business.employee_invitation TO business_app`，并 `REVOKE DELETE`。邀请不物理删除。

### `business.employee_invitation_audit`

对齐 `business.approval_audit`：

| 列 | 说明 |
| --- | --- |
| `id`、`tenant_id`、`created_at` | 与审批审计相同 |
| `invitation_id` | 复合外键到邀请 |
| `actor_user_id` | 复合外键到 `app_user`。创建和撤销是管理员，接受是新用户 |
| `action` | `invitation.create`、`invitation.revoke`、`invitation.accept` |
| `detail jsonb` | 登录名、角色码、结果。禁止写入令牌、令牌摘要和密码 |

`FORCE RLS`。`GRANT SELECT, INSERT`，`REVOKE UPDATE, DELETE`。与 V7 一样把授权写进迁移，不依赖默认权限。

## 6. API 接口设计

租户一律不从 Body 的 `tenantId` 读取。管理接口的租户来自 JWT。公开接口只接受 `tenantCode`，解析方式与登录相同。

| 方法与路径 | 认证 | 权限 | 作用 |
| --- | --- | --- | --- |
| `POST /api/v1/invitations` | JWT | `tenant:manage` | 创建。响应含一次性 `invitePath`（hash 链接的路径和片段）以及邀请元数据，不含 `token_hash` |
| `GET /api/v1/invitations` | JWT | `tenant:manage` | 本租户列表。状态含按 `expires_at` 计算出的过期。不含令牌 |
| `POST /api/v1/invitations/{id}/revoke` | JWT | `tenant:manage` | 撤销未使用且未过期的邀请 |
| `POST /api/auth/invitations/preview` | 无 | 无 | 校验编码、摘要、状态、过期。命中前统一「邀请无效」 |
| `POST /api/auth/invitations/accept` | 无 | 无 | 条件更新后建号并赋角色 |

创建请求：`loginName`、`roleCode`。拒绝未知属性（与 `RegistrationRequest` 的 `@JsonIgnoreProperties(ignoreUnknown = false)` 相同）。

接受请求：`tenantCode`、`token`、`displayName`、`password`。可选的 `loginName` 只做一致性核对。没有 `roleCode`。

`SecurityConfig` 仅为上述两个 `POST /api/auth/invitations/**` 增加 `permitAll`。管理接口走现有的 `authenticated`。

错误：

| 情况 | 结果 |
| --- | --- |
| 无 `tenant:manage` | 403 |
| 角色不是两种员工角色 | 400 |
| 本租户登录名已存在，或已有未过期待处理邀请 | 409 |
| 编码或令牌对不上 | 400，文案「邀请无效」 |
| 过期、已撤销、已使用，或并发更新失败 | 409，用对应状态说明 |
| 租户已禁用 | 与登录一样拒绝，公开接口仍用「邀请无效」，避免探测租户 |

## 7. 前端页面设计

### 接受页 `/invite`

放在 `RequireAuth` 之外，与 `/login`、`/register` 并列。页面从 `location.hash` 拆出 `tenantCode` 和 `token`。没有 hash 时显示链接无效，不发请求。

先调用预览。成功后展示企业名称、登录名（只读）、角色名和过期时间。表单只收集姓名和密码。提交接受接口。成功后 `navigate('/login', { state: { tenantCode, username } })`，复用登录页已有的注册完成提示。

令牌只留在内存和本次 POST 体里，不写入 `localStorage`。

### 管理页 `/invitations`

放在 `MainLayout` 内。菜单增加「员工邀请」，与现有菜单一样对所有已登录用户可见。现有前端没有「当前用户权限」接口，不能可靠地按 `tenant:manage` 隐藏菜单。无权限时页面展示接口返回的 403。

页面可以：

- 填写登录名和角色（合同管理员或审批人，没有租户管理员选项）并创建。
- 创建成功后显示可复制链接。离开或刷新后不再出现。
- 列表显示登录名、角色、状态、过期时间、使用时间、创建时间。
- 对未过期且未使用的邀请提供撤销。
- 对已过期或已撤销的登录名再次创建，生成新链接。

不增加企业切换器。当前租户仍是登录时选定的那个，由 JWT 决定。

## 8. 安全和并发控制

1. 令牌为 32 字节密码学随机数，不以用户、时间或租户编码派生。
2. 库内只有 SHA-256。不用 BCrypt：邀请要按摘要查找，BCrypt 不能当查找键。密码仍走现有 `PasswordHasher`。
3. 有效期 7 天，服务端写入。列表、预览、接受、撤销都用数据库时间比较。
4. 接受是一次条件 `UPDATE`。`used_at` 只在这次更新里从空写成非空。
5. 两个并发接受只有一个 `UPDATE` 命中。另一个得到 0 行。唯一登录名是第二道约束；建号失败则整笔事务回滚，不会留下「已接受但没有用户」。
6. 邀请表 `FORCE RLS`。公开查找沿用登录的两步：先按无 RLS 的 `tenant.code` 定位，再 `set_config`，然后查邀请。伪造 `tenantId` 没有读取点。
7. 创建和撤销调用 `hasPermission(userId, "tenant:manage")`。合同管理员和审批人得到 403。
8. 不新增「员工可邀请员工」的权限。现有矩阵里只有租户管理员有 `tenant:manage`。
9. 创建、撤销、接受各写一行只插审计。审计表对 `business_app` 禁止更新和删除。
10. 角色写在邀请行上，接受请求改不了。`tenant_admin` 被检查约束和接口白名单同时挡住。创建人不能给自己的这次请求加权限；新用户是另一条 `app_user`。

令牌不进应用日志。预览和接受的失败路径在命中行之前使用同一文案。

## 9. 数据库迁移方案

新增 `backend-java/src/main/resources/db/migration/V10__create_employee_invitation.sql`。当前最新版本是 V9，因此下一版就是 V10。

迁移内容只包括第 5 节的两张表、检查约束、外键、部分唯一索引、RLS 和 `business_app` 授权。不改已有表，不回填数据，不改角色种子。

实施时由现有 Flyway 入口执行。本次设计不执行它。已有环境要在实施任务里单独迁移，不能把迁移放进本次文档交付。

## 10. 测试验收标准

后端测试要覆盖，且不依赖手工点页面：

- 创建后的行只有 64 位摘要，表中搜不到明文令牌。
- 响应链接的 hash 用 SHA-256 能对上 `token_hash`。
- `roleCode=tenant_admin` 或附带 `tenantId` 被拒绝，库中无新行。
- 只有 `contract:write` 的用户创建和撤销得到 403。
- 本租户已有登录名不能创建。另一租户的同名登录名可以创建，接受后本租户出现新的 `app_user.id`。
- 过期、已撤销、已使用的令牌不能接受。
- 两个并发接受只有一个 200，用户行只有一条，邀请 `accepted` 只有一行。
- 接受请求里的角色字段被拒绝；成功用户的角色只有邀请上的那一个，且不是 `tenant_admin`。
- 换一个租户编码后，持有原令牌得到「邀请无效」。另一租户的数据库角色在设置对方 `app.tenant_id` 后读到 0 行。
- 审计有 create、revoke、accept，明细没有令牌和密码。`business_app` 不能更新或删除审计行。
- 未登录不能调用管理接口。已登录不能调用到别的租户的邀请 id（RLS 下为 404 或 409，不能改到对方数据）。

前端验收：

- 未登录打开 `/invite#...` 能预览并设密，成功后落到登录页。
- 错误或被改过的 hash 不能提交出租户选择。
- 管理员能复制链接、看到状态和过期时间、撤销，并对已撤销项重新创建。
- 合同管理员打开管理页得到 403，菜单仍可进入，这与当前「菜单不按权限隐藏」一致。

## 11. 预计修改的文件

新增：

- `backend-java/src/main/resources/db/migration/V10__create_employee_invitation.sql`
- `backend-java/src/main/java/com/example/enterprise/invitation/` 下的控制器、服务、仓库和请求类型
- 对应的后端测试
- `frontend/src/pages/invitations/index.tsx`
- `frontend/src/pages/invite/index.tsx`
- `frontend/src/api/` 或 `frontend/src/auth/` 中的邀请请求模块及其测试

修改：

- `backend-java/src/main/java/com/example/enterprise/config/SecurityConfig.java`：两个公开 `POST` 加入 `permitAll`
- `frontend/src/router/index.tsx`：公开 `/invite`，登录后 `/invitations`
- `frontend/src/layouts/MainLayout.tsx`：菜单项

复用且不改行为：

- `IdentityService.createUser`、`assignRole`、`hasPermission`
- `IdentityRepository.findRoleByCode`、`applyTenant`、`loginNameExists`（与 `RegistrationService` 相同的用法）
- `AuthRepository.findTenantByCode` 的查找方式
- `TenantContext`、`JwtService`、`PasswordHasher`

不改 Python、审批、合同、知识库、compose 或 JWT 声明。

## 12. 架构阻塞

没有必须先解决的架构阻塞。

单租户用户模型已经能表达「被邀请人成为该企业的新用户」。多租户成员和账号切换属于明确排除项，邀请不依赖它们。

`IdentityController` 未校验 `tenant:manage` 是既有缺口。邀请接口自行校验即可，不把补齐身份查询当成前置任务。
