# Phase 6.2.8.5：验收账号初始化失败日志安全复核

复核日：2026-12-10。只读审查源码，并重新运行了 Mock 单元测试。没有修改代码，没有启动 `AcceptanceAccountApplication`，没有执行 `spring-boot:run`，没有连接 `day119_accept`。

这不是真实环境的验收结论。下面把源码判断、测试覆盖和未覆盖风险分开。

## 1. 源码已确认的安全性质

`AcceptanceAccountRunner.logFailure` 只调用 `log.error(String)`。全 `bootstrap` 包没有 `printStackTrace`，也没有把异常对象放进 `{}`。Runner 捕获 `RuntimeException` 后返回 1，`run` 再把这个返回值交给 `SpringApplication.exit` 和 `System.exit`。因此这条失败路径不会把原始异常交给 Spring 的未捕获异常日志。

脱敏在 `FailureDiagnostics.safeMessage`。有 cause、空白、超过 200 字符、控制字符、关键字、`://`、`@`、`=`、SQL 单词或 BCrypt 的 `$2a$` / `$2b$` / `$2y$` 时，整段消息换成「异常消息已省略」。类名仍然输出。关键字比较使用 `toLowerCase()`，所以这些英文单词的普通大小写变化会被省略。

阶段标记写在对应调用之前，不是根据消息推断：

| 阶段 | 源码位置 |
| --- | --- |
| `CONSOLE_INPUT` | `execute` 读控制台之前。Profile 和密码参数检查在它前面，失败时仍是 `UNKNOWN` |
| `DATABASE_CONNECTION` | `session.current()` 之前。随后的租户和登录名存在性查询也还停在这个标记上 |
| `TENANT_CREATION` | `createTenant` 之前 |
| `USER_CREATION` | `createUser` 之前 |
| `ROLE_ASSIGNMENT` | 查找 `tenant_admin`、`assignRole` 和角色校验之前 |
| `TRANSACTION` | `executeRequest` 进入 `initialize` 之前；重复账号返回前；创建成功返回前 |
| `UNKNOWN` | 初始值，以及 `initialize` 开头的参数校验 |

事务提交的分类来自标记位置，加上 Spring 事务拦截器先执行目标方法、返回后再提交的顺序。成功返回前最后一次标记是 `TRANSACTION`，而且方法返回后标记不会被改掉。提交时抛出的异常仍带着 `TRANSACTION`，不会变成 `UNKNOWN`，也不会留在 `TENANT_CREATION`、`USER_CREATION` 或 `ROLE_ASSIGNMENT`。事务在进入方法体之前就失败时，方法开头的 `UNKNOWN` 还没执行，标记保持调用前的 `TRANSACTION`。

创建成功、重复账号提前返回、`setRollbackOnly`、`TenantContext.clear` 和 `@Transactional` 的位置都还在。源码里没有重试循环。

## 2. 测试已验证的行为

`mvn -Dtest=AcceptanceAccountBootstrapTest test`：21 个测试，0 失败。只用 Mock，没有真实数据库。

测试断言到的内容：

- 空控制台失败日志含 `CONSOLE_INPUT`、完整类名和「控制台不可用，已停止」，返回 1，且不调用 `initialize`。
- 错误库身份的失败日志含 `DATABASE_CONNECTION` 和安全的连接说明，不记成功。
- `createUser` 抛出时日志阶段是 `USER_CREATION`，并且不会继续 `assignRole`。
- 含口令、Token、`jdbc:`、`$2a$` 和 cause 文本的异常，消息为「异常消息已省略」，日志事件没有 throwable。
- 普通消息「创建失败」会保留，并带有 `java.lang.IllegalStateException`。
- 成功日志仍是创建记录，重复账号仍是「未写入数据，未修改密码」，两者都返回 0。
- 既有事务测试仍验证：成功路径 `commit`，创建用户失败、分配角色失败、角色不只是 `tenant_admin`、重复账号，都是 `rollback` 且没有 `commit`。

本次测试输出里还出现过 `stage=UNKNOWN` 的 Profile 拒绝日志。那个测试本身没有断言阶段名，所以这只说明运行时打出了这一行，不是一条测试契约。

## 3. 尚未覆盖的风险

测试没有制造事务提交失败，因此「提交异常归类为 `TRANSACTION`」只有源码顺序，没有测试锁住。

业务异常抛出之后，如果回滚本身再抛异常，阶段仍停在 `USER_CREATION` 或 `ROLE_ASSIGNMENT`。源码没有把回滚失败改写成 `TRANSACTION`。测试没有覆盖这种二次异常。

`ROLE_ASSIGNMENT` 没有被日志断言覆盖。回滚测试只验证了 `rollback`。

脱敏是黑名单，不是允许名单。下列内容可以留在 200 字符以内的消息里，测试没有拦截：

- 关键字被零宽字符或空格拆开，例如 `pass word`。
- 使用 U+2028 这类不小于 `0x20` 的换行符。
- BCrypt 前缀的大写或其他版本，例如 `$2A$`、`$2x$`。检查是区分大小写的原文包含，不走 `toLowerCase()`。
- 不含 `select`、`insert`、`update`、`delete`、`union` 且不含 `=` 的 SQL 或参数文本。
- `toLowerCase()` 使用默认语言环境。含 `I` 的关键字在土耳其语环境下可能对不上英文黑名单。本次测试环境不是这个语言环境。
- 消息正文里写了 `Caused by:`，但异常对象的 `getCause()` 为空，且正文没有命中其他规则。

`application-bootstrap-account.yml` 没有限制 Hikari、PostgreSQL 驱动或 Spring 事务日志的级别。那些组件如果自己记录异常，不经过 `safeMessage`。Runner 这条失败日志盖不住它们。测试没有启动 Spring Boot，所以没有观察这些旁路。

## 4. 日志旁路

在本次新增的失败日志路径上，没有发现 `log.error(Throwable)`、带异常对象的 `{}` 或 `printStackTrace`。

没有被这条路径覆盖、测试也没有运行到的旁路是：驱动、连接池和 Spring 事务基础设施自己的日志。`Error` 以及其他非 `RuntimeException` 也不会进入 `logFailure`。

## 5. 本次执行边界

复核过程没有启动初始化程序，没有连接数据库，没有执行 SQL 或 Flyway，没有改代码、配置、权限或环境变量，没有动 Docker。
