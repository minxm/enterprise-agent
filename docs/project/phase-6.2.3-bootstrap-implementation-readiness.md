# Phase 6.2.3：验收账号初始化实现前检查

检查日：2026-12-09。只读源码，并对 `day119_accept` 做了目录级权限查询。没有写数据，没有读口令、Hash 或环境文件，没有启动服务。

结论：**B. 有条件开始实现。** 租户创建、RLS 和 `business_app` 的表权限没有阻断。新 profile 若按现有 Bean 的 profile 和被排除的自动配置直接运行，会缺少身份服务和事务管理器。这两件事必须写进实现，否则不能调用现有方法，也不能保证三步同一事务。

## 1. 租户上下文调用链

已由源码确认。

`createTenant` 不读取 `TenantContext`。它直接插入 `business.tenant`，然后 `IdentityRepository.applyTenant` 执行 `select set_config('app.tenant_id', ?, true)`，再插入该租户的 `role` 和 `role_permission`。`true` 表示 GUC 只在当前事务内有效。方法结束时没有 `TenantContext.set`。

`createUser` 和 `assignRole` 都先调用 `openTenant()`。`openTenant` 调用 `TenantContext.require()`，然后再次 `applyTenant`。`require()` 优先取 `SecurityContext` 里的 `AuthenticatedUser`，否则取线程上的 `TenantContext`。CLI 没有登录态，所以调用方必须先 `TenantContext.set`。只设置数据库 GUC 不够，线程上下文为空时这两个方法抛出「租户上下文未建立」，不会插入。

因此一次正确调用是：

1. `createTenant`。
2. `TenantContext.set(新租户 id)`。
3. `createUser`。
4. `findRoleByCode("tenant_admin")` 后 `assignRole`。
5. `finally` 里 `TenantContext.clear()`。

`clear()` 已存在，但 `createUser` 和 `assignRole` 自己不调用它。一次性进程退出后线程消失；实现仍应在 `finally` 清理，避免同进程内后续查询串租户。这不是阻断。

`business.tenant` 和 `business.permission` 没有 RLS。`app_user`、`role`、`user_role`、`role_permission` 是 `ENABLE` 且 `FORCE`，策略 `tenant_isolation` 的命令是 `ALL`，USING 和 WITH CHECK 都是 `tenant_id` 等于当前事务里的 `app.tenant_id`。新租户的插入不依赖已经存在的管理员。`business_app` 不是表主，也不是超级用户，所以这些策略对它生效。GUC 在同一事务中已经设置时，策略允许插入新租户的用户和角色关联。GUC 为空时，策略拒绝这些行。这是策略文本的直接结论，本次没有用 `business_app` 实际插入。

## 2. business_app 权限

`day119_accept` 上本次只读查询，连接角色是该实例的超级用户，用 `has_table_privilege('business_app', ...)` 看授权，没有以 `business_app` 执行 DML。

| 表 | SELECT | INSERT | RLS | 初始化是否要写 |
| --- | --- | --- | --- | --- |
| `tenant` | 有 | 有 | 无 | 要 INSERT |
| `permission` | 有 | 有 | 无 | 只 SELECT 权限 id |
| `role` | 有 | 有 | 有，FORCE | `createTenant` 要 INSERT |
| `role_permission` | 有 | 有 | 有，FORCE | `createTenant` 要 INSERT |
| `app_user` | 有 | 有 | 有，FORCE | 要 INSERT |
| `user_role` | 有 | 有 | 有，FORCE | 要 INSERT |

UPDATE 和 DELETE 也都为真。来源是建表时 `business_migrator` 的默认授权，不是本次新 GRANT。表级 INSERT 不能代替 RLS：有 INSERT 而没有匹配的 `app.tenant_id` 时，角色、用户和关联仍然插不进去。

已由既有测试验证的是：集成测试在自建租户上调用 `createUser` 和 `assignRole` 可以成功，测试结束回滚。那些测试没有跑在 `day119_accept` 上。本次没有在 `day119_accept` 上用 `business_app` 做插入试验。

权限没有缺口，不需要补授权。方案里若只给 `role` 和 `role_permission` 查权限，会漏掉 `createTenant` 的插入；现有授权已经包含这些 INSERT。

## 3. 事务和回滚

已由源码确认。

`IdentityService` 的三个方法都是 `@Transactional`，默认 `REQUIRED`。`IdentityRepository` 只用构造器注入的一个 `JdbcTemplate`，没有自己的事务或异步。`application.yml` 排除了 `DataSourceTransactionManagerAutoConfiguration`。`dev` 和 `prod` 能提交事务，是因为 `DevInfrastructureConfig` 提供了 `DataSourceTransactionManager`。`bootstrap-account` 不会加载这个配置。

因此：

