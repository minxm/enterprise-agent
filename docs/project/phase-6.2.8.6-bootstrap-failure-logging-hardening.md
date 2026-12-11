# Phase 6.2.8.6：验收账号初始化失败日志默认安全化

日期：2026-12-11。只改了失败日志的输出方式，并用 Mock 单元测试验证。没有启动 `AcceptanceAccountApplication`，没有执行 `spring-boot:run`，没有连接 `day119_accept`，没有执行 SQL 或 Flyway，没有修改租户、用户、角色、数据库权限或 RLS，没有读取凭据文件，没有操作 Docker，没有提交 Git。

## 1. 修改文件及修改内容

- `backend-java/src/main/java/com/example/enterprise/bootstrap/FailureDiagnostics.java`
  - 失败行仍是 `验收账号初始化未执行`，后面保留 `stage`、`exception`、`message`。
  - `message` 固定为 `异常消息已省略`。
  - `safeMessage` 不再读取异常消息，也不再查看 cause。
  - 删除黑名单：关键字、长度、控制字符、`://`、`@`、`=`、SQL 单词和 BCrypt 前缀判断都已去掉。没有留下另一条可以输出原文的路径。
- `backend-java/src/test/java/com/example/enterprise/bootstrap/AcceptanceAccountBootstrapTest.java`
  - 原来断言“安全原文会保留”的用例改为断言原文不出现。
  - 新增一组消息省略断言，以及一次事务提交失败断言。

`AcceptanceAccountRunner.logFailure` 仍只调用 `log.error(String)`。租户创建、用户创建、角色分配、事务边界、控制台读密码、重复账号、退出码都没有改。

阶段标识仍是 `CONSOLE_INPUT`、`DATABASE_CONNECTION`、`TENANT_CREATION`、`USER_CREATION`、`ROLE_ASSIGNMENT`、`TRANSACTION`、`UNKNOWN`。标记写入位置没有变。

## 2. 新旧失败日志行为差异

旧行为按黑名单决定。没有 cause、长度不超过 200、也没有命中关键字时，异常消息原文会写进日志。例如「创建失败」和「控制台不可用，已停止」会保留。大小写变体、拆开的关键字、部分 BCrypt 前缀和部分 SQL 文本可以绕过。

新行为不再判断消息内容。任意 `RuntimeException` 都写成：

```text
验收账号初始化未执行 stage=<阶段> exception=<异常类全名> message=异常消息已省略
```

`exception` 来自 `exception.getClass().getName()`。日志调用不接收异常对象，因此 Runner 这条日志没有 cause，也没有 stack trace。

成功日志仍是「验收账号已创建」，重复账号仍是「租户编码或登录名已存在，未写入数据，未修改密码」。两条成功路径都返回 0。失败仍返回 1。

## 3. 单元测试执行结果

在 `backend-java` 执行：

```text
mvn -Dtest=AcceptanceAccountBootstrapTest test
```

结果：`Tests run: 23, Failures: 0, Errors: 0, Skipped: 0`，`BUILD SUCCESS`。测试使用 Mock，没有连接真实数据库、Redis 或 MinIO。

断言覆盖了这些失败消息，确认日志里都没有原文：

- 普通消息「创建失败」。
- `password=raw-secret`。
- `Bearer raw-token`。
- JDBC 连接串。
- `$2a$` BCrypt 文本。
- 带参数占位的 `select` 语句。
- 大小写变化、空格拆词、换行和 U+2028 混在同一条消息里，并带有 `$2A$`、`$2x$`。

同一组断言还确认：`stage` 和异常类全名仍在，`message=异常消息已省略`，日志事件的 throwable 为空，参数里没有 `Throwable`，文本里没有 `Caused by` 和 stack trace。成功创建和重复账号两条路径仍返回 0，文案不变。

测试输出里的失败行全部是 `message=异常消息已省略`。没有出现上述原文。

## 4. 日志旁路检查结果

`bootstrap` 包里只有 `AcceptanceAccountRunner` 写日志。失败路径是 `log.error(String)`。全 `backend-java/src/main` 没有 `printStackTrace`。`IdentityService`、`IdentityRepository`、`PasswordHasher` 没有日志调用。`IdentityExceptionHandler` 会记录 `exception.getMessage()`，但 `AcceptanceAccountApplication` 只扫描 bootstrap 包，并只导入上述三个身份类，这个 Web 异常处理器不在初始化路径上。

框架组件不经过 Runner 的省略逻辑。对照 Spring Boot 3.5.16 带入的字节码做了只读检查，没有改日志配置，也没有启动程序，所以下面是源码结论，不是一次真实启动的观察：

| 组件 | 版本 | 结论 |
| --- | --- | --- |
| HikariCP | 6.3.3 | 连接创建失败的常规记录是 DEBUG，内容是 `getMessage()`。连接池持续失败超过一分钟后，有一条 WARN，并把 `Throwable` 作为日志参数。SLF4J 会为此附上 stack trace。默认 INFO 能看到这条 WARN。 |
| PostgreSQL JDBC | 42.7.11 | 明文口令跟踪在 `FINEST`，文本是 `password=<not shown>`。MD5 摘要也在 `FINEST`。默认级别看不到。 |
| Spring 事务 | spring-tx 6.2.19 | 普通提交失败会把 `TransactionSystemException` 抛给调用方，不在该路径上记录 Throwable。回滚再失败并覆盖原异常时，`TransactionAspectSupport` 和 `AbstractPlatformTransactionManager` 会 `Log.error(消息, Throwable)`。默认 INFO 能看到 ERROR。 |
| JdbcTemplate | spring-jdbc 6.2.19 | 抽查到的 SQL 语句日志是 DEBUG。 |

`application.yml` 和 `application-bootstrap-account.yml` 都没有单独压低 `com.zaxxer.hikari`、`org.postgresql` 或 `org.springframework.transaction`。本阶段按要求没有修改公共日志配置。

因此：Runner 自己的失败行不再有绕过空间。连接池在持续失败约一分钟后的 WARN，以及 Spring 在“回滚异常覆盖原异常”时的 ERROR，仍可能独立打出驱动异常消息和 stack trace。驱动口令跟踪默认关闭。

## 5. 事务提交失败测试是否覆盖

已覆盖一次 JDBC `commit` 抛出 `SQLException` 的路径。测试使用真实的 Spring 事务代理和 `DataSourceTransactionManager`，连接是 Mock，不是真实数据库。

实际日志是：

```text
验收账号初始化未执行 stage=TRANSACTION exception=org.springframework.transaction.TransactionSystemException message=异常消息已省略
```

测试断言了 `TRANSACTION`、上述异常类、固定省略文案，以及驱动消息 `commit-secret-marker` 不出现。这次运行的控制台里没有 Spring 事务组件另外打出的 ERROR。

没有覆盖的是：业务异常抛出后，回滚本身再抛异常。那种二次失败仍会停在抛出前的阶段，例如 `USER_CREATION` 或 `ROLE_ASSIGNMENT`，并且可能走到上一节的 Spring ERROR 旁路。

## 6. 执行边界

确认没有启动初始化程序，没有连接数据库，没有执行 SQL 或 Flyway，没有创建、修改或删除租户、用户、角色，没有修改数据库权限或 RLS，没有读取凭据文件，没有操作 Docker，没有做 Git commit 或 push。
