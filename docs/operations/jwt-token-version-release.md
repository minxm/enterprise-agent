# JWT 用户级 Token Version 发布方案

本方案只描述发布步骤。它不是发布许可，也不授权任何人在审批通过前执行迁移、重建容器或切换版本。

编制时已核对的事实来自 Phase 5.2 的源码、Phase 5.4 在临时库 `phase54_jwt_v9` 上的验收，以及 Phase 5.5 对本地 JAR 和当前运行镜像的只读检查。标为「现场确认」的步骤还没有在目标库上做过。

## 1. 发布范围

本次只发布：

- Java 的 JWT `ver` 声明、登录时写入的 `token_version`、请求时的版本比对，以及 `POST /api/auth/logout`。
- 业务迁移 `V9__add_user_token_version.sql`。
- 使用该 JAR 的 Java 正式进程。
- 前端登出：调用登出接口、清除本地 Token、未确认时提示、登录和登出的 401 不触发会话失效跳转。

本次不发布，也不重启：

- Agent Python 服务和 `agent-migrate`。
- `agent` schema、`agent.schema_migrations`。
- 内部 Agent Token、Redis、Memory Grant、Checkpoint、RAG 和知识库。
- `JWT_SECRET` 和签名算法。

唯一目标环境：

| 项 | 允许的值 |
| --- | --- |
| Compose 项目 | `day119accept` |
| Compose 文件 | `deploy/docker-compose.stack.yml` |
| 环境文件 | `deploy/stack.env`（不打印、不提交） |
| 业务数据库 | `day119_accept` |
| Postgres 容器 | `day119accept-postgres-1` |
| Java 容器 | `day119accept-java-1` |
| 前端容器 | `day119accept-frontend-1` |

禁止接触：Compose 项目 `enterprise-agent`、数据库 `enterprise`、数据库 `day119_memory_grant_accept`、Phase 5.4 临时库 `phase54_jwt_v9` 及其容器和数据卷。禁止 `docker compose down -v`、Redis `FLUSHDB` / `FLUSHALL`，以及不带服务名的 `docker compose build` 或 `docker compose up`。

`business-migrate` 和 Java 正式进程共用标签 `enterprise-agent-java:day119`。构建会移动这个标签。正在运行的容器仍使用创建时的镜像 ID，直到该容器被重建。因此构建之后不能执行会重建 Java 的 Compose 命令，包括文档中的 `up -d python java frontend`。

## 2. 前置条件

下列条件全部满足后才允许进入阶段 B。任一未满足就停止。

| 编号 | 条件 | 状态 |
| --- | --- | --- |
| P1 | 新 Java 镜像构建成功，并且只构建了 `business-migrate` | 发布时完成。本地 `mvn -DskipTests package` 已成功，那不是运行镜像 |
| P2 | 新镜像内有且仅有 `V1`–`V9` 各一份，外加可忽略的 `.gitkeep` | 本地 JAR 已核对。镜像要在构建后按阶段 B 再核对 |
| P3 | 镜像内 V9 的 SHA-256 等于 `643893f63620ef4c45c7f8a4e265ee120171b7527b67101e5f77de904ce1f1a8` | 该值是当前已验收源码文件的摘要。镜像字节要在发布时重算 |
| P4 | `day119_accept` 已有可恢复备份，备份文件不在数据卷内，恢复方法已由负责人确认 | 现场确认。本方案编制时没有做备份 |
| P5 | `business_migrator` 口令已在 `stack.env`，迁移任务能以该角色连接 | 现场确认。不打印口令 |
| P6 | `business_app` 口令已在 `stack.env`，正式进程只使用该角色 | 配置已由源码和 Compose 核对。口令可用仍须现场确认 |
| P7 | 健康检查和日志检索方式按第 6、9 节执行 | 命令已确定 |
| P8 | 旧 Java 镜像在移动标签前被钉住，ID 与运行容器一致 | 编制时观察值见阶段 A。发布当天必须重测 |
| P9 | 前端镜像来自含登出逻辑的当前源码，并单独记录镜像 ID | 发布时完成 |
| P10 | 发布负责人书面确认第 8 节的回滚边界，尤其是已撤销 Token 在旧应用中会重新有效 | 现场确认。未确认不得发布 |

## 3. 阶段 A：发布前检查

只读。不建表、不改行、不重启容器。每条结果写入发布记录。发布负责人确认后才能进入阶段 B。**人工确认。**

编制时观察到的镜像，仅供对照。发布当天如果 ID 不一致，以当天记录为准；不能假定下面的 ID 仍然是运行中的镜像。