- 新 profile 必须自己声明同一个 `DataSource` 上的 `DataSourceTransactionManager`。否则 `@Transactional` 不开启事务，每条 JDBC 自动提交。`set_config(..., true)` 会随语句结束失效，随后的角色插入被 RLS 拒绝，已经自动提交的租户行会留下。
- 有事务管理器时，外层 Bean 的一个 `@Transactional` 方法调用这三个 service 方法，会加入同一个事务。中途异常会回滚租户、角色、用户和关联。不能在 Runner 里自调用自己的 `@Transactional` 方法，否则代理不生效。
- 没有独立事务或异步写入。
- 「用户已存在就退出」必须在插入前用 SELECT 完成。现有 `IdentityRepository` 没有按租户编码查找的方法；`AuthRepository.findTenantByCode` 有，但它也只在 `dev` 和 `prod` 注册。实现要在写之前查询；不能靠唯一约束冲突来代替，因为冲突会回滚整个事务，虽然不会改旧密码，但不是「写之前退出」。重复调用 `assignRole` 会抛出「用户角色关联已存在」并回滚同一事务里的新插入。

尚未在 `day119_accept` 上执行这次回滚。结论来自事务注解和自动配置排除，不是一次失败演练。

## 4. 隔离保护

方案可以做到，但 profile 名字本身不做这些检查。实现时必须写进 Runner，并在第一次 INSERT 之前执行。

| 要求 | 现有代码 | 实现时 |
| --- | --- | --- |
| `current_database()` 为 `day119_accept` | 没有这个工具 | 不匹配则退出 |
| 拒绝 `enterprise`、`day119_memory_grant_accept`、`phase54_jwt_v9` | 同上 | 同一次查询 |
| `current_user` 为 `business_app` 且非超级用户 | 迁移代码对 `business_migrator` 有类似检查，初始化还没有 | 失败则退出 |
| 不使用 `dev`、`prod`、`migrate` | Flyway 只在 `dev` 的 Bean 和 `migrate` 的 `BusinessSchemaMigration` 里执行；自动配置已排除 | 激活的 profile 只能是 `bootstrap-account`，否则退出 |
| 口令不来自参数、环境变量或文件 | `PasswordHasher` 只接收字符串并做 BCrypt，默认强度 10 | 仅 `Console.readPassword()`，没有控制台就失败；用后清掉数组；不打印密码和 Hash |
| 不重置历史口令 | `createUser` 只 INSERT，冲突不 UPDATE | 发现既有登录名后不调用 `createUser` |
| 失败整体回滚 | 依赖上一节的事务管理器 | 必须具备 |

`IdentityService`、`IdentityRepository`、`PasswordHasher` 的 `@Profile` 都是 `dev` 和 `prod`。只加一个新 profile 时，这些 Bean 不会创建，Runner 无法调用它们。实现必须把 `bootstrap-account` 加进这三个类的 profile，或者让 Runner 在发现缺少 Bean 时失败。这是条件，不是另写一套用户插入。

## 5. 拟新增和修改的文件

不新增 Maven 依赖。控制台和 BCrypt 已在现有依赖里。

| 文件 | 职责 | 初始化逻辑 | 口令 | 数据库 | 新依赖 |
| --- | --- | --- | --- | --- | --- |
| `config/BootstrapAccountDataSourceConfig.java` | 仅 `bootstrap-account` 的 `business_app` 数据源和事务管理器 | 否 | 否，只使用已有的 `BUSINESS_APP_PASSWORD` | 是 | 否 |
| `identity/AcceptanceAccountBootstrap.java` | 库名和角色检查、控制台读口令、设置并清理 `TenantContext`、按顺序调用现有三个方法 | 是 | 是 | 是 | 否 |
| `application-bootstrap-account.yml` | `web-application-type: none`，URL 来自环境变量，用户名固定 `business_app`，不配置 Flyway | 否 | 否 | 连接参数 | 否 |
| `AcceptanceAccountBootstrapTest.java` | 假数据源验证错误库名、多余 profile、已存在时不调用 `createUser` | 否 | 用假口令，不连接隔离库 | 否 | 否 |

另外修改三处已有 `@Profile`，加入 `bootstrap-account`：`IdentityService`、`IdentityRepository`、`PasswordHasher`。不改控制器，不加 HTTP 注册，不写迁移。

## 6. 仍然存在的风险

- 实现忘记事务管理器时，租户行可能在角色插入失败后留下。这是实现错误，不是当前库的权限问题。
- 容器内端口是 5432，不能用库内端口区分 `day119_accept` 和 `enterprise`。只能依赖库名和调用方明确传入的 `127.0.0.1:55721`。
- 本次没有用 `business_app` 在 `day119_accept` 上实际插入。授权查询不能代替那一次写入。
- 重复执行的「写之前退出」还没有现成查询组合，实现时要补上，不能更新已有 Hash。
- 初始化成功不会把口令写回 `stack.env`。后续登录仍由操作者在浏览器输入。

## 7. 结论

**B. 有条件开始实现。**

三个重点里，租户上下文和 RLS 允许这条路径，`business_app` 对所需表具备 SELECT 和 INSERT，三个 service 方法可以加入同一个事务。开始写代码前，实现范围必须包含：

1. 为 `bootstrap-account` 提供数据源和 `DataSourceTransactionManager`。
2. 让 `IdentityService`、`IdentityRepository`、`PasswordHasher` 在该 profile 下可加载。
3. 外层事务里先检查库名和 `business_app`，再按「设置 TenantContext → createTenant / createUser / assignRole」执行，并在 `finally` 清理上下文。
4. 账号已存在时只查询，不调用 `createUser`，不更新密码。
5. 拒绝同时激活 `dev`、`prod` 或 `migrate`。

未满足这些条件时不要开始写初始化工具。本次没有实现该工具。
