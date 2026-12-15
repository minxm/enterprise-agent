# 企业自主注册 V1.0

日期：2026-12-14

## 1. 原有架构复用情况

- 登录仍使用 `POST /api/auth/login`、原有 `AuthService` 与 JWT，不修改 Token 格式或认证流程。
- 注册通过 `IdentityService.createTenant` 建立租户及项目已有角色、权限；`createUser` 使用现有 BCrypt `PasswordHasher`；`assignRole` 关联既有 `tenant_admin` 角色。
- 数据访问沿用 `IdentityRepository`、事务内 `app.tenant_id` 和 `TenantContext`。未修改 Python Agent、Memory、Checkpoint 或 RAG。
- 租户编码由服务端生成 `reg-` 加 UUID 十六进制字符串，客户端无权指定。当前数据库对租户编码全局唯一，对登录名实行 `(tenant_id, login_name)` 唯一。

## 2. 新增和修改的文件

新增：

- `backend-java/src/main/java/com/example/enterprise/registration/RegistrationRequest.java`
- `backend-java/src/main/java/com/example/enterprise/registration/RegistrationView.java`
- `backend-java/src/main/java/com/example/enterprise/registration/RegistrationService.java`
- `backend-java/src/main/java/com/example/enterprise/registration/RegistrationController.java`
- `backend-java/src/test/java/com/example/enterprise/registration/RegistrationIntegrationTest.java`
- `frontend/src/auth/register.ts`、`frontend/src/auth/register.test.ts`
- `frontend/src/pages/register/index.tsx`

修改：

- `backend-java/src/main/java/com/example/enterprise/config/SecurityConfig.java`：仅开放匿名 `POST /api/auth/register`。
- `frontend/src/pages/login/index.tsx`：增加注册入口及注册成功提示。
- `frontend/src/router/index.tsx`：增加 `/register` 路由。

## 3. 注册 API 契约

`POST /api/auth/register`，匿名可调用，`Content-Type: application/json`。

请求只接受：

```json
{
  "enterpriseName": "企业名称",
  "adminName": "管理员姓名",
  "loginName": "admin",
  "password": "Strong-Password-2026!"
}
```

`tenant_id`、角色、权限、状态等额外属性会被 JSON 反序列化拒绝。成功响应的 `data` 仅含生成的 `tenantCode` 和 `loginName`，不返回 Token 或密码材料。密码确认只在浏览器校验，不发送到后端。

输入规则：企业名必填且最多 120 字；管理员姓名必填且最多 80 字；登录名为 3 至 64 位 ASCII 字母、数字、点、下划线或连字符，并以字母或数字开头；密码为 12 至 72 位可见 ASCII 字符，至少包含大小写字母、数字和符号。

## 4. 前端注册流程

登录页链接至 `/register`。注册页校验必填项、登录名格式、密码长度和复杂度，以及两次密码一致。提交成功后返回 `/login`，提示生成的企业编码和登录名，用户再通过原有登录 API 登录。API 的 400 与 409 消息会显示给用户；内部错误由现有全局异常处理器转换为通用错误。

## 5. 租户和管理员创建流程

服务方法在单个 `@Transactional` 事务中依次：生成随机租户编码、调用 `createTenant` 建立新租户及其现有角色权限、设置新租户 `TenantContext`、调用 `createUser` 创建管理员、查找该租户的 `tenant_admin`、调用 `assignRole` 并确认管理员只有该角色。最后总会清除 Java `TenantContext`。任何未处理异常都会使事务回滚。

## 6. 安全措施

- API 请求 DTO 没有租户 ID、角色 ID、角色码、权限、状态或管理员标志字段，并拒绝未知 JSON 属性。
- 新租户和用户 ID 由现有服务生成；租户编码由服务端随机生成。
- BCrypt 处理密码。ASCII 密码限制与 BCrypt 的 72 字节输入上限一致。
- 数据库唯一约束仍是并发正确性的最终保障。租户编码冲突会触发事务失败并回滚；UUID 随机编码使冲突概率极低。
- 角色分配通过现有租户上下文及复合外键执行，不接受客户端授权信息。
- 注册流程本身不更新既有租户或用户。为启动当前 Java 基线，按批准的发布方案执行了已有 V9 迁移；迁移只新增 `business.app_user.token_version` 整数列、默认值 0 和非负约束。

## 7. 测试结果

