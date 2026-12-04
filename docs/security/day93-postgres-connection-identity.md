# Day93：PostgreSQL 应用连接身份标识

状态：已给 Python 的两个长期连接池加上启动期 `application_name`。没有修改生产库、生产 `.env`、迁移、RLS、Grant 或 Java 授权。没有切换授权模式。连接标识不能单独证明旧进程已经排空。

## 1. 现有连接池清单

Python 进程启动后由 `InfraResources.open` 创建两个池。两者都使用数据库角色 `agent_app`，`search_path=agent`，最小 1 条、最大 4 条连接。驱动是 psycopg 3，连接池是 `psycopg_pool.ConnectionPool`。业务池的连接类是 `FailClosedConnection`，归还时只清除授权失败标记。Checkpoint 池使用普通连接，`autocommit=true`。

| 池 | 创建位置 | 角色 | pool_name | 职责 |
| --- | --- | --- | --- | --- |
| 业务池 | `PostgresResources` | `agent_app` | `agent` | Memory CRUD、Knowledge QA 记忆召回、检索、向量化、关键词检索、入库、引用文本、thread fence |
| Checkpoint 池 | `CheckpointResources` | `agent_app` | `checkpoint` | Knowledge QA 的 fenced checkpoint |

Memory 和 Knowledge QA 召回共用业务池。一条空闲连接不能从 `pg_stat_activity` 判断它下一次会被 Memory 还是 QA 借用。Checkpoint 是另一个池，可以用 `pool=checkpoint` 区分。

Java 不在本次改造范围：

- `business_app` 的 Hikari 池执行 `SET search_path TO business`，不连接 agent schema。
- `agent_authorizer` 的授权池只写 `auth` schema，池名是 Hikari 的 `authorization-grant`，不是 PostgreSQL `application_name`。
- Java 不直接查询 `agent` schema。Memory 和 QA 通过 HTTP 调用 Python。

## 2. 身份标识格式

PostgreSQL 的 `application_name` 受 `NAMEDATALEN-1` 限制，默认 63 字节。建议中的长格式放不下服务名、实例、模式、构建版本和 `pool=checkpoint`。因此使用固定的短格式，字段顺序不变：

```text
ea.py;id=<12位十六进制>;auth=<legacy|grant>;build=<1到7位>;pool=<agent|checkpoint>
```

示例：

```text
ea.py;id=9c93bae130b0;auth=legacy;build=day93;pool=agent
ea.py;id=9c93bae130b0;auth=legacy;build=day93;pool=checkpoint
```

`ea.py` 表示服务 `agent-python`。标识只包含 ASCII，不含密码、票据或 DSN。

## 3. instance_id

进程第一次创建 `ConnectionIdentity` 时取 `uuid4().hex` 的前 12 位。同一个进程的两个池共用这个值。再次用不同的授权模式或构建版本获取进程身份会失败，不会悄悄改标。不同进程各自生成，不写入数据库，也不作为授权材料。

## 4. authorization_mode

来自已经过 `Settings._check_runtime_mode` 的 `memory_authorization_mode`。只接受 `legacy` 或 `grant`。缺失或非法值沿用现有启动错误 `必须明确配置 memory 授权模式`，不会写成 `grant`。标识代码不会自己读取一个未校验的环境变量来覆盖它。

## 5. build_version

来自环境变量 `BUILD_VERSION`，对应 `Settings.build_version`。空值、非字符串，或不是 1 到 7 位字母、数字、点、下划线、连字符的值，都记为 `unknown`。超长值不会被截断，因为截断后可能像另一个构建版本。当前生产 `.env` 没有这个变量，所以正式进程会显示 `unknown`，直到部署显式提供。

## 6. pool_name

- `agent`：业务池。
- `checkpoint`：Checkpoint 池。

没有第三种池名。不要把 `agent` 理解成“这条连接只服务于 Memory”或“只服务于 QA”。

## 7. 设置方式

`application_name` 作为 psycopg 连接启动参数传入，和 `options=-c search_path=agent` 一起在建连时生效。连接池的 `configure` 回调只读取 `current_setting('application_name')`。不一致时池启动失败，错误是“连接身份标识未能写入，不能把该连接池用于排空判断”。读取后如果连接不在自动提交模式，会回滚这次只读检查，避免把连接留在事务中被连接池丢弃。

不在每条业务 SQL 上执行 `SET application_name`。归还连接时的 reset 只处理授权失败标记，不改这个名字。