- Java 标签 `enterprise-agent-java:day119`：`sha256:8cca6cb11f9f156be26ef238ff55af6509c5c856ab1c20465867a298c9152637`，创建于 `2026-12-08T06:34:19Z`。
- 运行中的 `day119accept-java-1` 使用同一 ID，启动于 `2026-12-09T06:11:28Z`。
- 前端标签 `enterprise-agent-frontend:day119`：`sha256:85bd232428c65daff9ccf9d6e227cb09e0ceed5d683dd7639ff7eaf8a82e54c7`，创建于 `2026-12-07T09:49:16Z`。
- 运行中的 `day119accept-frontend-1` 使用同一 ID。
- 上述运行镜像只有 `V1`–`V8`，类文件中没有 `/logout` 和 `token_version`。

在 `deploy` 目录执行：

```powershell
docker image inspect enterprise-agent-java:day119 --format "java={{.Id}} created={{.Created}}"
docker image inspect enterprise-agent-frontend:day119 --format "frontend={{.Id}} created={{.Created}}"
docker inspect day119accept-java-1 --format "containerImage={{.Image}} status={{.State.Status}} started={{.State.StartedAt}}"
docker inspect day119accept-frontend-1 --format "containerImage={{.Image}} status={{.State.Status}} started={{.State.StartedAt}}"
docker ps --filter name=day119accept- --format "{{.Names}} {{.Status}}"
```

Java 容器镜像 ID 必须等于当时的 `enterprise-agent-java:day119`。然后钉住旧镜像，避免下一步构建覆盖标签后无法回滚：

```powershell
docker tag enterprise-agent-java:day119 enterprise-agent-java:day119-pre-v9
docker tag enterprise-agent-frontend:day119 enterprise-agent-frontend:day119-pre-logout
```

`docker tag` 不重建容器，也不改变运行中的镜像 ID。

数据库只读核对。口令留在容器环境里，不出现在命令行，也不写入发布记录：

```powershell
@'
SELECT current_database() AS db, current_user AS db_user, current_setting('server_version') AS version;
SELECT version, success, installed_by
FROM business.flyway_schema_history
ORDER BY installed_rank;
SELECT count(*) AS token_version_columns
FROM information_schema.columns
WHERE table_schema = 'business' AND table_name = 'app_user' AND column_name = 'token_version';
'@ | docker exec -i day119accept-postgres-1 sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -P pager=off'
```

进入阶段 B 前必须同时满足：

- `current_database()` 是 `day119_accept`。
- PostgreSQL 主版本是 16。
- Flyway 成功版本恰好是 1 至 8，`installed_by` 都是 `business_migrator`。
- `token_version` 列数量是 0。
- 没有 `success = false` 的历史行，也没有仍在运行的 `business-migrate` 或 `agent-migrate` 容器。

确认正式进程角色。只看变量名，不打印变量值：

```powershell
docker exec day119accept-java-1 sh -c 'printf "profile=%s user_set=%s migrator_set=%s\n" "$SPRING_PROFILES_ACTIVE" "${BUSINESS_APP_PASSWORD:+yes}" "${BUSINESS_MIGRATOR_PASSWORD:+yes}"'
```

预期：`profile=prod`，`user_set=yes`，`migrator_set` 为空。Compose 源码规定用户名是 `business_app`。迁移任务的环境只包含 `BUSINESS_MIGRATOR_PASSWORD`，profile 是 `migrate`。

Agent 不在范围内。再确认 `day119_memory_grant_accept` 仍是 Flyway 1–8 且没有 `token_version`。本次命令不得把 `-d` 改成这个库，也不得执行 `agent-migrate`。

备份在此之后、阶段 C 之前完成。**人工确认。** 使用容器内本地套接字，把自定义格式备份复制到数据卷和仓库之外的目录，记录文件大小和 SHA-256。发布记录不附带备份内容。负责人确认该文件可以按 PostgreSQL 16 恢复到一个新建实例。未确认则停止。

## 4. 阶段 B：构建新 Java 镜像

只构建 Java 镜像。不要构建 Python 或前端，也不要启动服务。

```powershell
cd D:\enterprise-agent\deploy
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml build business-migrate
```

构建后立刻核对镜像，并确认运行容器没有被替换：

```powershell
docker image inspect enterprise-agent-java:day119 --format "{{.Id}}"
docker inspect day119accept-java-1 --format "{{.Image}} {{.State.StartedAt}}"
```

