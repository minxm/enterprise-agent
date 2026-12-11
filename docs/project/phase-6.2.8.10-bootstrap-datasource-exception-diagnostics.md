# Phase 6.2.8.10：只记录 DataSource 创建失败的异常类名

日期：2026-12-11。只给 `dataSource` 工厂方法加了临时诊断。没有启动 `AcceptanceAccountApplication`，没有执行真实账号初始化，没有连接数据库，没有读取凭据文件或环境变量中的秘密，没有修改 SQL 初始化自动配置、Hikari 参数、事务或账号业务逻辑，没有提交 Git。

真实异常类型仍未取得。这次只让下一次本机启动有机会打出类名。

## 1. 为什么可以沿用现有日志

Phase 6.2.8.6 已确认：`AcceptanceAccountRunner` 的失败日志是 `log.error(String)`，不把异常对象交给日志框架，因此这条日志没有 message、cause 和 stack trace。

这次诊断使用同一个调用形式：`log.error(String)`。字符串只拼接 `getClass().getName()`。不调用 `getMessage()`、`toString()`，也不把 `Throwable` 传给 logger。现有日志体系能够满足安全要求，所以没有改日志配置，也没有扩大到其他组件。

`FailureDiagnostics` 仍只服务初始化 Runner，并且仍然不读取 cause。DataSource 失败发生在上下文刷新期间，Runner 的失败行还不会执行。因此类名诊断写在工厂方法里，而不是写进 Runner。

## 2. 改动位置

`backend-java/src/main/java/com/example/enterprise/bootstrap/BootstrapAccountDataSourceConfig.java`

- `dataSource` 工厂方法用 `try/catch (RuntimeException)` 包住原有方法体。
- 捕获后调用 `reportDataSourceFailure`。该方法只记录一行，然后返回原异常；工厂方法再 `throw` 同一个对象。
- 异常类型、堆栈和后续传播保持原样。异常不会被吞掉，也不会被换成另一种异常。
- `requireTarget`、空白密码检查、Hikari 的 URL、用户名、密码、池参数和 `connectionInitSql` 都没有改。
- Bean 条件、事务管理器和 `databaseSession` 没有改。
- 没有排除 `SqlInitializationAutoConfiguration`。

诊断行格式：

```text
验收数据源创建失败 exception=<异常类全名> cause=<直接原因类全名> cause=<下一层类全名>
```

没有 cause 时不写 `cause=`。cause 链按 `getCause()` 逐层追加。同一个异常对象再次出现时停止，避免循环引用。

这行覆盖的是工厂方法体内抛出的 `RuntimeException`，包括 `requireTarget`、空白密码和 `new HikariDataSource(config)`。`@Value` 占位符解析发生在进入方法之前，不在这个 `try` 里。Phase 6.2.8.9 已说明，那种失败的 Spring 文案与本次看到的 `Unexpected exception during bean creation` 不一致。

## 3. 测试结果

在 `backend-java` 执行：

```text
mvn -Dtest=AcceptanceAccountBootstrapTest test
```

结果：`Tests run: 24, Failures: 0, Errors: 0, Skipped: 0`，`BUILD SUCCESS`。没有连接数据库，没有执行 SQL。

新增 `dataSourceFailureDiagnosticPrintsClassNamesOnlyAndRethrows`，覆盖：

| 场景 | 结果 |
| --- | --- |
| 普通 `RuntimeException` | 只输出 `exception=java.lang.RuntimeException`，原对象继续抛出 |
| 两层 cause：`RuntimeException` → `IllegalStateException` → `SQLException` | 三个类全名按顺序出现，原对象继续抛出 |
| message 中含模拟口令和 JDBC URL | 诊断行不含这两段文本，也不含 `jdbc:` |
| 工厂方法在进入 Hikari 之前抛出的 `IllegalStateException` | 同一条诊断路径记录 `exception=java.lang.IllegalStateException`，原异常继续抛出 |

三条诊断行的 throwable 均为空，文本里没有 `Caused by`。测试进程实际打出的三行是：

```text
验收数据源创建失败 exception=java.lang.RuntimeException
验收数据源创建失败 exception=java.lang.RuntimeException cause=java.lang.IllegalStateException cause=java.sql.SQLException
验收数据源创建失败 exception=java.lang.IllegalStateException
```

工厂方法那次使用的用户名不是 `business_app`，在 `requireTarget` 处返回，没有创建连接池。

## 4. 日志安全边界

本诊断行本身只含固定前缀和类全名。

