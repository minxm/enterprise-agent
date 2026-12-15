# Phase 6.2.6：隔离环境验收账号初始化运行手册

编写日：2026-12-09。本文只列出操作步骤。没有启动 `AcceptanceAccountApplication`，没有创建账号，没有写数据库，没有读取 `deploy/stack.env` 或 `.env`。

操作者目前还不能直接开跑。代码和隔离库端口已经齐，但连接口令、真实控制台和启动前的租户编码检查仍要由操作者在本机完成。不要把口令、Hash、Token 或密钥发给 Cursor 或 ChatGPT。

## 1. 启动入口

仓库里有两个 `main`。`pom.xml` 将正式 JAR 的默认入口固定为 `EnterpriseApplication`；初始化工具必须显式指定自己的 main class。正在运行的 Java 容器也不是这条工具。

| 事实 | 标记 |
| --- | --- |
| 专用入口是 `com.example.enterprise.bootstrap.AcceptanceAccountApplication`。`main` 在调用 `SpringApplication.run` 之前执行 `setWebApplicationType(NONE)`，并 `setAdditionalProfiles("bootstrap-account")` | 已由源码确认 |
| 业务入口是 `com.example.enterprise.EnterpriseApplication`。它看到参数或环境变量 `SPRING_PROFILES_ACTIVE` 里含有 `bootstrap-account` 就退出。它不会把 Web 类型设为 `NONE` | 已由源码确认 |
| 隔离栈 `java` 服务的环境是 `SPRING_PROFILES_ACTIVE: prod`，镜像入口是业务 JAR。容器内端口 8080 当前映射 `127.0.0.1:18080` | 已由 Compose 文件确认；端口由本次 `docker port` 读到 |
| 因此不要 `docker compose run`、不要 `docker exec` 进 `day119accept-java-1`，也不要运行 `EnterpriseApplication` | 已由源码确认 |
| 工作目录是 `D:\enterprise-agent\backend-java`。必须用插件用户属性 `spring-boot.run.main-class` 传入专用 main。未传入或写成 `spring-boot.run.mainClass` 时，插件 3.5.16 会因两个 main 无法选定而失败，不会启动 `EnterpriseApplication` | 已由源码和 2026-12-10 的启动失败日志确认 |

需要操作者执行的启动命令，在本机真实控制台里：

```powershell
cd D:\enterprise-agent\backend-java
Remove-Item Env:SPRING_PROFILES_ACTIVE -ErrorAction SilentlyContinue
$env:POSTGRES_HOST = "127.0.0.1"
$env:POSTGRES_PORT = "55721"
$env:POSTGRES_DB = "day119_accept"
# 连接口令只在这个窗口里由操作者自己赋值，不要回显，不要写进命令参数
mvn -DskipTests spring-boot:run "-Dspring-boot.run.main-class=com.example.enterprise.bootstrap.AcceptanceAccountApplication"
```

不要加 `-Dspring-boot.run.profiles`，不要加 `-Dspring.profiles.active`，不要加 `--spring.profiles.active=dev`、`prod` 或 `migrate`。`main` 只检查命令行里的 `--spring.profiles.active` 和环境变量 `SPRING_PROFILES_ACTIVE`。JVM 系统属性不在这个检查里，所以不要用系统属性补 profile。

HTTP：专用 `main` 把应用类型设为 `NONE`，按源码不会启动嵌入式 HTTP 服务。现有业务 Java 已经监听 `127.0.0.1:18080`，前端监听 `127.0.0.1:18081`。这两个端口属于正在运行的隔离栈，不要关掉。初始化进程本身不应再增加监听端口。是否真的没有新端口，要等进程起来后用该进程的 PID 查看，本次尚未验证。若日志出现 Tomcat 已启动或 Flyway 开始迁移，在输入口令之前按 Ctrl+C。

`System.console()` 为空时，工具打印「控制台不可用，已停止」并退出，此时还没有写库。Maven 分叉出来的进程在本机 PowerShell 里能否拿到控制台，尚未验证。出现这句话就停止，不要改成参数、环境变量或文件来传账号口令。

## 2. 配置从哪里来

