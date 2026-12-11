# Phase 6.2.5：验收账号初始化实际运行前安全审查

审查日：2026-12-09。只读源码、Flyway SQL、Phase 6.2.4 测试和文档。没有启动 `AcceptanceAccountApplication`，没有连接数据库，没有写数据，没有读取环境文件、口令或 Hash。

结论：**B. 有条件进入实际初始化。**

数据一致性没有阻断问题。登录名不是全局唯一，其他租户的同名用户不会留下半成品，也不会被这次任务修改。进入实际运行前必须遵守文末的启动条件。专用入口没有把“只能从该入口启动”做成不可绕过的硬限制。

## 1. 用户名唯一约束

已由 Flyway SQL 确认。`V1__create_identity.sql` 中：

```sql
CONSTRAINT app_user_login_unique UNIQUE (tenant_id, login_name)
```

`login_name` 不是全局唯一。同一登录名可以出现在不同租户。V2 至 V9 没有改这条约束。V9 只增加 `token_version`。

因此：

- 其他租户已经有相同登录名时，新建租户下的插入不违反 `app_user_login_unique`。任务会创建另一个用户，历史用户不变。
- 同一租户内再次插入相同登录名时，数据库拒绝。`IdentityRepository.write` 把 `DataIntegrityViolationException` 转成 `IdentityException`，消息固定为「同一租户内登录名已存在」。
- 这个异常继承 `RuntimeException`，且没有把驱动异常设为 cause。`mapConstraint` 只拿驱动文本匹配约束名，不把该文本放进新异常。唯一键是 `(tenant_id, login_name)`，驱动的冲突明细通常也不包含 `password_hash`。
- Runner 只记录这个新异常的消息。消息里若含 `password`、`jdbc:` 或 `$2`，则只记录异常类名。

已由源码确认：工具自己的异常和日志路径不输出口令或 Hash。尚未用一次真实唯一约束冲突核对驱动或连接池是否另有调试日志。默认配置没有打开 JDBC 调试日志。

## 2. RLS 对用户名预检查的影响

已由 Flyway SQL 确认。`business.app_user` 是 `ENABLE` 且 `FORCE ROW LEVEL SECURITY`。策略 `tenant_isolation` 要求 `tenant_id` 等于当前事务里的 `app.tenant_id`。`business_app` 不是表主，也不是超级用户，空 GUC 下看不到任何用户行。

`loginNameExists` 是：

```sql
select count(*) from business.app_user where login_name = ?
```

它没有先设置租户。预检查因此看不到其他租户的登录名，也不能证明本租户里没有这个名字，因为本租户此时还不存在。

这不需要关闭 RLS，也不需要额外授权。安全处理方式是承认联合唯一，而不是做跨租户查询：

1. 用没有 RLS 的 `business.tenant.code` 做重复执行判断。编码已存在则在 `createTenant` 之前返回。
2. 同一租户里的登录名冲突交给 `app_user_login_unique`。异常是运行时异常，外层事务回滚，不更新旧 Hash。
3. 其他租户的同名登录名按表结构允许。新行属于新租户，旧行不动。

预检查返回“登录名已存在”只在当前 GUC 能看见该行时成立。它不是全局去重。

## 3. 唯一约束冲突和事务回滚

已由源码确认，并由 Mock 事务测试覆盖“运行时异常会回滚”这一层。

- 初始化数据源配置里唯一的事务管理器是 `DataSourceTransactionManager`，绑定该 profile 的 `business_app` 数据源，并标为 `@Primary`。
- `initialize`、`createTenant`、`createUser`、`assignRole` 都是 `REQUIRED`。Runner 调用的是 Spring 代理，三者加入同一个事务。
- `createUser` 抛出运行时异常时，测试看到连接 `rollback`，且没有 `commit`，`assignRole` 未被调用。`TenantContext` 在 `finally` 里清除。
- `assignRole` 失败时同样回滚，此时 `createTenant` 和 `createUser` 都已调用。
- 真实的 `app_user_login_unique` 或 `tenant_code_unique` 会先变成 `IdentityException` 再抛出。它同样是运行时异常，走同一条回滚规则。17 个测试里没有一条在真实 PostgreSQL 上触发约束。
- 角色结果不是恰好一个 `tenant_admin` 时抛出 `BootstrapRejectedException`，Mock 事务同样回滚。
- 租户编码或登录名预检查命中时，在 `createTenant` 之前返回，并把当前事务标成只回滚。Mock 连接上是 `rollback` 而不是 `commit`。

