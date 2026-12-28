# Phase 2 · 成员管理独立环境真实接口验收

验收时间：2026-12-24 14:17–14:35（Asia/Shanghai）  
仓库：`D:\enterprise-agent`  
分支：`main`  
`HEAD`：`62c88a74449f530c0f461ed170e5d4dbd790092f`

本次只在与 `day119accept` 隔离的环境中，用真实 HTTP 和真实 PostgreSQL 验收成员管理。没有修改业务代码和数据库迁移，没有执行 Flyway，没有部署到 `day119accept`，没有提交或推送 Git，没有重跑已经通过的完整测试套件，也没有用 Mock 结果代替真实接口。

报告不记录密码、JWT、邀请令牌或数据库口令。

## 结论

**通过，可以准备受控部署。**

12 项真实接口验收均得到预期 HTTP 状态和关键字段。角色替换后，原员工 JWT 立即按数据库中的新角色生效。停用后 `status=disabled` 且 `token_version` 从 0 增至 1，旧 JWT 返回 401，该员工不能再登录。普通员工访问成员接口返回 403「无权管理成员」，响应不含成员数据。跨租户读取、改角色和停用均返回 404「用户不存在」。不能调整或停用租户管理员，也不能停用当前登录用户。邀请和合同列表回归通过。

本次没有把成员管理部署到 `day119accept`。通过只表示隔离环境真实接口验收达到进入受控部署准备的条件。

观察项，不构成必须先修复的阻塞：向员工授予 `tenant_admin` 时，请求在 Bean Validation 阶段被拒绝，HTTP 400，消息为「请求参数不合法」。设计文案是「成员角色不合法」。角色未被改写，数据库中该员工仍是 `contract_manager`。

## 1. 环境身份和隔离证明

不能只凭端口判断环境。本次同时核对了容器、Compose 项目、数据卷、数据库名、标记表、角色属性和应用连接。

### 1.1 隔离 PostgreSQL

| 项 | 实际值 |
| --- | --- |
| 容器 | `phase2-it-postgres` |
| 状态 | `running`，healthy |
| 启动时间 | `2026-12-23T08:10:11.657202141Z` |
| Compose 项目 | `phase2-it` |
| Compose 文件 | `D:\enterprise-agent\deploy\integration\docker-compose.phase2-it.yml` |
| 环境文件 | `deploy/integration/.env`（未把内容写入本报告） |
| 镜像 | `pgvector/pgvector:0.8.7-pg16` |
| 端口 | `127.0.0.1:55640->5432` |
| 数据卷 | `phase2-it-postgres-data` → `/var/lib/postgresql/data` |
| Tmpfs | `null` |
| 网络 | `phase2-it_default` |
| 初始化脚本 | `database/postgres/init` 只读挂载 |

以 `phase2_admin` 查询：

| 项 | 实际值 |
| --- | --- |
| `current_database()` | `phase2_it` |
| `public.phase2_it_marker` | `phase2-it-persist-2026-12-18` |
| 服务器版本 | PostgreSQL 16.15 |
| `vector` 扩展 | 0.8.7 |
| `business_app.rolsuper` | false |
| `business_migrator.rolsuper` | false |
| Flyway | V1–V12 全部 `success=true`，共 12 行 |
| V12 checksum | `-1447849604` |

容器内以 `business_app` 登录：`phase2_it|business_app|false`。

验收过程中 `pg_stat_activity` 只看到 `phase2_it` 上的 `business_app` JDBC 连接和本次核对用的 `phase2_admin`。没有出现 `day119_accept`。

### 1.2 与 day119accept 的隔离

| 项 | day119accept | 本次验收目标 |
| --- | --- | --- |
| Postgres 容器 | `day119accept-postgres-1` | `phase2-it-postgres` |
| 数据卷 | `day119accept_postgres-data` | `phase2-it-postgres-data` |
| 端口 | `127.0.0.1:55721` | `127.0.0.1:55640` |
| 数据库 | `day119_accept` | `phase2_it` |
| Java | `day119accept-java-1`，`127.0.0.1:18080` | 本机进程，`127.0.0.1:18090` |
| Redis | `day119accept-redis-1`，`127.0.0.1:56521` | `phase2-member-accept-redis`，`127.0.0.1:56640` |