| 事实 | 标记 |
| --- | --- |
| `application-bootstrap-account.yml` 只提供 `enterprise.bootstrap.datasource.url`，由 `POSTGRES_HOST`、`POSTGRES_PORT`、`POSTGRES_DB` 拼出。用户名写死为 `business_app`。连接口令只读环境变量 `BUSINESS_APP_PASSWORD` | 已由源码确认 |
| 程序不会打开 `deploy/stack.env` 或 `.env` | 已由源码确认 |
| 隔离栈 Java 容器确实从 Compose 注入 `BUSINESS_APP_PASSWORD`，但那是 `prod` 业务进程。初始化工具是宿主机上的另一个进程，不会继承容器环境 | 已由 Compose 与源码确认 |
| 宿主机 PostgreSQL 映射当前是 `127.0.0.1:55721`。容器内部端口仍是 5432，不能用端口区分 `day119_accept` 和 `enterprise` | 本次只读 `docker port`；操作者启动前要再确认一次 |

需要操作者执行：在同一个 PowerShell 窗口中自己设置 `BUSINESS_APP_PASSWORD`。不要 `echo`，不要放进 Maven 参数，不要写入仓库文件，不要贴到对话里。账号口令不走这个变量。账号口令只在程序提示「密码:」时由控制台无回显输入两次。

命令行里的 `--password`、位置参数，以及名为 `enterprise.bootstrap.datasource.password` 的参数会被拒绝。成功日志只有租户编码、登录名、用户 ID 和 `tenant_admin`。

## 3. 启动前检查清单

每一项都要在输入口令之前成立。

| 项 | 怎么确认 | 标记 |
| --- | --- | --- |
| 目标库是 `day119_accept` | 进程环境 `POSTGRES_DB=day119_accept`，主机 `127.0.0.1`，端口 `55721`。工具还会在插入前执行 `current_database()`，不是只看 profile 名 | 配置机制已由源码确认；操作者要设置环境。线上库名本次没有再查 |
| 角色是 `business_app` 且不是超级用户 | 配置里的用户名是 `business_app`。事务里再核对 `current_user` 和 `rolsuper`，不对就抛错并停止 | 已由源码确认；本次没有用该角色登录 |
| 不激活 `dev`、`prod`、`migrate` | 清掉本窗口的 `SPRING_PROFILES_ACTIVE`。命令里不要带这三个 profile，也不要带 `-Dspring.profiles.active` | 已由源码确认 |
| 专用入口 | Maven 用户属性必须是 `spring-boot.run.main-class=com.example.enterprise.bootstrap.AcceptanceAccountApplication`。不要写成 `spring-boot.run.mainClass` | 已由源码和插件 3.5.16 的用户属性确认 |
| 不把初始化跑进现有 Java 容器 | 不重启、不重建 `day119accept-java-1`。它继续以 `prod` 监听 `18080` | 需要操作者执行 |
| 初始化进程不监听 HTTP | 出现提示前看日志。有 Tomcat 或新的监听端口就 Ctrl+C | 源码要求 `NONE`；实际端口尚未验证 |
| 租户编码未被占用 | 只读查询 `business.tenant.code`。建议直接回车使用默认 `phase62accept`。不要输入 `day119`、`day120x`、`day121`、`day121x` | 需要操作者执行。本次没有查询该编码是否已存在 |
| 账号口令本机输入 | 看到「密码:」和「再次输入密码:」再输入。没有控制台就退出 | 已由源码确认；真实终端尚未验证 |
| 不改历史租户 | 工具没有更新口令或删除租户的语句。重复编码会在 `createTenant` 之前返回 | 已由源码确认 |

只读确认租户编码时，不要查询 `password_hash`。可以在 `day119accept-postgres-1` 里执行：

```sql
select code from business.tenant where code = 'phase62accept';
```

有行就不要启动。没有行才继续。

## 4. 启动时操作者会看到什么

需要操作者执行。提示文字已由源码确认：

1. `租户编码 [phase62accept]:` 直接回车。
2. `租户名称 [Phase 6.2 acceptance]:` 直接回车。
3. `登录用户名 [phase62accept]:` 直接回车。
4. 无回显输入口令两次。两次不一致则退出，不写库。

