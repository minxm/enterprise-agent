# Phase 6.2.8.4：验收账号初始化失败日志增强

实施日：2026-12-10。没有启动 `AcceptanceAccountApplication`，没有执行 `spring-boot:run`，没有连接 `day119_accept`，没有修改数据库或凭据。

## 1. 修改的文件

- `backend-java/src/main/java/com/example/enterprise/bootstrap/FailureDiagnostics.java`：新增。负责阶段标记、消息脱敏和失败日志文本。
- `backend-java/src/main/java/com/example/enterprise/bootstrap/AcceptanceAccountRunner.java`：失败时改为记录这条诊断文本。
- `backend-java/src/main/java/com/example/enterprise/bootstrap/AcceptanceAccountInitializer.java`：只在现有调用点写入阶段标记。创建顺序、事务和返回值没有改。
- `backend-java/src/test/java/com/example/enterprise/bootstrap/AcceptanceAccountBootstrapTest.java`：补充并调整 Mock 测试。

没有修改手册中的启动命令，也没有重跑初始化。

## 2. 原来的捕获方式

两处 `catch` 都只写：

```text
验收账号初始化未执行: {safeMessage}
```

异常对象没有交给日志，所以没有类的全名、cause 和 stack trace。`safeMessage` 在消息含有 `password`、`jdbc:` 或 `$2` 时改成异常的简单类名，其他消息原样输出。失败仍然返回 1。

## 3. 新增的诊断字段

失败日志现在是一行：

```text
验收账号初始化未执行 stage=<阶段> exception=<完整类名> message=<安全消息>
```

阶段由抛出点之前的代码设置，不根据消息猜测：

| 阶段 | 设置位置 |
| --- | --- |
| `CONSOLE_INPUT` | 读取控制台之前 |
| `DATABASE_CONNECTION` | 检查 `current_database()` / `current_user` 之前 |
| `TENANT_CREATION` | 调用 `createTenant` 之前 |
| `USER_CREATION` | 调用 `createUser` 之前 |
| `ROLE_ASSIGNMENT` | 查找并分配 `tenant_admin` 之前 |
| `TRANSACTION` | 调用事务方法之前；方法正常返回、即将由事务代理结束之前 |
| `UNKNOWN` | 上述位置之前的参数或 Profile 校验 |

前缀仍是「验收账号初始化未执行」。失败仍返回 1。重复租户或登录名仍返回 0，并保留「未写入数据，未修改密码」。成功日志不变。

## 4. 敏感信息

日志调用只传入已经拼好的字符串，不传入异常对象，因此没有 `printStackTrace`、stack trace 或 cause 链。

整段消息在下列任一情况改为固定文本「异常消息已省略」，不做局部打码：

- 存在 cause。Spring 一类异常的 `getMessage()` 会把 cause 拼进消息。
- 空白、超过 200 个字符，或含有控制字符。
- 含有 `password`、`passwd`、`pwd`、`secret`、`token`、`api key`、`jdbc`、`bearer`、`authorization`、`credential`、BCrypt 前缀、`://`、`@`、`=`、`nested exception`。
- 含有独立的 SQL 关键字 `select`、`insert`、`update`、`delete`、`union`。

项目自己的短消息，例如「控制台不可用，已停止」和「当前连接是 …」，不命中这些规则时原样保留。

## 5. 测试

`mvn -Dtest=AcceptanceAccountBootstrapTest test`：21 个测试，0 失败，0 错误，0 跳过。测试使用 Mock，没有连接 PostgreSQL、Redis 或 MinIO。

覆盖了：失败日志含完整类名；安全消息保留；口令、Token、JDBC 凭据和 cause 文本不出现；不安全消息使用「异常消息已省略」；日志事件没有 throwable；失败返回 1；成功创建和重复账号仍返回 0。

## 6. 未做的事

没有启动初始化程序，没有连接数据库，没有修改租户、用户、角色或数据。上一次初始化失败的根因仍然未知；这次只保证下一次失败能留下类名、阶段和安全消息。