`day119accept-postgres-1` 启动时间仍为 `2026-12-24T02:03:49.312500759Z`。`day119accept-java-1` 启动时间仍为 `2026-12-24T03:18:46.673671341Z`。本次没有连接 `day119_accept`，没有改这些容器，没有删除或重置任何数据卷。

### 1.3 运行依赖

真实登录需要可用的 JWT 配置。`prod` 启动还要求 Redis Bean、JWT 密钥长度、内部令牌等条件。这些条件在本机隔离进程中自行准备，没有去 `day119accept` 补齐。

| 依赖 | 处理 |
| --- | --- |
| PostgreSQL | 使用已核对的 `phase2_it` |
| Redis | 新建容器 `phase2-member-accept-redis`，镜像 `redis:7.4.12-alpine`，只绑定 `127.0.0.1:56640`，`PING` 返回 `PONG` |
| JWT | 为本机进程生成独立密钥和 issuer `enterprise-agent-phase2-member` |
| MinIO / Agent | 成员、登录、邀请、合同列表不调用这些服务。进程环境指向 `127.0.0.1:9`，避免误连验收栈 |

登录、成员、合同和邀请接口本身不读写 Redis。Redis 只用于满足 `prod` 启动条件。

## 2. 实际启动的服务及版本

| 服务 | 实际值 |
| --- | --- |
| Java 启动方式 | 本机 Maven `spring-boot:run`，工作目录 `backend-java` |
| 产物版本 | `enterprise-backend 0.1.0` |
| Spring Boot | 3.5.16 |
| Java | 25.0.4.1 |
| Profile | `prod` |
| 监听 | `127.0.0.1:18090` |
| PID | 22380 |
| 启动完成 | 2026-12-24 14:27:08 +0800 |
| Schema 检查 | 日志：`business schema 兼容，未执行迁移` |
| 数据源用户 | `business_app` |
| JDBC 目标 | `127.0.0.1:55640/phase2_it` |
| Redis | `phase2-member-accept-redis`，`127.0.0.1:56640` |
| 健康检查 | `GET /actuator/health` → 200，`{"status":"UP"}` |

启动前后 Flyway 历史都是 V1–V12，没有新增迁移行。`prod` 使用 `BusinessSchemaGuard`，不执行迁移。

前端没有在本次启动。验收对象是后端真实接口。

## 3. 测试账号和数据准备

隔离库在验收前没有 `mmaccadm20261224a` / `mmaccemp20261224a` 这类专用账号。账号全部走正式注册、登录、邀请和接受邀请，没有伪造 JWT。

| 标识 | 用途 | 产生方式 |
| --- | --- | --- |
| 租户 A `reg-016baf0b9b024fbba19c7a30b406b01a`，名称 `Phase2 member accept A 20261224` | 主验收租户 | `POST /api/auth/register` |
| `mmaccadm20261224a` | 租户 A 管理员 | 注册 |
| `mmaccemp20261224a` | 租户 A 普通员工，初始角色 `contract_manager` | 邀请并接受 |
| `mmaccadm20261224a2` | 租户 A 第二名管理员，只用于「不能停用/调整另一名管理员」 | 正式接口不能创建第二名管理员，因此在已注册租户内插入夹具行。该行口令哈希不是可用登录口令，本次没有用它登录 |
| 租户 B `reg-ca2687feae444d30a73922835f67e8c7`，名称 `Phase2 member accept B 20261224` | 跨租户对照 | 注册 |
| `mmaccadm20261224b` | 租户 B 管理员 | 注册 |
| `mmaccemp20261224b` | 租户 B 普通员工，角色 `approver` | 邀请并接受 |
| `MM-ACC-20261224` | 合同列表回归 | 管理员 A 调用 `POST /api/v1/contracts` |
| `mmaccrev20261224a` / `mmaccrev20261224b` | 邀请撤销回归 | 创建后立即撤销 |
| `mmaccprobe20261224`，租户 `reg-dbcbbd79df7f44eb86fe8f3cfdb31c19` | 更早一次客户端 JSON 探测留下的专用账号 | 正式注册。未删除 |

准备阶段真实 HTTP：

