# Phase 6.2.8.9：验收账号 DataSource 创建失败的只读根因

诊断日：2026-12-11。只读源码、配置和本机已下载的 Spring Boot 3.5.16 / Spring Framework 6.2.19 / HikariCP 6.3.3 字节码。没有启动 `AcceptanceAccountApplication`，没有重新执行 Maven，没有连接数据库，没有读取 `deploy/stack.env`、`.env` 或其他凭据文件，没有修改代码或配置。

结论先写在这里：`dataSourceScriptDatabaseInitializer` 出现在依赖链上是已确认的自动配置行为，不是这次失败的抛出点。`dataSource` 的可见文案 `Unexpected exception during bean creation` 是 Spring 对工厂方法异常的外层包装。工厂方法里真正抛出的异常类没有进入本次证据，不能把某一行 `IllegalStateException`、占位符解析失败或 Hikari 连接失败写成根因。

## 1. 已确认事实

操作者在 Windows PowerShell 中执行了已批准命令。操作者确认：Java 25.0.3，Maven 3.9.11，`System.console()` 探测为 `CONSOLE_AVAILABLE`，专用入口已启动，`bootstrap-account` Profile 已激活，失败发生在 `ApplicationContext` 初始化。本次诊断没有拿到那次运行的完整堆栈。

`pom.xml` 的父工程是 Spring Boot `3.5.16`。该版本管理的 Spring Framework 是 `6.2.19`，HikariCP 是 `6.3.3`。

`AcceptanceAccountApplication` 的扫描范围只有它所在的 `bootstrap` 包，另外 `@Import` 了 `IdentityService`、`IdentityRepository`、`PasswordHasher`。`AuthorizationDataSourceConfig` 在 `internal.auth` 包，不在这次扫描里，也不会成为第二个 `DataSource`。

专用入口排除了 `DataSourceAutoConfiguration`、`DataSourceTransactionManagerAutoConfiguration`、`FlywayAutoConfiguration`，以及 Redis 和 Security 的若干自动配置。`application.yml` 同样排除了前三个 JDBC/Flyway 自动配置。两处都没有排除 `SqlInitializationAutoConfiguration`。`application.yml` 和 `application-bootstrap-account.yml` 都没有 `spring.sql.init`。`backend-java` 下没有 `schema.sql` 或 `data.sql`。

`BootstrapAccountDataSourceConfig` 与 `AcceptanceAccountInitializer` 使用同一个 Profile 表达式：`bootstrap-account & !dev & !prod & !migrate`。操作者已确认该 Profile 激活，因此这个配置类里的 `dataSource` 定义会注册。

`application-bootstrap-account.yml` 把 URL 绑到 `enterprise.bootstrap.datasource.url`，值是 `jdbc:postgresql://${POSTGRES_HOST}:${POSTGRES_PORT}/${POSTGRES_DB}`；用户名固定为 `business_app`；密码绑到 `${BUSINESS_APP_PASSWORD}`。工厂方法没有 `driverClassName`。本次没有读取这三个环境变量的实际值。

Phase 6.2.8.8 的报告记录的是另一次尝试：本会话拉起的窗口里 `System.console()` 为 `NO_CONSOLE`，Maven 没有运行。那次不能用来解释本次 DataSource 失败。Phase 6.2.3 至 6.2.8.8 的报告没有出现 `SqlInitialization` 或 `dataSourceScriptDatabaseInitializer`。`AcceptanceAccountBootstrapTest` 用模拟 `DataSource`，并检查 Flyway 被排除；它不启动 `AcceptanceAccountApplication`，也不覆盖这次上下文刷新失败。

## 2. dataSource Bean 的完整创建链

上下文刷新创建 `AcceptanceAccountRunner` 时需要 `AcceptanceAccountInitializer`。初始化器构造器需要三个 Bean：

1. `DatabaseSession`，由 `BootstrapAccountDataSourceConfig.databaseSession` 创建，参数是 `JdbcTemplate`。
2. `IdentityRepository`，构造器参数也是 `JdbcTemplate`。
3. `IdentityService`。

`jdbcTemplate` 的工厂方法参数是 `DataSource`。`JdbcTemplate` 实现 `JdbcOperations`。Spring Boot 的 `SpringJdbcDependsOnDatabaseInitializationDetector` 把 `JdbcClient`、`JdbcOperations`、`NamedParameterJdbcOperations` 登记为依赖数据库初始化。`SqlInitializationAutoConfiguration` 导入的 `DatabaseInitializationDependencyConfigurer` 因此让 `jdbcTemplate` depends-on `dataSourceScriptDatabaseInitializer`。

`dataSourceScriptDatabaseInitializer` 的工厂方法签名是 `(DataSource, SqlInitializationProperties)`。创建它之前必须先创建唯一的 `dataSource`。操作者看到的链是：