新标签 ID 必须不同于 `enterprise-agent-java:day119-pre-v9`。`day119accept-java-1` 的镜像 ID 和启动时间必须仍等于阶段 A 的记录。否则停止，不进入迁移。

从新镜像中取出迁移文件和类，不启动进程：

```powershell
$cid = docker create --entrypoint sh enterprise-agent-java:day119
docker cp "${cid}:/app/app.jar" "$env:TEMP\jwt-release-app.jar"
docker rm $cid
```

用本地 `jar tf` 确认 `BOOT-INF/classes/db/migration/` 下是 `V1` 至 `V9` 各一份和 `.gitkeep`。抽出 V9 后计算 SHA-256，必须等于第 2 节的值。类文件中应能看到 `ver`、`/logout`、`token_version`。检查完删除临时 JAR 副本。镜像本身保留。

这一阶段到此停止。**人工确认**新镜像 ID、V9 摘要和“Java 容器未被替换”之后，才允许阶段 C。

## 5. 阶段 C：执行业务迁移

只运行 `business-migrate`。`--no-deps` 避免把已经在运行的 Postgres 卷进同一次 `up`，从而在迁移容器退出时被 `--abort-on-container-exit` 停掉。

```powershell
cd D:\enterprise-agent\deploy
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml up --no-deps --exit-code-from business-migrate --abort-on-container-exit business-migrate
```

不要执行 `agent-migrate`，不要执行 `up -d java`，也不要执行不带服务名的 `up`。

成功标准：

- 进程退出码是 0。
- 日志有「新执行 1 个版本」。若日志是「没有待执行的迁移」，说明目标库不是预期的 V1–V8，立即停止并按第 10 节处理。
- 日志不出现口令或 JDBC 连接串。

随后只读核对 `day119_accept`：

- Flyway 1–9 全部 `success`，版本 9 的 `installed_by` 是 `business_migrator`，描述是 `add user token version`。
- `token_version` 是 `integer`、`NOT NULL`、默认值 `0`。
- 约束 `app_user_token_version_nonnegative` 为 `CHECK ((token_version >= 0))` 且 `convalidated = true`。
- `app_user` 所有者仍是 `business_migrator`。
- `relrowsecurity` 和 `relforcerowsecurity` 仍为 true。
- 策略 `tenant_isolation` 的 USING 和 WITH CHECK 未变。
- `business_app` 对 `app_user` 仍是表级 SELECT、INSERT、UPDATE、DELETE。
- `business_app` 对 `flyway_schema_history` 只有 SELECT。这是迁移任务结束时的既有收权，不是 V9 脚本里的授权。
- `day119_memory_grant_accept` 仍是 Flyway 1–8，没有 `token_version`。
- `day119accept-java-1` 的镜像 ID 和启动时间仍是阶段 A 的旧值。

Phase 5.4 已在临时库验证过同一条 V9 和上述目录形状。本阶段是目标库上的第一次执行，所以结果必须现场记录。**人工确认**后才允许阶段 D。核对失败时不要重建 Java，按第 10 节停止。

## 6. 阶段 D：重建 Java

只有阶段 C 的人工确认完成后才执行。`--no-deps` 使这次重建不拉起 `agent-migrate` 或 Python 重建。

```powershell
cd D:\enterprise-agent\deploy
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml up -d --no-deps java
```

确认：

```powershell
docker inspect day119accept-java-1 --format "{{.Image}} {{.State.Status}} {{.State.StartedAt}}"
docker exec day119accept-java-1 curl -fsS http://127.0.0.1:8080/actuator/health
```

容器镜像 ID 必须等于阶段 B 的新镜像。健康检查返回成功。启动日志里要有「business schema 兼容，未执行迁移」，并且没有「数据库未完成迁移」。检索日志时不要复制 `Authorization` 或 Token。

`day119accept-python-1` 的启动时间应保持阶段 A 的值。前端此时仍是旧页面；Nginx 继续把 `/api/` 转到 Java。用旧前端做一次不记录 Token 的登录探测，只记录 HTTP 状态。登录失败则不要发布前端，转入第 10 节。

**人工确认** Java 健康且旧容器已被新镜像替换后，才进入阶段 E。

## 7. 阶段 E：前端发布

Java 验收通过后再构建前端。不要同时构建 Java 或 Python。

```powershell
cd D:\enterprise-agent\deploy
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml build frontend
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml up -d --no-deps frontend
```

记录新的 `enterprise-agent-frontend:day119` 镜像 ID。`day119accept-frontend-1` 必须使用这个新 ID。旧 ID 保留在 `enterprise-agent-frontend:day119-pre-logout`。

