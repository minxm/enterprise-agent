# Phase 6.2.4：验收账号初始化工具实现

实现日：2026-12-09。只增加了初始化工具和对应测试。没有启动 `bootstrap-account`，没有连接 `day119_accept`，没有创建租户或用户，没有执行 Flyway，没有改运行中的容器。

## 1. 修改文件及职责

| 文件 | 职责 |
| --- | --- |
| `bootstrap/AcceptanceAccountApplication.java` | 独立入口。不扫描业务 Web 包，关闭 Web，排除 Flyway、Redis 和 Security 自动配置，并固定激活 `bootstrap-account` |
| `bootstrap/BootstrapAccountDataSourceConfig.java` | 该 profile 独占的 `business_app` 数据源、`JdbcTemplate`、`DataSourceTransactionManager`，以及 `current_database()` / `current_user` 查询 |
| `bootstrap/AcceptanceAccountInitializer.java` | 外层事务。先校验库身份和是否已存在，再调用现有 `createTenant`、`createUser`、`assignRole` |
| `bootstrap/AcceptanceAccountRunner.java` | 控制台输入、拒绝多余 profile 和口令参数、记录不含口令的结果，然后退出进程 |
| `bootstrap/AcceptanceAccountConsole.java` | 租户编码、租户名称、登录名和两次无回显口令 |
| `identity/IdentityService.java`、`IdentityRepository.java`、`PasswordHasher.java` | `@Profile` 增加 `bootstrap-account`，原有 `dev`、`prod` 保留 |
| `identity/IdentityRepository.java` | 增加按编码查询租户、按登录名计数。两条都是 SELECT |
| `EnterpriseApplication.java` | 业务入口发现 `bootstrap-account` 时直接退出，避免和 dev/prod 混跑 |
| `application-bootstrap-account.yml` | 只声明 `enterprise.bootstrap.datasource`，不覆盖 `spring.datasource` |
| `AcceptanceAccountBootstrapTest.java` | 17 个单元测试，使用 Mock 和内存事务，不连接业务库 |

初始化包里没有 `INSERT`、`UPDATE` 或 `DELETE`。租户、用户和角色写入仍走 `IdentityService`。

## 2. Profile 和 Bean

已由源码确认，并由测试核对注解：

- `IdentityService`、`IdentityRepository`、`PasswordHasher` 在 `dev`、`prod`、`bootstrap-account` 下注册。
- 数据源配置、Runner、Initializer 的 profile 是 `bootstrap-account & !dev & !prod & !migrate`。因此现有 dev/prod 启动不会装上这套 Bean。
- `AcceptanceAccountApplication` 只扫描 `bootstrap` 包，再显式导入上述三个身份类。不加载合同、审批、文件和内部接口。
- 入口把 Web 类型设为 `NONE`。配置文件没有 `web-application-type`，所以这个 profile 文件本身不会把正在运行的 dev/prod 改成非 Web。
- Flyway 自动配置在该入口被排除。`dev` 的迁移 Bean 和 `migrate` 的 `BusinessSchemaMigration` 都带有自己的 profile，不会在单独的 `bootstrap-account` 中创建。测试确认数据源配置类没有 Flyway 返回类型。
- 若从 `EnterpriseApplication` 传入 `bootstrap-account`，进程在 Spring 启动前退出。

## 3. 数据源和事务

已由源码确认：`transactionManager` Bean 返回 `new DataSourceTransactionManager(dataSource)`，`@Primary`，绑定的是同一个 `business_app` 数据源。项目仍然排除事务管理器自动配置，所以这条 Bean 是该 profile 的事务来源。

`AcceptanceAccountInitializer.initialize` 是 `@Transactional`，传播行为 `REQUIRED`。Runner 调用的是 Spring 代理，不是自调用。`createTenant`、`createUser`、`assignRole` 自身也是 `REQUIRED`，会加入这个外层事务。

已由测试验证：模拟连接上，创建用户失败、分配角色失败、角色结果不是单独的 `tenant_admin` 时都调用了 `rollback` 且没有 `commit`。成功路径调用了 `commit`。账号已存在时，在 `createTenant` 之前返回，并把事务标成只回滚，连接上同样是 `rollback`。