尚未在 `day119_accept` 上验证真实回滚后的行数。

## 4. 租户编码唯一性

已由 Flyway SQL 确认：`CONSTRAINT tenant_code_unique UNIQUE (code)`。V1 没有给 `business.tenant` 启用 RLS，后续迁移也没有给这张表加策略。

`findTenantByCode` 在 `createTenant` 之前执行。Mock 测试确认编码已存在时不调用 `createTenant`、`createUser`、`assignRole`。并发时两个进程可能都通过预检查，后提交的一方会撞上 `tenant_code_unique`，得到「租户编码已存在」并回滚自己的事务。先提交的一方保留完整结果。这条并发路径尚未用数据库验证。

重复执行同一个租户编码，按源码会在任何插入之前退出，不修改已有租户和用户。

## 5. 启动保护

| 检查 | 结论 | 证据 |
| --- | --- | --- |
| 专用入口关闭 Web | `AcceptanceAccountApplication` 调用 `setWebApplicationType(NONE)` | 已由源码确认，未实际启动 |
| 专用入口排除 Flyway 自动配置 | `@SpringBootApplication.exclude` 含 `FlywayAutoConfiguration`。扫描范围只有 `bootstrap` 包，不包含 `DevInfrastructureConfig` 和 `BusinessSchemaMigration` | 已由源码确认，未看启动日志 |
| 同时出现 dev/prod/migrate | 启动前检查命令行 `--spring.profiles.active` 和环境变量 `SPRING_PROFILES_ACTIVE`。Runner 再要求激活 profile 恰好是 `bootstrap-account`，这项发生在读口令和控制台之前 | 已由单元测试验证参数和环境变量；未启动进程 |
| 数据源身份 | JDBC 库名不是 `day119_accept` 或用户名不是 `business_app` 时，不创建连接池。事务内还要核对 `current_database()`、`current_user` 和 `rolsuper`，不通过则不调用 `createTenant` | URL 判断是纯函数测试。会话查询是 Mock，没有执行这条 SQL |
| 库名或角色不匹配 | 抛出异常并终止本次初始化 | Mock |
| 控制台不可用 | `System.console()` 为空时在 `readPassword` 之前拒绝 | 测试传入的是空控制台，不是真实终端 |
| 账号口令后备路径 | 不读账号口令环境变量，不读文件。位置参数以及名为 `password` 的选项会被拒绝。`enterprise.bootstrap.datasource.password` 这种带 `.password` 的参数也会被拒绝 | 单元测试 |
| 数据库连接口令 | 仍来自环境变量 `BUSINESS_APP_PASSWORD`。这是连接口令，不是验收用户口令 | 已由配置确认 |

启动保护的缝隙，已由源码确认：

- 业务入口 `EnterpriseApplication` 只拒绝参数和环境变量里的 `bootstrap-account`。`-Dspring.profiles.active=bootstrap-account` 不在这个检查里。业务入口会扫描 `bootstrap` 包，因此这条系统属性会装上初始化 Bean，并且仍按 Servlet 方式启动 Web。专用入口不会。
- 专用入口若被系统属性再打开 `dev`，初始化数据源的 profile 含 `!dev`，不会创建；`dev` 的 Flyway Bean 又不在扫描范围内。结果是上下文起不来，不会迁移，也不会写用户。这条失败路径没有跑过。

## 6. 十七个测试的实际覆盖

全部在 `AcceptanceAccountBootstrapTest`。没有真实数据库测试。