| 步骤 | 状态码 | 关键字段 |
| --- | --- | --- |
| 注册租户 A | 200 | `loginName=mmaccadm20261224a`，`tenantCode=reg-016baf0b9b024fbba19c7a30b406b01a` |
| 注册租户 B | 200 | `loginName=mmaccadm20261224b`，`tenantCode=reg-ca2687feae444d30a73922835f67e8c7` |
| 邀请员工 A | 200 | `loginName=mmaccemp20261224a`，`roleCode=contract_manager`，`status=pending`，邀请路径存在 |
| 接受邀请 A | 200 | `loginName=mmaccemp20261224a` |
| 邀请员工 B | 200 | `loginName=mmaccemp20261224b`，`roleCode=approver` |
| 接受邀请 B | 200 | `loginName=mmaccemp20261224b` |
| 创建合同 | 200 | `contractNo=MM-ACC-20261224`，`title=Member accept contract` |

第一次成员接口脚本已经打到真实服务，但 Windows PowerShell 按系统默认编码读取 UTF-8 JSON，中文角色名导致解析失败，后续请求落到空的成员 id。该轮不能作为成员读写通过证据。随后用同一批已存在账号重新登录，按 UTF-8 解析响应后重跑成员验收。下文第 3 节和第 4 节以这一轮真实 HTTP 和数据库结果为准。

## 4. 每项真实接口验收结果

HTTP 目标均为 `http://127.0.0.1:18090`。

### 4.1 管理员登录并获取 JWT

| 请求 | 状态码 | 关键字段 |
| --- | --- | --- |
| `POST /api/auth/login` 管理员 A | 200 | `loginName=mmaccadm20261224a`，`user.status=active`，`tenant.code=reg-016baf0b9b024fbba19c7a30b406b01a`，响应含 token |
| `POST /api/auth/login` 管理员 B | 200 | `loginName=mmaccadm20261224b`，租户 B，响应含 token |
| `POST /api/auth/login` 员工 A | 200 | `loginName=mmaccemp20261224a`，`status=active`，响应含 token |
| `POST /api/auth/login` 员工 B | 200 | `loginName=mmaccemp20261224b`，响应含 token |

判定：通过。

### 4.2 管理员获取当前租户成员列表

`GET /api/v1/members`，管理员 A：

- 状态码 200
- 3 名成员：`mmaccadm20261224a:active:tenant_admin`，`mmaccadm20261224a2:active:tenant_admin`，`mmaccemp20261224a:active:contract_manager`
- 不含租户 B 登录名
- 响应正文不含 `password`、`tokenVersion`、`token_version`

`GET /api/v1/members`，管理员 B：

- 状态码 200
- 2 名成员：`mmaccadm20261224b:active:tenant_admin`，`mmaccemp20261224b:active:approver`
- 不含租户 A 登录名

判定：通过。

### 4.3 获取成员详情

`GET /api/v1/members/{员工A id}`，管理员 A：

- 状态码 200
- `loginName=mmaccemp20261224a`
- `displayName=Member Accept Employee A`
- `status=active`
- `roles=contract_manager`，角色名「合同管理员」
- 含 `createdAt`
- 响应正文不含密码哈希和 token 版本

判定：通过。

### 4.4 将普通员工角色从合同管理员调整为审批人，再调整回来

员工 A 调整前数据库角色为 `contract_manager`。原员工 JWT 继续使用，不重新登录。

| 请求 | 状态码 | 关键字段 | 随后数据库角色 |
| --- | --- | --- | --- |
| `POST /api/v1/members/{员工A}/role` `{"roleCode":"approver"}` | 200 | `roles=approver`，`status=active` | `approver` |
| `POST /api/v1/members/{员工A}/role` `{"roleCode":"contract_manager"}` | 200 | `roles=contract_manager` | `contract_manager` |

判定：通过。

### 4.5 角色替换后权限立即按数据库中的角色生效

权限探针使用员工 A 在改角色前拿到的同一枚 JWT：

- `POST /api/v1/approval-tasks` 需要 `contract:submit`。合同管理员有该权限，合同不存在时返回 404「合同不存在」。审批人没有该权限，返回 403「无权执行该操作」。
- `GET /api/v1/approval-tasks` 需要 `approval:decide`。合同管理员返回 403「无权执行该操作」。审批人返回 200。