成功时日志类似：`验收账号已创建 tenantCode=phase62accept loginName=phase62accept userId=<uuid> role=tenant_admin`。记下用户 ID。不要记录口令。进程随后退出。这条成功日志尚未在真实运行中出现。

登录名只在租户内唯一。别的租户若已有 `phase62accept` 这个登录名，新租户仍会得到自己的用户。预检查看不到其他租户的用户，因为 `app_user` 有强制行级安全，而且检查发生在设置租户之前。

## 5. 成功后的业务验证

用已经在跑的隔离栈验证，不要为了验证去重启 Java。前端是 `http://127.0.0.1:18081`。登录请求打到现有 Java 的 `POST /api/auth/login`，正文字段是 `tenantCode`、`username`、`password`。这些都已由源码确认。新账号能否被当前这个旧镜像登录，尚未验证。当前镜像的库结构若还没有 `token_version`，初始化插入语句本身也不写该列。

需要操作者执行，且不要把口令或 Token 发出来：

1. 在登录页使用租户编码 `phase62accept`、用户名 `phase62accept` 和刚才的口令。只记录是否进入系统。
2. 用登录后的身份调用 `GET /api/v1/identity/users/{userId}/roles`。角色码应为 `tenant_admin`，且只有这一条。
3. 再调用 `GET /api/v1/identity/roles/{roleId}/permissions`。`tenant_admin` 在源码中的固定权限包含 `contract:read`、`contract:write`、`contract:submit`、`approval:decide`、`memory:read_tenant`。合同审查依赖提交权限，租户级知识问答依赖 `memory:read_tenant`。接口是否真的返回这些码，尚未验证。
4. 历史租户做只读计数，不查 Hash。人数应与启动前一致。`phase62accept` 应有 1 个用户。不要执行 `UPDATE`、`DELETE`。

```sql
select t.code,
       (select count(*) from business.app_user u where u.tenant_id = t.id) as users
from business.tenant t
order by t.code;
```

## 6. 失败时怎么停

| 现象 | 行为 | 标记 |
| --- | --- | --- |
| 日志含「只能使用 bootstrap-account」 | 进程以状态 2 退出，Spring 还没启动。清掉多余 profile 后再考虑重开 | 已由源码确认 |
| 「控制台不可用，已停止」 | 退出且未写库。不要改用参数或文件传口令 | 已由源码确认 |
| 「当前连接是 …，只允许 day119_accept / business_app」 | 插入之前终止。不要改连 `enterprise`、`day119_memory_grant_accept` 或 `phase54_jwt_v9` | 已由源码确认 |
| 「租户编码或登录名已存在，未写入数据，未修改密码」 | 正常结束，退出码 0。不要删除旧账号再跑，不要重置口令 | 已由源码确认 |
| 创建用户、分配角色或约束冲突的异常 | 外层事务回滚，退出码 1。源码不保留只有租户没有用户的结果。真实库上的回滚尚未验证 | 已由源码确认；回滚结果尚未验证 |
| 程序没有自动重试，也没有手写修复 SQL | 失败后不要自己 `INSERT` 或 `DELETE`。先只读查看 `phase62accept` 是否存在。已存在就停止 | 已由源码确认 |

## 7. 还缺的人工准备

安全运行所需的条件还没有全部落在本机进程上。

已经具备：

- 专用入口、事务、库名检查和失败即停的代码。
- 隔离库当前发布在 `127.0.0.1:55721`，现有业务 Java 在 `127.0.0.1:18080`，前端在 `127.0.0.1:18081`。

仍要操作者自己准备，助手不能代做：

1. 在启动窗口中设置 `BUSINESS_APP_PASSWORD`，不回显、不外传。
2. 用真实控制台启动，并准备好「控制台不可用」时直接停止。Maven 下控制台是否可用尚未验证。
3. 启动前只读确认 `phase62accept` 尚未占用，且本窗口没有 `dev`、`prod`、`migrate`。
4. 使用上面的显式 main，不使用正在运行的 Java 容器。
5. 输入口令前确认日志没有 Tomcat、没有 Flyway。

本次没有执行上述任何一步。