`application_name` 由客户端提供。它不是 RLS 条件，不是 Grant 消费依据，也不能代替 `agent_app` 角色权限。

## 8. pg_stat_activity 查询示例

```sql
SELECT pid, usename, datname, application_name, backend_start, state
FROM pg_stat_activity
WHERE application_name LIKE 'ea.py;%'
ORDER BY application_name, pid;
```

解析时按分号拆字段，再按等号拆键值。只把 `auth=legacy` 且池名匹配的行当作仍需排空的候选，同时仍要核对 `usename` 和 `datname`。

## 9. 测试结果

单元测试 `tests/test_connection_identity.py`：7 通过。覆盖 legacy、grant、两个进程的实例不同、同一进程两个池只有 pool 不同、同一池名称稳定、缺失或不可用构建版本变为 `unknown`、非法模式拒绝，以及启动参数不一致时失败。

同一命令中的 Memory、QA 图、SSE、lease、checkpoint 单元测试与上述测试合计 90 通过，0 失败。这些测试不打开生产库连接池。没有运行全量 pytest。

## 10. 真实 Shadow 结果

两个 Python 进程分别以 legacy 和 grant 打开生产代码里的 `PostgresResources` 和 `CheckpointResources`。它们不是 uvicorn HTTP 服务。数据库是 `day83_auth_shadow`，system identifier `7713836660027031590`，宿主机端口 `55540`。没有执行迁移。

`pg_stat_activity` 看到 8 条连接，角色都是 `agent_app`，库名都是 `day83_auth_shadow`：

| pid | application_name |
| --- | --- |
| 4402 | `ea.py;id=9c93bae130b0;auth=legacy;build=day93;pool=agent` |
| 4404 | `ea.py;id=9c93bae130b0;auth=legacy;build=day93;pool=agent` |
| 4406 | `ea.py;id=9c93bae130b0;auth=legacy;build=day93;pool=checkpoint` |
| 4408 | `ea.py;id=9c93bae130b0;auth=legacy;build=day93;pool=checkpoint` |
| 4403 | `ea.py;id=6ab207fd7e33;auth=grant;build=day93;pool=agent` |
| 4405 | `ea.py;id=6ab207fd7e33;auth=grant;build=day93;pool=agent` |
| 4407 | `ea.py;id=6ab207fd7e33;auth=grant;build=day93;pool=checkpoint` |
| 4409 | `ea.py;id=6ab207fd7e33;auth=grant;build=day93;pool=checkpoint` |

同一池的两条连接标识相同，backend pid 不同。连接归还后再借用，标识不变。进程退出后，这 8 个标识从 `pg_stat_activity` 消失。Shadow 的 memory_item 20、memory_audit 22、schema_migrations 7，前后一致。

## 11. 未验证

- 没有启动完整的 uvicorn 多 worker，也没有在生产或预发环境查询活动会话。
- `build=unknown` 的 63 字节最长形式只做了长度断言，没有单独出现在这次 `pg_stat_activity` 里。本次实际写入并原样读回的标识没有被截断。
- Java 的 business 池和授权池没有 `ea.py` 标识。
- 没有验证其他机器、其他数据库或超级用户会话。

## 12. 安全说明

`application_name` 是客户端自己报的观测值。任何能登录的客户端都可以写成同样的字符串。它不能授权，不能消费 Grant，不能代替角色权限，也不能作为 RLS 条件。

## 13. 如何辅助排空，以及为什么不能单独证明排空完成

可以在准备删除旧 GUC 策略之前反复查询第 8 节的语句。仍存在 `auth=legacy` 且角色为 `agent_app` 的业务池连接时，说明至少还有一个带新标识的 legacy 进程握着连接。`pool=checkpoint` 的 legacy 行同样说明旧问答进程还在。实例标识可以区分两批进程，构建版本可以区分两次发布。

这不能单独证明所有旧进程都已退出：

- 本次改动之前启动的进程没有这个标识，查询结果为空不代表它们不存在。
- 标识由客户端填写，可以被伪造。
- 只查当前这一台数据库，看不到连到其他实例的进程。
- 池里的空闲连接在进程退出前会一直出现；进程崩溃后，服务器清理会话可能有延迟。
- Java、迁移账号、管理会话和没有标识的一次性连接不会出现在 `ea.py;%` 结果里。
- 业务池同时服务 Memory 和 QA，看不到某一条连接当前执行的是哪一种调用。