- 前端注册 API 测试：2 项通过。
- 前端 TypeScript 检查及生产构建：通过；Vite 报告当前应用 bundle 大于 500 KB 的既有体积提示。
- 新增 Java `RegistrationIntegrationTest` 覆盖成功注册后登录、tenant_admin 角色、租户上下文及非法/额外授权字段。
- Java 测试未运行。Java 正式镜像在 Docker 内编译成功，但 Dockerfile 跳过测试；本机 `JAVA_HOME` 未配置，因此未宣称后端集成测试通过。
- 代码包含单事务流程，但本次没有在真实 PostgreSQL 上验证回滚、约束冲突或并发行为。
- 部署后通过 `http://127.0.0.1:18081/register` 验证页面和 JS bundle 均返回 200；经 Nginx 代理的空注册请求返回 400，虚构账号登录返回 401。没有提交有效注册请求，因此没有创建验收租户或管理员。
- 后续用户完成了一次真实注册。只读检查确认最近注册账号及租户均为 active，`token_version=0`；不读取密码哈希。因认证接口对企业编码、账号、密码统一返回“登录失败”，日志无法区分用户输入错误的字段。
- 随后修复登录页：注册完成跳转后自动预填 API 返回的租户编码和登录名。前端测试与生产构建通过，已更新运行中的前端容器；登录页和 JS bundle 返回 200。注册后真实密码登录仍需用户在浏览器确认。
- Java 初次启动检查发现缺少 `@EnableWebSecurity`，修复后新 Java 健康检查通过，启动日志显示 schema 兼容且未执行迁移。

## 8. 数据库迁移情况

注册功能没有新增数据库对象；复用现有 V1 身份表及角色/权限初始化。但新 Java 基线包含 JWT 用户级撤销功能，启动要求已有 V9 schema，因此按授权的 `docs/operations/jwt-token-version-release.md` 执行了 V9。

- 执行时间：2026-12-14；数据库：`day119_accept`；迁移角色：`business_migrator`；结果：成功执行 1 个版本。
- V9 增加 `business.app_user.token_version integer NOT NULL DEFAULT 0` 和 `CHECK (token_version >= 0)`。
- 发布前备份：`D:\WindowsTemp\day119accept-v9-backup\day119_accept-pre-v9.dump`，164,926 字节，SHA-256 `1FE2451C23792B87ADA2244F39B8E01FD4AEA3E322971EA68080D2D022B31732`。`pg_restore --list` 可读取归档；没有在全新 PostgreSQL 实例执行实际恢复演练。
- 迁移后核对：Flyway V1–V9 全成功；V9 安装者为 `business_migrator`；列、默认值、约束有效；`app_user` 所有者、RLS、策略和 `business_app` 权限保持。`day119_memory_grant_accept` 仍为 V1–V8 且无 `token_version`。

## 9. 未完成事项和风险

- Java 集成测试待在配置了 Java 运行时和隔离测试数据库的环境中执行；有效注册后的创建、登录、租户权限和事务回滚尚未通过端到端验收。
- 已更新 `day119accept` Java 与前端容器；后续只重建前端以预填注册账号。旧镜像保留为 `enterprise-agent-java:day119-pre-v9` 和 `enterprise-agent-frontend:day119-pre-logout`。Python、PostgreSQL、Redis、MinIO 未重建。
- 备份归档通过列表读取校验，但尚未演练还原到独立 PostgreSQL 16 实例。
- 登录名按既有规则只在单个租户内唯一，因此不同企业可以使用相同登录名；每次注册的新租户不因其他租户已有同名登录名而冲突。随机租户编码理论上仍可能碰撞，届时事务失败，用户可重试。
- 注册端点目前没有速率限制、验证码或邮件验证。它们不在本次范围内，但公开部署前应评估滥用防护。
- 当前错误响应将参数校验失败统一显示为“请求参数不合法”；不会回显 SQL 或数据库内部详情。

## 10. 后续真实验收步骤

1. 在隔离测试数据库执行 `RegistrationIntegrationTest`，验证注册后登录和 `tenant_admin` 权限；模拟创建/分配失败并确认完整回滚。
2. 通过浏览器打开 `http://127.0.0.1:18081/register`，使用符合复杂度规则的测试密码完成一次真实注册，记录新生成的企业编码和登录名，然后登录并核对租户角色。
3. 在隔离库验证并发请求、同名账号跨租户隔离及额外授权字段拒绝。避免在生产或含现有数据的库中做故障注入测试。
4. 在单独 PostgreSQL 16 实例演练备份恢复；监控 V9 的 JWT 撤销与登录行为。不要删除 V9 列或其 Flyway 历史。