浏览器只在 `http://127.0.0.1:<FRONTEND_PORT>/` 验证，不把 Token 或口令写入记录：

- 登录页可以登录并进入工作台。
- 退出成功后回到登录页，且不再自动进入工作台。这表示本地 Token 已清除。
- 在登出请求无法完成时，登录页显示「服务端撤销未确认，本地登录态已清除」，页面停在登录页，不来回跳转。
- 错误口令的登录 401 只显示错误，不整页循环。

源码已经核对过这些分支。浏览器结果仍须现场确认。前端健康检查：

```powershell
docker exec day119accept-frontend-1 wget -q -O /dev/null http://127.0.0.1/
```

## 8. 回滚策略

已确定的事实：

- V9 没有向下脚本。不执行 `DROP COLUMN`，也不删除 Flyway 版本 9 的历史行。
- `token_version` 列保留。旧应用的查询使用显式列清单，不读取该列；插入用户时依赖默认值 `0`。
- 旧 Java 不读取 JWT 的 `ver`。签名、发行方和有效期仍按旧规则校验。
- 只要有用户在新应用上登出成功，对应的 `token_version` 就大于登出前的值。退回旧应用后，这些已经撤销的 Token 会重新通过鉴权，直到原 Token 过期。配置默认有效期是 2 小时；现场以当时的 `JWT_TTL` 为准，但不把该值以外的密钥写入记录。
- 旧应用在回滚期间签发的 Token 没有 `ver`。再次部署新应用时，缺失的 `ver` 按 `0` 处理。`token_version` 大于 `0` 的用户所持有的这类 Token 会失效，必须重新登录。

回滚决策：

| 情况 | 决定 |
| --- | --- |
| 新镜像构建或 V9 摘要不符 | 不迁移、不重建。继续运行 `day119-pre-v9` |
| 迁移命令失败或退出码不是 0 | 不重建 Java。旧容器继续服务。不删列。先确认 Flyway 是否仍停在 8 |
| V9 已成功，但新 Java 尚未重建 | 不回滚数据库。旧应用可以继续在已有列上运行 |
| 新 Java 已启动但无法通过健康检查，或全员无法登录，且还没有成功登出 | 把 Java 标签指回 `enterprise-agent-java:day119-pre-v9`，只用 `--no-deps` 重建 Java。允许旧应用忽略 `ver`。此时版本仍应为 `0`，已签发 Token 不会因为回滚被重新激活 |
| 已经有成功登出 | 默认不回滚 Java。登出功能异常时，把前端指回 `enterprise-agent-frontend:day119-pre-logout` 并只重建前端。服务端版本保持，已撤销 Token 继续无效 |
| 必须在已有登出之后退回旧 Java | 单独确认，并通知受影响用户：已退出的登录会在原 Token 过期前重新有效；恢复新应用后，回滚期间获得的登录需要重新登录 |

退回旧 Java 时：

```powershell
docker tag enterprise-agent-java:day119-pre-v9 enterprise-agent-java:day119
cd D:\enterprise-agent\deploy
docker compose --env-file stack.env -p day119accept -f docker-compose.stack.yml up -d --no-deps java
```

恢复新应用前，再次确认新镜像里的 V9 摘要，并用 `business_app` 只读确认 Flyway 已含成功的版本 9。然后按阶段 D 重建。不更换 `JWT_SECRET`。

禁止用删除 `token_version` 来完成回滚。

## 9. 阶段 F：正式验收

使用一名事先准备好的验收用户。发布记录只写 HTTP 状态、`ver` 整数值和 `token_version` 整数值。不记录 Token、口令或 `Authorization` 头。

| 项 | 标准 | 依据 |
| --- | --- | --- |
| 1 | 登录返回 200。本地解析 JWT，只记录 `ver`，并与该用户的 `token_version` 相同 | 临时库测试已覆盖比较规则。目标环境须现场确认 |
| 2 | 带该 Token 的既有业务读请求返回 200 | 现场确认 |
| 3 | 退出返回 200，响应 `data` 为 null。该用户的 `token_version` 增加 1 | 临时库和集成测试已覆盖。目标环境须现场确认 |
| 4 | 退出前的 Token 再访问业务接口返回 401，消息为「未认证」 | 同上 |
| 5 | 重新登录得到新的 `ver`，业务请求返回 200 | 同上 |
| 6 | 不带 Token 调用 `POST /api/auth/logout` 返回 401，版本不增加 | 集成测试已覆盖。目标环境抽查 |
| 7 | 验收用户访问另一租户资源被拒绝 | 既有租户隔离已在临时库验证。目标环境抽查 |
| 8 | 去掉该用户角色后，身份接口仍可认证，合同查询返回 403「无权查询合同」 | 集成测试已覆盖。目标环境若不便改角色，记录为抽查并恢复原角色 |
| 9 | Python 容器未重建。一次既有的 Agent 功能只记录成功或失败，不改 Agent 配置 | 现场确认。发布本身不改 Python |
| 10 | Java `actuator/health`、前端首页、Postgres、Redis、MinIO 仍健康 | 现场确认 |