| 测试 | 实际验证 | 类别 |
| --- | --- | --- |
| `rejectsDatabaseOtherThanAcceptanceDatabase` | 假身份为 `enterprise` 时不调用仓库和创建方法 | Mock |
| `rejectsDatabaseRoleOtherThanBusinessApp` | 假角色不是 `business_app` 时同样拒绝 | Mock |
| `rejectsSuperuserEvenWhenNamesMatch` | 超级用户标志为真时拒绝 | Mock |
| `exitsBeforeCreateWhenTenantCodeAlreadyExists` | 假查询返回已有租户时不调用 `createTenant` | Mock |
| `exitsBeforeCreateWhenLoginNameAlreadyExists` | 假查询返回登录名已存在时不调用 `createTenant`。不能证明 RLS 下真的查得到 | Mock |
| `existingAccountInsideTransactionDoesNotCommit` | 假连接上预检查命中后 `rollback` | Mock 事务 |
| `setsTenantContextForUserAndRoleThenClearsIt` | 假服务调用期间租户上下文正确，结束后清空，只 `assignRole` 一次，假连接 `commit` | Mock 事务 |
| `rollsBackWhenCreateUserFails` | 假的 `IdentityException` 导致回滚并清空上下文。不是真实唯一约束 | Mock 事务 |
| `rollsBackWhenAssignRoleFails` | 假的角色分配失败导致回滚 | Mock 事务 |
| `rollsBackWhenAssignedRolesAreNotOnlyTenantAdmin` | 假的角色列表多一个角色时回滚 | Mock 事务 |
| `passwordDoesNotAppearInLogsOrExceptionText` | 夹具口令不出现在 Runner 日志和 `toString`。异常是手造的，不是数据库异常 | 单元 |
| `rejectsMissingConsoleBeforeInitialization` | 空控制台时不调用初始化 | 单元 |
| `consoleReadRejectsNullAndDoesNotEchoPassword` | 两次假口令不一致时，异常文本不含口令 | 单元 |
| `consoleUsesDefaultsAndCanAcceptOtherValues` | 空输入使用默认值，也可改成其他文本 | 单元 |
| `refusesForeignProfilesAndPasswordArguments` | 命令行和环境变量里的 dev/prod/migrate 被拒绝；`--password` 不进入初始化 | 单元 |
| `jdbcTargetRejectsOtherDatabasesWithoutOpeningThem` | 三个禁止的库名和错误用户名在纯函数里被拒绝，不建连接 | 单元 |
| `profileLoadsIdentityBeansAndDoesNotDeclareFlyway` | 注解、源码和配置文件文本含预期 profile，且初始化配置不引用 Flyway。没有启动 Spring 上下文 | 源码断言 |

## 7. 剩余风险

- 真实库上的插入、约束冲突和回滚都还没有执行。
- 登录名预检查不能发现其他租户的同名用户。按约束这应当创建新用户，而不是失败。操作者不能把预检查理解成全局用户名占用。
- 业务主类加上 JVM 系统属性 `spring.profiles.active=bootstrap-account` 时，启动前拒绝不会生效，并且会尝试启动 Web。
- 真实终端无回显、进程没有监听端口、Flyway 没有执行，都要等一次实际启动才能看见。

## 8. 结论

**B. 有条件进入实际初始化。**

不需要改代码，也不需要补授权或关闭 RLS。条件是：

1. 只运行 `com.example.enterprise.bootstrap.AcceptanceAccountApplication`。不要运行 `EnterpriseApplication`，不要设置 `-Dspring.profiles.active=bootstrap-account`。
2. 不要同时激活 `dev`、`prod` 或 `migrate`。专用入口在命令行和环境变量上会拒绝；系统属性那条缝靠本条件避开。
3. 输入口令前确认进程没有打开 HTTP 端口。专用入口把 Web 类型设为 `NONE`。
4. 把登录名理解为租户内唯一。其他租户的同名用户不会被预检查看到，也不会被更新。同一个租户编码再次执行时，在插入之前退出。若插入阶段撞上唯一约束，外层事务回滚，不保留只有租户、没有用户的数据。

本次没有进入实际初始化。