Phase 6.2.8.6 记录的框架旁路仍然存在，这次没有改：HikariCP 在连接持续失败约一分钟后的 WARN 仍可能附带异常对象；Spring 在回滚异常覆盖原异常时仍可能记录 Throwable。那些行不由本次诊断产生。若下一次启动除了「验收数据源创建失败」之外还有框架堆栈，不要把那些堆栈或异常消息发到聊天。

## 5. 原定诊断启动

下面是核查之前写给操作者的启动方式。核查结果见第 6 节，不要把第 5 节当成已经拿到异常类名。

由操作者在自己打开的 PowerShell 中做一次，工作目录 `D:\enterprise-agent\backend-java`：

```powershell
mvn -DskipTests spring-boot:run "-Dspring-boot.run.main-class=com.example.enterprise.bootstrap.AcceptanceAccountApplication"
```

仍只使用 `bootstrap-account`。连接口令只在本机控制台输入，不要写入参数、脚本或聊天。启动后若上下文仍然失败，只保留以 `验收数据源创建失败` 开头的那一行；该行应当只有异常类全名。不要复制其他异常消息、堆栈、URL 或口令。

若程序走到账号口令提示，说明 DataSource 已经创建成功。不要输入验收账号口令，结束进程。这次只取得异常类型，不创建账号，也不做修复。

拿到类名后再决定是否修改工厂方法或配置。

## 6. 本次启动日志核查

核查时间：2026-12-11 16:07 之后。没有重新启动 Java 或 Maven，没有连接数据库或 Redis，没有执行 SQL，没有读取秘密文件。

### 6.1 本次启动日志是否成功取得

没有取得。本次启动的控制台输出不在可访问的终端记录里。

对照过的终端都不是这次运行：

- 本会话终端只有 2026-12-11 14:01 结束的等待记录，内容是 Phase 6.2.8.8 的 `console-probe=NO_CONSOLE`，发生在诊断代码写入之前。
- Cursor 工程终端是 2026-12-09 和 2026-12-10 的 Java/Maven 查找、测试编译和镜像构建，没有 `spring-boot:run` 输出。

`backend-java\target`、临时目录里，15:39 之后没有可读取的 `.log`、`.txt`、`.out` 或 `.err` 启动日志。固定标记 `验收数据源创建失败` 在这些位置没有出现。报告正文第 3 节里的三行是 15:35 单元测试输出，不是这次启动。

### 6.2 是否找到诊断行

没有找到。状态是「无法访问本次终端输出」，因此也不能把「没有诊断行」写成这次进程已经跑过工厂方法却没打印。

15:40:09 的编译产物里，`BootstrapAccountDataSourceConfig.class` 含有 `验收数据源创建失败` 和 `reportDataSourceFailure`。同一分钟 Maven 更新了 main 编译和 test-compile 状态，surefire 报告仍停在 15:35:11。Spring Boot Maven Plugin 3.5.16 的 `RunMojo` 带有 `@Execute(phase = TEST_COMPILE)`，所以上述时间与一次 `spring-boot:run` 先编译、再启动相符，但不能证明入口就是 `AcceptanceAccountApplication`，也不能证明诊断行已经打出。核查时没有残留的 `java` 或 `mvn` 进程。

### 6.3 异常类名及 cause 链

没有。缺少这次启动控制台里那一行 `验收数据源创建失败`。不能从 Spring 的 `Unexpected exception during bean creation` 反推类名。

### 6.4 缺少的证据

缺少本次 PowerShell 滚动输出，或一份只含该诊断行的记录。有了它才能区分：

- 工厂方法已经执行并打出类名；
- 进程在进入 `dataSource` 方法体之前失败，`try` 没有执行；
- 实际入口不是 `AcceptanceAccountApplication`，或运行的 class 文件不是 15:40 这份。

不能靠再次启动来补这三项。

### 6.5 是否有账号初始化或数据库写入的证据

没有发现。可访问输出里没有「验收账号已创建」，也没有正在运行的初始化进程。操作者描述的仍是之前的启动错误；该错误发生在上下文刷新，早于 `AcceptanceAccountRunner`。本次没有查询数据库，所以不能用数据库计数代替上述结论。

### 6.6 下一步最小动作

不要重新执行初始化命令，不要改代码。若刚才那个 PowerShell 窗口还在，只复制以 `验收数据源创建失败` 开头的那一行。不要复制异常消息、堆栈、URL 或口令。窗口若已经关闭，证据就停在这里，等确认后再决定是否允许另一次启动。