数据库查询只选择 `token_version` 和 Flyway 版本，不选择口令哈希。

## 10. 发布后观察和停止条件

发布后至少观察一个 Token 默认有效期。记录计数，不记录 Token。

- Java 保持健康，日志没有新的「数据库未完成迁移」。
- 登录失败比例相对发布前基线没有持续上升。
- 登出要么返回 200，要么前端进入「未确认」而不是跳转循环。
- 401 只在退出后的旧 Token、未登录和错误口令上增加。403 的增幅应能对应到真实的权限变化。
- `business-app` 连接池没有耗尽，健康检查不因连接超时失败。
- Flyway 停在成功的版本 9，没有新的迁移进程。
- 用户没有报告无法登录、退出后又自动进入系统，或页面在登录和工作台之间循环。

出现下列任一情况就停止后续步骤，并按第 8 节选择处理，不临时改密钥、不删列、不跑 Agent 迁移：

- 阶段 C 的退出码不是 0，或 V9 核对与第 5 节不一致。
- 新 Java 不健康，或日志出现「数据库未完成迁移」。
- 全员无法登录。
- 退出后旧 Token 仍返回 200。
- 前端出现 401 跳转循环。
- 发现命令作用到了 `enterprise`、`day119_memory_grant_accept` 或 `phase54_jwt_v9`。

## 11. 风险和应急

| 风险 | 处理 |
| --- | --- |
| 构建后执行了不带服务名的 `up`，Java 在 V9 之前被重建 | 新进程会因守卫失败而起不来。立即停止重建，先按阶段 C 迁移；若迁移尚未被批准，则把标签指回 `day119-pre-v9` 并只重建 Java |
| `business-migrate` 未加 `--no-deps`，退出时停掉 Postgres | 不删除数据卷。确认卷仍在后，只启动 Postgres，再检查 Flyway。不要就此重建 Java |
| 迁移成功但 Java 启动失败 | 保留 V9。在没有成功登出时退回旧 Java |
| 已登出后又退回旧 Java | 已撤销 Token 会重新有效。这不是默认路径，必须单独确认并通知用户 |
| 回滚期间签发的无 `ver` Token，在新应用恢复后失效 | 预期行为。通知这些用户重新登录 |
| 前端先于 Java 发布 | 旧 Java 没有登出接口。前端会清除本地 Token 并显示未确认。不要依赖这次发布的服务端撤销。应退回旧前端或先完成阶段 D |
| 误跑 `agent-migrate` 或误连其他数据库 | 立即停止。不继续 Java 重建。先只读确认受影响的库和 Flyway 版本，再另行处理 |

## 12. 人工确认点

发布记录由负责人逐项签字。没有签字不能进入下一项。

1. 目标只含 `day119accept` / `day119_accept`，其他库不在命令中。
2. 备份已完成且恢复方式已确认。
3. 第 8 节的回滚边界已被接受。
4. 旧 Java 和旧前端镜像已钉住，运行容器仍是旧 Java。
5. 新 Java 镜像的 V9 SHA-256 与第 2 节一致，运行容器仍未被替换。
6. V9 在 `day119_accept` 上成功，列、约束、所有者和 RLS 核对通过。
7. 新 Java 健康，守卫日志正确，Python 未被重建。
8. 新前端的登录和退出行为符合第 7 节。
9. 第 9 节验收清单完成，记录中没有 Token 或口令。

## 验证状态

已在临时库或构建产物上验证：V9 正文、Flyway 由 `business_migrator` 执行、prod 进程只用 `business_app` 做版本守卫、旧应用不读取 `ver`、本地 JAR 含 V1–V9、当前运行镜像不含 V9 和登出接口、集成测试中的登录、退出、401、跨租户、403 和版本上限。

仍须在 `day119_accept` 现场完成：备份、目标库上的 V9、新镜像替换 Java、浏览器退出，以及第 9 节的目标环境验收。Phase 5.4 的临时库保持不动，不作为本次正式库。
