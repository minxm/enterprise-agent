# Phase 6.2.7：验收账号初始化前最终只读核验

核验日：2026-12-09。没有启动 `AcceptanceAccountApplication`，没有写数据库，没有读取口令或 `deploy/stack.env`。

结论：允许操作者按 `phase-6.2.6-bootstrap-account-runbook.md` 进入人工初始化。本核验不代替操作者执行。真实控制台是否可用仍无法验证，不能据此认为控制台已经可用。

## 逐项结果

| 项 | 标记 | 依据 |
| --- | --- | --- |
| 1. 手册与代码一致 | 已通过 | 手册中的 main、`WebApplicationType.NONE`、只追加 `bootstrap-account`、显式 Maven main、拒绝 `dev`/`prod`/`migrate` 的参数和环境变量、`127.0.0.1:55721`、默认 `phase62accept`、控制台提示和失败即停，与当前源码一致。手册已写明 Maven 控制台尚未验证 |
| 2. 专用 main | 已通过 | `AcceptanceAccountApplication.main` 就是 `com.example.enterprise.bootstrap.AcceptanceAccountApplication`。`pom.xml` 未指定另一个 start-class |
| 3. 不启动 Web、不监听 HTTP | 已通过（源码）；运行时端口无法验证 | `main` 在 `run` 之前执行 `setWebApplicationType(NONE)`，扫描范围不含 Web 控制器。按该入口不会启动嵌入式 HTTP 服务。本次没有启动进程，因此没有观察它是否监听端口 |
| 4. 不启动 `EnterpriseApplication` | 已通过 | 专用 `main` 不调用业务 `main`。业务 `main` 只在自己的类里。手册要求的 Maven 参数指向专用类。不要改运行中的 `day119accept-java-1` |
| 5. 不激活 `dev`、`prod`、`migrate` | 已通过（手册中的启动方式） | `main` 发现命令行 `--spring.profiles.active` 或环境变量 `SPRING_PROFILES_ACTIVE` 里有其他 profile 就以状态 2 退出。随后只 `setAdditionalProfiles("bootstrap-account")`。Runner 再次要求激活 profile 恰好是这一个，这项在读口令之前。操作者自己的窗口里变量是否已清空，无法代为验证。不要另加 `-Dspring.profiles.active` |
| 6. 不读取 `stack.env` 或其他口令文件 | 已通过 | `bootstrap` 包和 `application-bootstrap-account.yml` 没有读取 `stack.env` 或 `.env`。连接口令只来自进程环境变量 `BUSINESS_APP_PASSWORD`。本次没有读取该变量 |
| 7. 不执行 Flyway | 已通过（源码）；启动日志无法验证 | 专用入口排除 `FlywayAutoConfiguration`，组件扫描不到 `DevInfrastructureConfig` 和 `BusinessSchemaMigration`。没有启动，所以没有迁移日志 |
| 8. `phase62accept` 是否已存在 | 已通过 | 只读查询，见下文。租户编码 0 行 |
| 9. 重复执行、回滚和异常 | 已通过（源码和既有 Mock 测试） | 见下文。真实库回滚本次没有执行 |
| 10. 口令只从真实控制台输入 | 代码路径已通过；真实控制台无法验证 | 见下文 |

## 数据库只读结果

连接的是 `day119accept-postgres-1` 里的 `day119_accept`。`current_database()` 返回 `day119_accept`。宿主机映射仍是 `127.0.0.1:55721`。查询只做 `count(*)`，没有读取口令或 Hash。这次使用的是该实例的本地管理连接，因此登录名计数不受 `business_app` 行级安全过滤。

| 检查 | 结果 |
| --- | --- |
| `business.tenant.code = phase62accept` | 0 |
| `business.app_user.login_name = phase62accept` | 0 |

租户编码尚未占用。全库也没有这个登录名。初始化程序自己的登录名预检查仍然受行级安全限制，看不到其他租户；本次管理连接的计数只说明现在没有同名登录。

## 重复执行、回滚和异常

已由源码确认：

- 库名不是 `day119_accept`、角色不是 `business_app` 或连接是超级用户时，在 `createTenant` 之前抛错。
- 租户编码或当前可见的登录名已存在时，在 `createTenant` 之前返回，日志是「未写入数据，未修改密码」，退出码 0。不删除、不覆盖。
- `initialize` 与 `createTenant`、`createUser`、`assignRole` 同为 `REQUIRED`，使用该 profile 上的 `DataSourceTransactionManager`。创建用户或分配角色抛出运行时异常时，外层事务回滚。`IdentityException` 不携带驱动异常，固定消息不含口令或 Hash。
- `finally` 调用 `TenantContext.clear()`。Runner 没有重试循环。
- 既有 17 个测试用 Mock 验证了上述分支。没有在 `day119_accept` 上制造失败来观察回滚。

## 口令

已由源码确认：账号口令只通过 `System.console().readPassword()` 读取两次。控制台为空时打印「控制台不可用，已停止」，此时尚未写库。命令行口令参数和位置参数会被拒绝。成功日志只有租户编码、登录名、用户 ID 和 `role=tenant_admin`。异常消息含 `password`、`jdbc:` 或 `$2` 时只记录异常类名。

真实控制台是否可用仍无法验证。静态检查不能说明 Maven 分叉进程在本机 PowerShell 里能够拿到 `System.console()`。若启动后出现「控制台不可用，已停止」，操作者应停止，不得改用参数、环境变量或文件传入账号口令。

## 结论

允许操作者进入人工初始化阶段。条件仍是手册中的启动方式：专用 main、`127.0.0.1:55721`、`day119_accept`、`business_app`，默认租户编码和登录名 `phase62accept`，口令只在本机控制台输入。

本次没有执行初始化。