| 时机 | 提交审批 | 待审批列表 | 数据库角色 |
| --- | --- | --- | --- |
| 调整前，合同管理员 | 404「合同不存在」 | 403「无权执行该操作」 | `contract_manager` |
| 调整为审批人后 | 403「无权执行该操作」 | 200，`success`，待办数 0 | `approver` |
| 调回合同管理员后 | 404「合同不存在」 | 403「无权执行该操作」 | `contract_manager` |

角色调整后没有重新登录。权限变化与数据库角色一致，说明权限每次从数据库读取，不依赖旧 JWT 内的角色声明。

判定：通过。

### 4.6 停用普通员工

停用前数据库：`mmaccemp20261224a` 为 `active|0`。

`POST /api/v1/members/{员工A}/disable`，管理员 A：

- 状态码 200
- `loginName=mmaccemp20261224a`
- `status=disabled`
- `roles=contract_manager`

停用后数据库：`disabled|1`。用户行和 `contract_manager` 角色行都还在。

再次停用返回 409「成员已停用」。之后列表为：

`mmaccadm20261224a:active:tenant_admin,mmaccadm20261224a2:active:tenant_admin,mmaccemp20261224a:disabled:contract_manager`

判定：通过。

### 4.7 使用该员工原 JWT 请求受保护接口，确认失效

停用前发给员工 A 的 JWT 继续请求：

| 请求 | 状态码 | 消息 |
| --- | --- | --- |
| `GET /api/v1/contracts` | 401 | 未认证 |
| `GET /api/v1/members` | 401 | 未认证 |

判定：通过。停用后旧 JWT 立即失效。

### 4.8 该员工不能继续登录

`POST /api/auth/login`，租户 A，`mmaccemp20261224a`：

- 状态码 401
- 消息「登录失败」
- 响应不含 token

判定：通过。

### 4.9 普通员工请求成员管理接口

员工 A 在仍为 `active` 时请求四个成员接口：

| 请求 | 状态码 | 消息 | `data` |
| --- | --- | --- | --- |
| `GET /api/v1/members` | 403 | 无权管理成员 | null |
| `GET /api/v1/members/{员工A}` | 403 | 无权管理成员 | null |
| `POST /api/v1/members/{员工A}/role` | 403 | 无权管理成员 | null |
| `POST /api/v1/members/{员工A}/disable` | 403 | 无权管理成员 | null |

列表和详情响应正文不含 `mmacc` 登录名。这是 403，不是 401，因此不会按未认证路径登出。随后同一员工 JWT 仍能 `GET /api/v1/contracts`，状态码 200。员工越权请求之后，数据库中员工 A 角色仍是 `contract_manager`。

未登录访问 `GET /api/v1/members` 返回 401「未认证」。

判定：通过。

### 4.10 访问其他租户的成员

管理员 A 使用租户 B 员工 id：

| 请求 | 状态码 | 消息 | `data` |
| --- | --- | --- | --- |
| `GET /api/v1/members/{员工B}` | 404 | 用户不存在 | null |
| `POST /api/v1/members/{员工B}/role` `contract_manager` | 404 | 用户不存在 | null |
| `POST /api/v1/members/{员工B}/disable` | 404 | 用户不存在 | null |

之后管理员 B 再读员工 B：200，`status=active`，`roles=approver`。数据库中 `mmaccemp20261224b` 仍为 `active`，`token_version=0`，角色 `approver`。

判定：通过。

### 4.11 不能调整或停用租户管理员，也不能停用当前登录用户

| 请求 | 状态码 | 消息 |
| --- | --- | --- |
| 把员工 A 角色改为 `tenant_admin` | 400 | 请求参数不合法 |
| 把当前管理员 A 改为 `approver` | 409 | 不能调整管理员角色 |
| 停用当前登录管理员 A | 409 | 不能停用当前账号 |
| 停用第二名管理员 `mmaccadm20261224a2` | 409 | 不能停用管理员账号 |
| 把第二名管理员改为 `approver` | 409 | 不能调整管理员角色 |

之后管理员 A 仍能列出成员，状态码 200。数据库中两名管理员都保持 `active`，`token_version=0`，角色 `tenant_admin`。员工 A 在这次授予管理员角色的请求之后仍是 `contract_manager`。

判定：通过。授予 `tenant_admin` 的 400 消息与设计文案不完全相同，见观察项。

## 5. 数据库状态验证