`AcceptanceAccountInitializer` → `databaseSession` → `dataSourceScriptDatabaseInitializer` → `dataSource`

中间的 `jdbcTemplate` 没有出现在这段链名里，是因为它在等待 depends-on 的初始化器，而初始化器又在等待 `dataSource`。`transactionManager` 也依赖同一个 `DataSource`，但操作者给出的链停在先失败的那条路径上。

这个初始化器 Bean 被创建，同时说明 `ConditionalOnSingleCandidate(DataSource)` 成立：当时只有一个 `DataSource` Bean 定义。不存在多个 `DataSource` 候选导致条件冲突。`DataSourceAutoConfiguration` 已被排除，不会再造一个池。

`SqlInitializationAutoConfiguration` 生效的条件也已从字节码确认：

- `@AutoConfiguration`，并 `@Import` `DatabaseInitializationDependencyConfigurer`、`R2dbcInitializationConfiguration`、`DataSourceInitializationConfiguration`。
- `@ConditionalOnBooleanProperty(name = "spring.sql.init.enabled", matchIfMissing = true)`。项目没有关闭它。
- 模式条件是 `NoneNestedConditions`，只在模式为 `NEVER` 时不匹配。`SqlInitializationProperties` 构造器把模式设为 `EMBEDDED`。`EMBEDDED` 不是 `NEVER`，所以自动配置匹配。
- `DataSourceInitializationConfiguration.dataSourceScriptDatabaseInitializer` 还有 `@ConditionalOnMissingBean` 和 `@ConditionalOnClass`。项目没有自定义同名初始化器。

默认脚本位置由 `SettingsCreator` 生成，形式是 `optional:classpath*:schema.sql`、`optional:classpath*:schema-${platform}.sql`，以及对应的 `data.sql`。文件缺失不会因为“找不到脚本”而失败。`AbstractScriptDatabaseInitializer.afterPropertiesSet()` 才会调用 `initializeDatabase()`。模式不是 `ALWAYS` 时，还要 `DataSourceScriptDatabaseInitializer.isEmbeddedDatabase()` 返回真才继续。该方法调用 `EmbeddedDatabaseConnection.isEmbedded(DataSource)`。这些步骤都在初始化器工厂方法拿到已创建的 `DataSource` 之后。本次 `dataSource` 没有创建成功，脚本初始化没有开始。

## 3. 具体失败位置及源码行号

已确认的包装位置在 Spring Framework `6.2.19` 的 `AbstractAutowireCapableBeanFactory.createBean`。`doCreateBean` 的异常表把 `BeanCreationException` 原样再抛出；其他 `Throwable` 进入另一条路径，用固定文案 `Unexpected exception during bean creation` 构造新的 `BeanCreationException`，并通过 `initCause` 保存原异常。

`BeanCreationException` 的四参数构造器把原因交给 `initCause`。`NestedRuntimeException` 在 6.2.19 中没有覆盖 `getMessage()`，所以只打印 `getMessage()` 时看不到 `Caused by`。这解释了为什么当前可见文本停在这句固定文案，同时不能说明原因异常不存在。

工厂方法抛出的受检包装也已确认。`SimpleInstantiationStrategy` 捕获 `InvocationTargetException` 后，取出 `getTargetException()`，创建 `BeanInstantiationException`。它的消息会带上目标异常的 `getMessage()`，原因链是目标异常本身。`BeanInstantiationException` 的父类是 `FatalBeanException`，不是 `BeanCreationException`，因此会落到上面的 `Unexpected exception during bean creation` 分支。

项目侧对应的工厂方法是 `BootstrapAccountDataSourceConfig.dataSource`，行 20–38：

- 行 21–23：`@Value` 注入 URL、用户名、密码。占位符若在这里失败，Spring 抛出的是 `UnsatisfiedDependencyException`。它继承 `BeanCreationException`，`createBean` 会原样再抛，详情不会是 `Unexpected exception during bean creation`。因此，在操作者引用的就是这句固定文案的前提下，未解析的 `POSTGRES_HOST`、`POSTGRES_PORT`、`POSTGRES_DB` 或 `BUSINESS_APP_PASSWORD` 与本次可见文案不一致。
- 行 24：`requireTarget`，定义在行 64–71，数据库名解析在行 73–94。用户名不是 `business_app`、库名不是 `day119_accept`、URL 含 `password=` 或 `user=`、不是 PostgreSQL，或缺少库名时，抛 `IllegalStateException`。
- 行 25–26：密码为 null 或空白时抛 `IllegalStateException`，消息是 `基础设施配置不完整: enterprise.bootstrap.datasource.password`。
- 行 28–38：组装 `HikariConfig` 并执行 `new HikariDataSource(config)`。HikariCP 6.3.3 的该构造器先调用 `HikariConfig.validate()`，再创建池。`HikariPool.checkFailFast` 在 `initializationFailTimeout < 0` 时立即返回。行 36 把该值设为 `-1`，所以“数据库拒绝连接”不会在这个构造器里因 fail-fast 失败。`minimumIdle` 为 0，构造期间也不会为了补齐空闲连接去连库。`connectionInitSql` 只在之后真正建连时执行。

