# Phase 6.2.8.8：执行真实验收账号初始化

执行日：2026-12-11。执行前环境满足只读条件。随后在本会话拉起的窗口里，Java 的 `System.console()` 为空。按停止规则，没有启动 `AcceptanceAccountApplication`，没有改用其它输入方式，没有重试初始化。

结论：**B. 初始化失败，未创建账号。** 这里的失败是启动前控制台不可用，不是事务中途失败。数据库没有新增租户或用户。

## 1. 执行前检查

PostgreSQL、Redis、MinIO、Java、Python、前端均为运行中且 healthy。宿主机没有 `java`、`javaw` 或 `mvn` 进程。

只读管理连接是容器内的 `day119_admin`，库是 `day119_accept`：

| 检查 | 结果 |
| --- | --- |
| 数据库 | `day119_accept` |
| `business_app` | 存在，可以登录，不是超级用户 |
| `phase62accept` 租户 | 0 |
| `phase62accept` 登录名 | 0 |
| 原有四个租户 | `day119`、`day120x`、`day121`、`day121x` 的状态、用户数和 `updated_at` 与 2026-12-10 的记录一致 |

入口仍是 `com.example.enterprise.bootstrap.AcceptanceAccountApplication`。已批准命令不使用业务 `main`。

## 2. 初始化程序是否启动

没有启动。

本会话先打开一个本机 PowerShell 窗口，准备在其中执行：

```powershell
mvn -DskipTests spring-boot:run "-Dspring-boot.run.main-class=com.example.enterprise.bootstrap.AcceptanceAccountApplication"
```

工作目录是 `D:\enterprise-agent\backend-java`。窗口里只准备 `bootstrap-account` 所需的地址变量，并清除 `SPRING_PROFILES_ACTIVE`。数据库连接口令由该窗口的无回显输入读入，没有写入脚本、命令参数或本报告。

在调用 Maven 之前，同一个窗口用 Java 探测 `System.console()`，结果是 `NO_CONSOLE`。脚本因此退出，退出标记为 `console-unavailable`。Maven 没有运行。探测结束后，该进程里的连接口令环境变量已删除。

第一次打开窗口时，探测程序的源码引用被 PowerShell 拆坏，脚本在启动 Maven 之前报错退出。那一次也没有运行初始化程序。账号仍不存在。没有用缺少控制台的方式再跑一遍。

## 3. 是否读到控制台账号口令

没有。程序没有进入 `AcceptanceAccountConsole.readPassword`。

## 4. 创建结果

没有创建租户、用户或角色关联。

## 5. 停止后的只读复核

| 检查 | 结果 |
| --- | --- |
| `phase62accept` 租户 | 0 |
| `phase62accept` 登录名 | 0 |
| 租户 / 用户 / 角色 / 用户角色关联 | 仍为 4 / 6 / 4 / 4 |

没有事务回滚，因为写入事务没有开始。没有手工 SQL。没有迁移，没有改权限或 RLS，没有改代码，没有动容器或数据卷，没有提交 Git。

## 6. 未解决问题

本会话能够打开的 PowerShell 窗口不能向 Java 提供 `System.console()`。按规则不能改用命令行参数、环境变量、文件或聊天来传验收账号口令。因此这次没有创建账号。

要再次执行，必须由操作者在自己打开的、能让 Java `System.console()` 非空的控制台中运行已批准命令。三个名称提示直接回车。账号口令只在「密码:」和「再次输入密码:」处输入。不要把口令发到聊天。若控制台仍不可用，继续停止，不要更换输入方式。