验收结束后，以 `phase2_admin` 读取 `phase2_it`：

| 登录名 | 租户 | 状态 | token_version | 角色 |
| --- | --- | --- | --- | --- |
| `mmaccadm20261224a` | A | active | 0 | tenant_admin |
| `mmaccadm20261224a2` | A | active | 0 | tenant_admin |
| `mmaccemp20261224a` | A | disabled | 1 | contract_manager |
| `mmaccadm20261224b` | B | active | 0 | tenant_admin |
| `mmaccemp20261224b` | B | active | 0 | approver |
| `mmaccprobe20261224` | 探测租户 | active | 0 | tenant_admin |

其他核对：

- 员工 A 停用前 `active|0`，停用后 `disabled|1`。
- 角色调整过程中，员工 A 的数据库角色依次为 `contract_manager` → `approver` → `contract_manager`，停用后仍保留 `contract_manager`。
- 合同 `MM-ACC-20261224` 仍在租户 A，状态 `draft`。
- 邀请：`mmaccemp20261224a` accepted，`mmaccemp20261224b` accepted，`mmaccrev20261224a` revoked，`mmaccrev20261224b` revoked。
- `business.app_user`、`role`、`user_role`、`employee_invitation` 仍启用并强制 RLS。
- Flyway 仍为 12 行，V12 checksum `-1447849604`，`success=true`。
- 标记仍为 `phase2-it-persist-2026-12-18`。
- 验收前本轮开始时：139 个租户、215 个用户、0 份合同、121 条邀请。
- 验收结束后：141 个租户、220 个用户、1 份合同、125 条邀请。增加量来自本次专用租户、账号、夹具管理员、合同和邀请，没有删除既有业务数据。

Java 进程在验收期间以 `business_app` 连接 `phase2_it`。

## 6. 失败、跳过和阻塞项

| 项 | 结果 |
| --- | --- |
| 环境身份核对 | 完成，未阻塞 |
| Redis / JWT / 内部令牌 | 在隔离本机进程中具备，未连接 `day119accept` 补齐 |
| 第一次成员脚本 | 客户端 UTF-8 解析失败，成员 id 为空。该轮不作为通过证据 |
| 第二次真实 HTTP | 12 项均完成，无跳过 |
| 完整单元测试 / 集成测试套件 | 按本次要求未重跑 |
| 前端页面 | 本次任务是真实接口验收，未启动前端 |
| Flyway | 未执行 |
| `day119accept` | 未连接，未修改，未部署 |

没有因缺少 Redis、JWT 或其他运行依赖而阻塞。

## 7. 邀请和合同业务回归

| 步骤 | 状态码 | 关键字段 |
| --- | --- | --- |
| 创建员工 A 邀请 | 200 | `contract_manager`，`pending` |
| 接受员工 A 邀请 | 200 | 登录名匹配租户 A |
| 创建员工 B 邀请 | 200 | `approver` |
| 接受员工 B 邀请 | 200 | 登录名匹配租户 B |
| 管理员 A 列出邀请 | 200 | `mmaccemp20261224a:accepted`，`mmaccrev20261224a:revoked` |
| 再创建并撤销 `mmaccrev20261224b` | 200 / 200 | 创建为 `pending`，撤销消息 `success` |
| 管理员 A 创建合同 | 200 | `MM-ACC-20261224` |
| 管理员 A 列出合同 | 200 | `total=1`，合同号 `MM-ACC-20261224` |
| 员工 A 在角色为合同管理员时列出合同 | 200 | `total=1` |
| 员工 A 在停用前再次列出合同 | 200 | `total=1` |

邀请接受后的员工可以登录。合同创建后，管理员和当时仍有效的员工都能看到该合同。邀请列表和撤销仍要求管理员权限，本次由管理员 A 完成。

判定：邀请和合同列表基本回归通过。

## 8. 最终结论

**通过，可以准备受控部署。**

隔离环境身份已经核对，真实 HTTP 覆盖了登录、成员列表、详情、角色替换及即时权限、停用、旧 JWT 失效、停用后不能登录、员工 403、跨租户隔离、管理员保护和邀请/合同回归。数据库状态与接口结果一致。没有必须先解决的功能问题。

受控部署仍需单独指令。本次没有部署到 `day119accept`，没有改业务代码，没有提交 Git。
