# Phase 6.2.8.7：验收账号初始化最终前置检查

检查日：2026-12-11。同日按要求再次只读复查。没有启动 `AcceptanceAccountApplication`，没有执行 `spring-boot:run`，没有连接数据库，没有执行 SQL，没有执行 Flyway，没有修改租户、用户、角色、权限或 RLS，没有读取 `deploy/stack.env` 或 `.env`，没有执行 `docker compose up` 或 `down`，没有启动、停止或重启容器，没有修改代码、配置或环境变量，没有提交 Git。

结论：**B. 仍然不能执行真实初始化。** 复查时 Docker Engine 仍未监听。PostgreSQL 容器、数据卷、端口、`day119_accept`、`business_app`、`phase62accept` 以及原有四个租户都没有复核到。源码检查通过不能代替这些数据库条件。没有自行启动 Docker。

## 逐项结果

| 项 | 结果 |
| --- | --- |
| Docker 和 PostgreSQL 正常 | 复查仍不满足 |
| 目标数据库正确 | 未能检查，不能判为通过 |
| `business_app` 角色正确 | 未能检查，不能判为通过 |
| tenant code 不存在 | 未能检查，不能判为通过 |
| login name 不存在 | 未能检查，不能判为通过 |
| 原有四个租户无异常变化 | 未能检查，不能判为通过 |
| 初始化程序入口及 profile 正确 | 源码满足 |
| 控制台无回显输入 | 代码要求已确认；本次没有启动，不能观察今天的控制台句柄 |
| 日志配置没有启用敏感调试级别 | 源码满足 |
| 事务回滚路径符合预期 | 源码满足；本次没有在真实库上制造失败 |
| 没有残留初始化进程 | 满足 |

## 1. Docker 和 PostgreSQL

复查时 Docker 客户端仍是 29.9.2。当前上下文是 `desktop-linux`，端点为 `npipe:////./pipe/dockerDesktopLinuxEngine`。连接失败，系统提示找不到该文件。本机没有 docker 命名管道，也没有 Docker Desktop 或引擎进程。`docker info` 无法取得服务端版本。

因此没有读到 Compose 项目 `day119accept`、容器 `day119accept-postgres-1`、健康状态、端口 `127.0.0.1:55721`，也没有读到数据卷 `day119accept_postgres-data`。不能确认原容器是否存在、是否仍挂载原数据卷。没有执行 `docker compose up` 或 `down`，没有创建或重建容器，没有删除或替换数据卷，也没有在容器未运行时自行启动它。

## 2. 数据库、角色、租户和登录名

引擎不可用，所以没有使用管理连接，没有执行任何 SQL。

以下各项都没有本次证据，不能因为以前的记录或源码检查而判为通过：

- 数据库 `day119_accept` 是否存在。
- `business_app` 是否存在、能否登录、是否为超级用户。
- `business.tenant.code = phase62accept` 是否为 0 行。
- `business.app_user.login_name = phase62accept` 是否为 0 行。
- 原有租户 `day119`、`day120x`、`day121`、`day121x` 的状态、用户数和 `updated_at` 是否仍与 2026-12-10 的只读记录一致。

没有输出密码或密钥。

## 3. 初始化入口、profile、事务管理器和 DataSource

源码仍符合已批准的启动方式。

- 专用入口是 `com.example.enterprise.bootstrap.AcceptanceAccountApplication`。`main` 在 `SpringApplication.run` 之前执行 `setWebApplicationType(NONE)`，并 `setAdditionalProfiles("bootstrap-account")`。
- 另有业务入口 `com.example.enterprise.EnterpriseApplication`。`pom.xml` 没有指定 `start-class`。
- Spring Boot Maven Plugin 3.5.16 的 run 目标用户属性是 `spring-boot.run.main-class`。已批准命令是：

```powershell
mvn -DskipTests spring-boot:run "-Dspring-boot.run.main-class=com.example.enterprise.bootstrap.AcceptanceAccountApplication"
```

工作目录是 `backend-java`。不要写成 `spring-boot.run.mainClass`。
- `AcceptanceAccountApplication` 排除数据源、事务管理器和 Flyway 的自动配置。`BootstrapAccountDataSourceConfig` 只在 `bootstrap-account & !dev & !prod & !migrate` 下创建 Hikari 数据源，用户名固定为 `business_app`，并提供 `@Primary` 的 `DataSourceTransactionManager`。
- `AcceptanceAccountRunner` 和 `AcceptanceAccountInitializer` 使用同一 profile 表达式。Runner 要求当前激活 profile 恰好是 `bootstrap-account`。命令行 `--spring.profiles.active` 或环境变量 `SPRING_PROFILES_ACTIVE` 里再出现其他 profile 时，`main` 以状态 2 退出。
- 连接地址来自 `POSTGRES_HOST`、`POSTGRES_PORT`、`POSTGRES_DB`。已批准的值是 `127.0.0.1`、`55721`、`day119_accept`。本次没有读取 `BUSINESS_APP_PASSWORD`。

## 4. 控制台无回显

`AcceptanceAccountConsole.require` 在 `System.console()` 为空时抛出「控制台不可用，已停止」，此时还不会调用初始化。密码通过 `Console.readPassword` 读取两次，不回显。空密码或两次不一致会在写库前停止。

本次没有启动程序，所以没有观察当前窗口的控制台句柄。2026-12-10 的真实运行从 `Started` 到失败间隔约四分钟，说明那一次不是启动瞬间因空控制台退出。操作者仍必须在真实控制台中执行；若出现「控制台不可用，已停止」，应停止，不要改用参数或文件传递口令。

## 5. 日志级别

`application-bootstrap-account.yml` 没有 `logging.level`。`application.yml` 只设置了关联 ID 的日志样式，没有日志级别。仓库里没有 Logback 配置。`bootstrap` 数据源没有把 Hikari 设为 DEBUG。

因此按当前配置启动时，不会主动打开 Hikari DEBUG、PostgreSQL 驱动 FINEST 或 Spring TRACE。`application-prod.yml` 里的 `root: INFO` 只在 `prod` profile 下生效，而这条初始化命令不允许同时激活 `prod`。本次没有修改日志配置。

## 6. 失败回滚

`initialize` 带有 `@Transactional`。库身份不符时在 `createTenant` 之前抛错。租户编码或当前可见登录名已存在时，在创建前标记回滚并返回，不写数据。创建用户、分配角色或随后校验失败时，异常离开该方法，由 `DataSourceTransactionManager` 回滚。Runner 捕获运行时异常后返回 1，没有重试。

这是源码结论。本次没有在 `day119_accept` 上制造失败，也没有核对真实库是否仍无部分写入。

## 7. 残留进程

复查时仍然没有 `java`、`javaw` 或 `mvn` 进程，因此没有残留的 `AcceptanceAccountApplication` 或 `spring-boot:run`。

## 阻断原因

Docker Engine 仍未运行，命名管道 `dockerDesktopLinuxEngine` 不存在。不能确认：

- 原有容器 `day119accept-postgres-1` 及其数据卷是否还在。
- 该容器是否健康，端口是否仍是 `127.0.0.1:55721`。
- 数据库 `day119_accept` 是否存在。
- `business_app` 是否存在且可以登录。
- `phase62accept` 租户编码和登录名是否仍不存在。
- 原有四个租户的数据是否没有变化。

这些数据库条件重新只读检查通过之前，不要执行真实初始化。
