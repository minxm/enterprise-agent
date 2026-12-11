# Phase 6.2.8：验收账号初始化结果

最近一次执行：2026-12-10，Phase 6.2.8.2。使用修正后的 Maven 命令，在本机 PowerShell 窗口启动。没有修改业务代码，没有执行 Flyway，没有读取 `deploy/stack.env`，没有重启 Java、Python、前端，没有清理容器或数据卷。

结论：**初始化失败。** 专用入口已经启动，但没有创建账号。数据库没有留下新数据。

## 执行前检查

| 项 | 结果 |
| --- | --- |
| Spring Boot Maven Plugin | 3.5.16，跟随父项目 `spring-boot-starter-parent` |
| 专用入口 | `com.example.enterprise.bootstrap.AcceptanceAccountApplication` |
| PostgreSQL | `day119accept-postgres-1` 运行中且 `healthy`，端口 `127.0.0.1:55721` |
| 只读应用连接 | `current_database()` 为 `day119_accept`，角色为 `business_app`，不是超级用户 |
| 只读管理连接 | 角色 `day119_admin`。租户编码 `phase62accept` 为 0 行，登录名 `phase62accept` 为 0 行 |
| 启动前计数 | 租户 4、用户 6、角色 4、用户角色关联 4 |

原有租户 `day119`、`day120x`、`day121`、`day121x` 在启动前均存在，状态为 `active`。

## 启动

工作目录：`D:\enterprise-agent\backend-java`。

本机窗口设置了 `POSTGRES_HOST=127.0.0.1`、`POSTGRES_PORT=55721`、`POSTGRES_DB=day119_accept`，并清除了 `SPRING_PROFILES_ACTIVE`。连接口令由操作者在该窗口无回显输入，没有进入对话、命令参数或仓库文件。

```powershell
mvn -DskipTests spring-boot:run "-Dspring-boot.run.main-class=com.example.enterprise.bootstrap.AcceptanceAccountApplication"
```

实际启动入口是 `AcceptanceAccountApplication`。日志有 `Started AcceptanceAccountApplication`，进程使用 Java 25.0.3，PID 3216。没有 Tomcat 启动记录，没有 Flyway 记录。

## 失败

Maven 退出码为 1，结果是 `BUILD FAILURE`。应用于 16:10:05 完成启动，16:14:38 由 `AcceptanceAccountRunner` 记录错误，前缀是「验收账号初始化未执行」。报错前有约四分钟间隔，说明进程在等待控制台输入之后才失败，不是启动瞬间因为没有控制台而退出。换行后的具体异常文本没有被保留。

没有再次启动，没有改用参数、环境变量或文件传递账号口令，没有补写 SQL。

## 只读核对

失败后用管理连接 `day119_admin` 复核，没有输出密码哈希：

| 检查 | 结果 |
| --- | --- |
| `phase62accept` 租户 | 0 行 |
| `phase62accept` 登录名 | 0 行 |
| 租户 / 用户 / 角色 / 用户角色关联 | 仍为 4 / 6 / 4 / 4 |
| `day119`、`day120x`、`day121`、`day121x` | 状态、`updated_at` 和用户数与启动前一致 |

没有成功提交的写入。不存在只创建了租户、没有创建用户的残留数据。

## 其他服务

Java 容器启动时间未变，仍为运行中且 `unhealthy`。前端启动时间未变，仍为 `healthy`。PostgreSQL 启动时间未变。本次没有重启这些服务。

## 未解决

账号尚未创建。初始化程序在控制台输入之后失败，具体异常文本没有留在可复核的日志里。需要下一轮人工执行前先看清失败原因；本次没有自动重试。
