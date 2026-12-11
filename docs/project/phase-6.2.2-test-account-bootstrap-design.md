# Phase 6.2.2：隔离环境验收账号初始化方案

只设计，不实施。没有改代码，没有写数据库，没有读取 `deploy/stack.env`、`.env`、密码、密码 Hash、Token 或密钥。

目标是为 `day119accept` 准备一个新的验收身份，并继续使用现有的密码编码、租户上下文和角色权限。不写手写 `INSERT`，不新增公开注册接口，不改历史用户。

## 1. 当前创建代码和数据关系

`IdentityService.createTenant` 写入 `business.tenant`，然后为该租户插入三个角色，并按固定表写入 `business.role_permission`：

| 角色 | 权限 |
| --- | --- |
| `tenant_admin` | `tenant:manage`、`contract:read`、`contract:write`、`contract:submit`、`approval:decide`、`policy:manage`、`memory:read_tenant`、`memory:manage_tenant` |
| `contract_manager` | `contract:read`、`contract:write`、`contract:submit` |
| `approver` | `contract:read`、`approval:decide` |

`createUser` 要求当前线程已经有 `TenantContext`。它调用 `PasswordHasher.hash`，再由 `IdentityRepository.insertUser` 写入 `id`、`tenant_id`、`login_name`、`password_hash`、`display_name`、`status=active`。不写邮箱，表上也没有邮箱列。不在插入语句里写 `token_version`，因此 V9 之前和之后都能用：没有该列时语句不依赖它，有该列时使用默认值 `0`。

`assignRole` 在同一租户内写入 `business.user_role`。角色已存在时抛出「用户角色关联已存在」，不会改权限集合。

唯一约束：

- `business.tenant.code` 全局唯一。
- `business.app_user (tenant_id, login_name)` 唯一。
- `business.role (tenant_id, code)` 唯一。
- `business.user_role` 主键是 `(user_id, role_id)`。

冲突由 `IdentityRepository.mapConstraint` 转成 409，不返回 Hash。

`PasswordHasher` 使用 `new BCryptPasswordEncoder()`，也就是 Spring Security 默认的 BCrypt，强度 10。登录时 `AuthService` 用同一个 `matches`。没有单独的强度配置。

这些方法目前没有 HTTP 入口。`IdentityController` 只做查询和角色检查。集成测试在自己的事务里调用 `createUser`，事务结束会回滚，不能拿来给 `day119_accept` 留账号。

## 2. RLS 和数据库权限

`business.tenant` 没有 RLS。`app_user`、`role`、`user_role`、`role_permission` 启用了 RLS 并且 `FORCE`。策略 `tenant_isolation` 要求 `tenant_id` 等于 `set_config('app.tenant_id', ..., true)`。`true` 表示设置只在当前事务内有效。

因此初始化程序必须：

- 以 `business_app` 连接，不能用超级用户或 `business_migrator`。`business_app` 已有这些表的 INSERT、SELECT、UPDATE、DELETE。
- 先插入租户，再 `TenantContext.set`，然后在同一事务里建用户和分配角色。`createUser` 会执行 `set_config`。
- 不把这段逻辑放进 `dev` 或 `prod`。`dev` 会在启动时执行 Flyway，可能把 V9 应用到 `day119_accept`。`prod` 会因为 JAR 含 V9 而守卫失败。初始化任务不能顺带迁移。

只读事实：`day119_accept` 已有历史租户和 `tenant_admin`，但口令不可用。新账号不应复用这些租户，避免和旧数据缠在一起，也避免误改旧用户。

## 3. 三种方式

| | A. 本机一次性 CLI | B. 独立一次性任务 | C. 扩展现有测试 |
| --- | --- | --- | --- |
| 做法 | 本机进程连接 `127.0.0.1:55721/day119_accept`，控制台读口令 | 与 `migrate` 类似的 Spring profile，跑完退出 | 用集成测试的 `createUser` 在隔离库落数据 |
| 安全性 | 容易拒绝错误库名，也容易使用无回显输入 | 同样能做库名拒绝。放进 Compose 时容易没有 TTY，口令只好走环境变量，违反交互输入要求 | 测试使用 `dev` profile，会触发迁移；测试事务默认回滚。为了留数据而关回滚，容易写错库 |
| 实现成本 | 一个 profile、一个数据源配置、一个 Runner | 与 A 几乎相同，再加 Compose 服务 | 看起来文件少，但要拆掉测试的安全边界 |
| 可审计 | 日志只记租户编码、登录名、角色和权限码 | 同左。容器日志更容易被采集 | 测试输出和验收操作混在一起 |
| 重复执行 | 可做成发现即退出，不改口令 | 同左 | 测试重复跑通常再插一行或回滚，语义不稳定 |

C 排除。A 和 B 的代码可以是同一个 Runner。推荐的运行方式是 A：本机前台进程。不把该任务加进 `docker compose up`，避免无 TTY 时把口令放进环境变量或文件。

## 4. 推荐实现

新增 profile `bootstrap-account`。它只创建 `business_app` 数据源和这一个 Runner，不启动 Web，不跑 Flyway，不加载 prod 守卫。

Runner 在任何插入之前执行：

