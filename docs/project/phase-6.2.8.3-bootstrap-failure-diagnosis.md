# Phase 6.2.8.3：验收账号初始化失败原因只读诊断

诊断日：2026-12-10。没有启动 `AcceptanceAccountApplication`，没有运行 Maven 初始化，没有修改代码、配置或数据库，没有执行写入语句。

结论：**上一次的完整异常无法恢复，因此不能确定单一根因。** 时间戳和源码顺序可以排除启动瞬间的几类失败。失败发生在控制台读入返回之后，并且没有成功提交的数据。

## 1. 完整异常

不能恢复。

已检查：

| 资料 | 结果 |
| --- | --- |
| `docs/project/phase-6.2.8-bootstrap-account-result.md` | 只有前缀「验收账号初始化未执行」，并写明换行后的文本没有保留 |
| `docs/project/phase-6.2.6-bootstrap-account-runbook.md` | 操作步骤，没有这次运行的异常 |
| `docs/project/phase-6.2.8.1-bootstrap-command-fix.md` | 只记录 Maven 属性修正，没有这次异常 |
| Cursor 终端记录 | 没有这次 Maven 输出 |
| `backend-java` 下的日志文件 | 没有 |
| 当时的控制台摘录文件 | 已经不在。摘录里实际留下的错误行只到「验收账号初」 |

没有异常类型、异常消息的后半段、cause 或 stack trace。

## 2. 日志为什么只剩这一句

`AcceptanceAccountRunner` 的两处 `catch` 都是：

```text
log.error("验收账号初始化未执行: {}", safeMessage(exception));
```

异常对象没有传给日志。cause 和 stack trace 不会被写出。`safeMessage` 在消息为空时改记类名；消息里含有 `password`、`jdbc:` 或 `$2` 时也只记类名。因此即使当时整行都被留下，也只有这段安全文本，不会有堆栈。

这次连这段安全文本的后半段都没有留下。不能从缺失的文本反推是哪一个分支。

## 3. 可以由证据排除的情况

应用于 16:10:05 记录 `Started AcceptanceAccountApplication`，16:14:38 才记录上述错误，Maven 退出码为 1。

`execute` 的顺序是：先检查 profile 和密码参数，再读控制台，读完后才调用 `initialize`。`System.console()` 为空时，`AcceptanceAccountConsole.require` 立刻抛出「控制台不可用，已停止」，不会等待。profile 不符或命令行带有密码参数也在读控制台之前失败。

这三类失败与约四分钟的间隔不符。它们被时间戳和源码顺序排除，不是因为看到了对应的异常文本。

「租户编码或登录名已存在」会记一条 info 并返回 0，不会走这次的 error，也不会让 Maven 以 1 退出。这条路径也被日志级别和退出码排除。

## 4. 调用链和仍可能的失败点

这些是源码顺序，不是这次运行已经命中的结论。

1. `AcceptanceAccountApplication.main` 设置 `WebApplicationType.NONE`，并追加 `bootstrap-account`。
2. Spring 创建数据源、事务管理器、`IdentityService`、`IdentityRepository`、`PasswordHasher` 和 `AcceptanceAccountRunner`。
3. `AcceptanceAccountRunner.run` 调用 `execute`。
4. 控制台读入租户编码、名称、登录名和两次口令。
5. `AcceptanceAccountInitializer.initialize` 在同一事务中检查库名和 `business_app`，再调用 `createTenant`、`createUser`、`assignRole`。
6. `createTenant` 插入租户，并插入该租户的 `tenant_admin`、`contract_manager`、`approver`。
7. `createUser` 和 `assignRole` 通过 `TenantContext` 调用 `set_config('app.tenant_id', ..., true)`。用户、角色和关联表上的强制行级安全依赖这个事务内设置。
8. 运行时异常会使这个事务回滚。`initialize` 的 `finally` 会清理 `TenantContext`。

控制台返回之后，源码上仍可能失败的位置包括：两次口令不一致或口令为空、数据库身份不是 `day119_accept` / `business_app`、连接或权限失败、插入时的约束或行级安全错误、新建结果和 `tenant_admin` 校验不一致。现有证据不能从中选出一个。

`Started` 说明上下文已经创建，所以上述 Bean 被注入了。它不能说明数据库语句已经执行。连接发生在 `initialize` 里的第一次查询；控制台失败时，这次进程可能还没有查询数据库。启动前另一次只读检查曾经连上 `business_app`，那不是这次失败进程自己的会话。

单元测试覆盖了上述分支的模拟行为。那些测试没有在 `day119_accept` 上执行这次失败，不能用来认定真实库上的根因。

## 5. 证据和推断

| 结论 | 依据 |
| --- | --- |
| 专用入口已启动，Maven 退出码为 1 | 当时保留的日志 |
| 完整异常、cause、stack trace 无法恢复 | 日志代码没有记录它们；摘录文件已丢失 |
| 不是启动瞬间的空控制台、错误 profile 或命令行密码参数 | 时间戳加上源码顺序。推断，不是异常文本 |
| 不是「账号已存在」的正常返回 | error 日志和退出码 1 |
| 没有成功提交的新租户、用户或角色 | 失败后的计数，以及本次只读复核 |
| Bean 已创建 | `Started`。不能推出 SQL 已执行 |
| 具体失败语句和异常类型 | 证据不足，不确定 |

## 6. 当前进程和数据

宿主机上没有 `java.exe`、`javaw.exe` 或 `mvn` 进程，因此没有残留的 `AcceptanceAccountApplication` 或这次 Maven 进程。

只读管理连接的角色是 `day119_admin`，库是 `day119_accept`：

| 检查 | 结果 |
| --- | --- |
| `phase62accept` 租户 | 0 |
| `phase62accept` 登录名 | 0 |
| 租户 / 用户 / 角色 / 用户角色关联 | 4 / 6 / 4 / 4 |
| `day119` | `active`，用户 2，`updated_at` 仍为 2026-12-07 02:01:07.468034+00 |
| `day120x` | `active`，用户 1，`updated_at` 仍为 2026-12-07 02:35:12.45455+00 |
| `day121` | `active`，用户 2，`updated_at` 仍为 2026-12-07 02:44:10.337502+00 |
| `day121x` | `active`，用户 1，`updated_at` 仍为 2026-12-07 02:44:10.374236+00 |

## 7. 最小修复建议

本次不修改代码。

下一次要安全地知道失败类型，日志应同时写出异常类名和现有的 `safeMessage`，并且仍然不要把原始异常对象交给日志框架，避免堆栈带出连接串或口令材料。只把现有这一行完整保存下来，也只能看到 `safeMessage`；按当前代码，cause 和 stack trace 下次也不会出现。

在没有这条完整安全日志之前，不应该再猜根因，也不应该重跑初始化。