尚未在 `day119_accept` 上演练这次回滚。

## 4. 数据库身份保护

写入前的顺序已由测试验证：

1. 校验租户编码、名称、登录名和口令非空。
2. 读取 `current_database()`、`current_user` 和 `rolsuper`。
3. 库名必须是 `day119_accept`，角色必须是 `business_app`，并且不是超级用户。
4. 再查询租户编码和登录名。任一已存在就返回，不调用 `createTenant`。
5. 然后才创建。

数据源创建前还会解析 JDBC 库名。不是 `day119_accept`，或者用户名不是 `business_app`，或者 URL 自带 `password=` / `user=`，都不会创建连接池。测试覆盖了 `enterprise`、`day119_memory_grant_accept`、`phase54_jwt_v9`。异常文本不包含 URL 里的口令片段。

这次测试没有打开任何数据库连接。

## 5. 租户上下文

`createTenant` 返回后立刻 `TenantContext.set`。测试确认 `createUser` 和 `assignRole` 执行时 `TenantContext.require()` 等于新建租户。`finally` 调用 `TenantContext.clear()`。成功、创建用户失败、分配角色失败和角色校验失败之后，线程上的租户都为空。

新用户只调用一次 `assignRole`，角色编码固定为 `tenant_admin`。不查询、不分配 `contract_manager` 或 `approver`。`createTenant` 仍会按现有服务为新租户插入三套标准角色和权限行；初始化工具没有另写 `role_permission`。若分配后用户角色不是恰好一个 `tenant_admin`，事务回滚。

## 6. 口令和编码

口令只从 `Console.readPassword()` 读两次。没有控制台、两次不一致、或空口令，都在调用初始化之前停止。不接受位置参数，也不接受名为 `password` 的命令行参数。

`createUser` 收到明文后，由现有 `PasswordHasher` 做 BCrypt。测试确认 Hash 以 `$2` 开头，且 Hash 文本不包含明文。`AccountRequest.toString()` 只有租户编码和登录名。失败日志断言不包含测试夹具口令；消息里若出现 `jdbc:` 或 `$2`，只记录异常类名。口令字符数组在 `finally` 中清零。

没有把口令写入文件，也没有密码重置或 `UPDATE`。

## 7. 重复执行

租户编码或登录名查询结果为已存在时，返回“未写入”，退出码按成功处理，不调用 `createUser`，也不修改已有口令。

已由源码确认的限制：`app_user` 有强制 RLS。写入前还没有 `app.tenant_id`，`business_app` 看不到其他租户的用户行。因此登录名预检查只能看到当前 GUC 下可见的行，不能发现别的租户里的同名用户。租户编码在 `business.tenant` 上，该表没有 RLS，重复租户编码可以在写入前拦住。同一租户内的登录名还有唯一约束；若插入阶段冲突，异常会让外层事务回滚，不会改成更新。

## 8. 测试和编译

`AcceptanceAccountBootstrapTest`：Tests run 17，Failures 0，Errors 0，Skipped 0。

同一 Maven 构建用 JDK 25 编译了 128 个主源码文件，随后编译测试代码，BUILD SUCCESS。

没有跑需要 `BUSINESS_APP_PASSWORD` 或真实库的集成测试。那些测试会连接业务库，本次不读取该配置。

## 9. 尚未验证

- 没有用 `business_app` 连接 `day119_accept`，因此没有验证真实 RLS 插入和真实回滚。
- 没有启动 `AcceptanceAccountApplication`，没有创建 `phase62accept` 或任何其他账号。
- 真实终端上的 `System.console()` 无回显只在代码路径中调用；测试使用的是输入替身。
- 登录名预检查在强制 RLS 下看不到其他租户，这一行为来自策略定义，本次没有再查库。

## 10. 完成情况

- 代码实现完成。
- 针对性测试通过。
- 编译通过。
- 本次实现范围内没有阻断问题。真实库上的第一次执行仍待单独确认，那不属于这次的运行范围。
- 没有数据库变化，没有运行环境变化，没有创建真实账号，没有启动初始化任务。