1. `current_database()` 必须是 `day119_accept`。
2. `current_user` 必须是 `business_app`，且不是超级用户。
3. 数据库名若是 `enterprise`、`day119_memory_grant_accept` 或 `phase54_jwt_v9`，直接退出。
4. 进程参数里的 `POSTGRES_DB` 也必须是 `day119_accept`。两者不一致就退出。
5. 没有控制台时退出。口令只用 `Console.readPassword()`，用后清掉字符数组。禁止命令行参数、环境变量、日志和文件保存用户口令。
6. 数据库口令仍由操作者自己放进进程环境 `BUSINESS_APP_PASSWORD`。程序不打印它，也不读取 `stack.env`。

固定身份，避免打到历史账号：

- 租户编码 `phase62accept`
- 登录名 `phase62accept`
- 显示名 `Phase 6.2 acceptance`
- 角色只分配 `tenant_admin`

重复执行：

- 租户和登录名都已存在：不更新密码，不改状态，只读出角色和权限码后退出 0。
- 租户已存在但登录名不存在：只补这个用户和角色，不动该租户里的其他用户。
- 用户已存在但没有 `tenant_admin`：只补角色，不改密码。
- 登录名已存在于别的租户：不处理，因为唯一约束是租户内的。新租户下的同名用户是另一行。

创建路径只调用 `createTenant`、`createUser`、`assignRole`。一个外层事务包住这三步；失败则一起回滚。不手写 SQL。

完成后打印租户编码、登录名、用户 ID、角色码、权限码。不打印密码和 Hash。然后由操作者在前端登录页自行输入口令。

## 5. 需要新增的文件

实施时才添加，本次不写：

- `backend-java/src/main/java/com/example/enterprise/identity/AcceptanceAccountBootstrap.java`：profile `bootstrap-account` 的一次性 Runner。
- `backend-java/src/main/java/com/example/enterprise/config/BootstrapAccountDataSourceConfig.java`：仅该 profile 的 `business_app` 数据源。
- `backend-java/src/main/resources/application-bootstrap-account.yml`：`web-application-type: none`，数据源 URL 来自环境变量，用户名固定 `business_app`，不配置 Flyway。
- `backend-java/src/test/java/com/example/enterprise/identity/AcceptanceAccountBootstrapTest.java`：用假库名和假查询结果验证拒绝条件和重复执行不调用更新。不连接 `day119_accept`。

不改 `AuthController`、`IdentityController`、现有迁移和 Compose 服务。不把该 profile 放进 `day119accept` 的常规启动。

## 6. 安全执行步骤

实施并经审查后，由操作者本机执行，而不是由代理读取环境文件：

1. 确认 Docker 里 `day119accept-postgres-1` 仍映射 `127.0.0.1:55721`，且没有重建 Java 或 Python。
2. 自己把 `BUSINESS_APP_PASSWORD` 放进当前进程环境。不要把它写进命令行参数。
3. 设置 `POSTGRES_HOST=127.0.0.1`、`POSTGRES_PORT=55721`、`POSTGRES_DB=day119_accept`。
4. 在有 TTY 的前台运行 `spring-boot:run`，profile 只设为 `bootstrap-account`。
5. 提示出现后输入一次口令。程序应先打印数据库名和角色，确认是 `day119_accept` / `business_app`，再插入。
6. 记录租户编码、登录名、角色和权限码。不记录口令。
7. 用浏览器登录页验证一次。登录成功只记 HTTP 状态。

任一步发现数据库名不是 `day119_accept`，停止。不要改历史租户 `day119`、`day120x`、`day121`、`day121x`。

## 7. 验收和回滚

验收：

- 新租户 `phase62accept` 为 `active`。
- 新用户属于该租户，状态 `active`，角色为 `tenant_admin`。
- 权限查询包含 `contract:read`、`contract:write`、`contract:submit`、`approval:decide`、`memory:read_tenant`。
- 历史租户的用户数和角色分配数不变。
- Flyway 仍是 1–8。该任务不应该执行 V9。
- 重复运行第二次时不改密码 Hash，日志说明账号已存在。

这些权限覆盖合同创建、知识入库（`contract:read`）、审查启动（`contract:submit`）、审批决定（`approval:decide`）和租户级知识问答（`memory:read_tenant`）。Memory 管理还需要 `memory:manage_tenant`，`tenant_admin` 已包含。不需要再加别的角色。

回滚：

- 插入中途失败由事务回滚，不留半个用户。
- 成功后不删除行，也没有对外删除接口。若还没有合同和文件，该租户可以闲置。
- 不重置历史用户密码，不把新用户口令写回 `stack.env`。
- 若确认这个新租户必须停用，另开任务，显式调用已有的状态更新，而不是在初始化工具里做隐式覆盖。

## 8. 仍需确认

1. 是否同意新租户编码和登录名都用 `phase62accept`，而不是复用 `day119`。
2. 是否由操作者本人在本机 TTY 输入口令，并自行提供 `BUSINESS_APP_PASSWORD`。
3. 是否接受初始化工具只连接 `127.0.0.1:55721/day119_accept`，连错库名即失败。
4. 确认实施任务可以新增第 5 节的四个文件，但仍不增加 HTTP 注册接口，也不手写用户插入 SQL。

未确认前不实施。