行 24–38 的任一非 `BeanCreationException` 都能产生操作者看到的外层文案。字节码没有指出这次是其中哪一个。

## 4. 能确认的根因与证据缺口

能确认的有两部分。

第一，`dataSourceScriptDatabaseInitializer` 被创建，是因为专用入口没有排除 SQL 初始化自动配置，`spring.sql.init.enabled` 默认开启，默认模式 `EMBEDDED` 不是 `NEVER`，并且只有一个 `DataSource` 定义。`JdbcTemplate` 因实现 `JdbcOperations` 被自动配置标成依赖这个初始化器。它出现在链上不表示 `schema.sql` 或 `data.sql` 已经执行。本次在 `dataSource` 创建阶段就失败了，初始化器的 `afterPropertiesSet()` 还没有运行。

第二，`dataSource` 创建失败的可见文案是 `createBean` 对非 `BeanCreationException` 的包装。与该文案相符的项目位置是 `dataSource` 工厂方法行 24–38，异常随后被包成 `BeanInstantiationException`，再被包成这句固定文案。

不能确认的是工厂方法实际抛出的异常类和语句。本次没有那次运行的 `Caused by`、异常类名或堆栈。下列项因此都不能写成根因：

- 行 25–26 的空密码。
- 行 64–94 的 URL 或用户名校验。
- `HikariConfig.validate()` 的配置错误。
- 驱动类加载失败。
- 数据库拒绝登录、库不存在，或 `SET search_path` 失败。Hikari 的 fail-fast 已被 `-1` 关掉，这类错误不会在当前构造路径上中断 Bean 创建。
- `schema.sql` / `data.sql` 执行失败。脚本文件不存在，而且初始化器还没有执行到脚本。
- 多个 `DataSource` 或 `DataSourceAutoConfiguration` 重复建池。初始化器的单一候选条件已经成立，授权数据源不在扫描范围内。

待补充证据：同一次失败的完整原因链，至少每个 `Caused by` 的异常类全名。不要附带异常消息。`BeanInstantiationException` 的消息会引用目标异常的 `getMessage()`，其中可能含有地址或口令。

## 5. 最小修复建议

先不要改代码。在原因类名出现之前，没有可以落地的最小修复。

不要为了去掉链上的初始化器而排除 `SqlInitializationAutoConfiguration`，并把它当作本次失败的修复。排除它只会让 `jdbcTemplate` 不再 depends-on 那个初始化器；`databaseSession`、`jdbcTemplate` 和 `transactionManager` 仍然要创建同一个 `dataSource`。工厂方法若仍抛异常，上下文仍会失败。

也不要先改 `requireTarget`、Hikari 超时、Profile 或 YAML 占位符。这些改动会改变另一条尚未被证据指向的路径。

原因类名补充之后，修复应只针对该类名对应的那一处：配置校验失败就修正启动该进程时的地址、库名或用户名；空密码就修正该进程的密码来源；Hikari `validate()` 失败就修正它报告的配置项。在此之前不实施。

## 6. 修复是否涉及数据库、迁移、权限或业务逻辑

按目前证据，不涉及。失败发生在 `DataSource` Bean 创建，业务事务、`AcceptanceAccountInitializer.initialize` 和账号写入都还没有开始。SQL 初始化也没有开始。

后续若证据仍落在工厂方法的配置校验或 Hikari 配置校验，修复只涉及专用入口的配置或自动配置排除，不涉及数据库、迁移、权限、RLS 或账号业务逻辑。只有补充证据证明失败发生在建连之后，才需要重新判断是否要检查数据库。本次不能做这个判断。

## 7. 下一步如何验证

本次不执行验证。

由操作者在自己的、`System.console()` 非空的 PowerShell 中，从 `backend-java` 重新执行已批准命令。不要把口令放进参数、脚本或聊天。上下文若在刷新阶段失败，程序不会进入账号口令提示。

从完整输出中只记录每一层 `Caused by` 的异常类全名，以及最内层异常对应的项目源码行或 Hikari/驱动类名。不要复制异常消息、JDBC URL、用户名以外的连接信息、口令或 SQL。拿到类名后才能决定是否修改工厂方法、配置或自动配置排除。验证时不要连接后手工执行 SQL，不要改库，不要重试账号创建。
