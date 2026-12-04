# 真实 PostgreSQL / Redis 集成回归

本文说明如何在隔离环境里重复运行需要真实 PostgreSQL 和 Redis 的测试，以及 Day100–102 旧 Shadow 脚本和 Day103 运行时预算的对应关系。

## 一、为什么要隔离

Day104 之前，17 个真实服务测试文件各自读取仓库根目录的 `.env`，再用其中的库名和口令连接数据库。这些测试会：

- 调用 `apply_migrations`，真正执行迁移；
- 无条件 `delete from agent.thread_run`、`delete from agent.memory_audit`；
- `alter table ... add column`、`disable row level security`、`drop policy`；
- 对 `knowledge_chunk`、审计表执行 `grant` / `revoke`。

`app.core.config` 在导入时执行 `settings = Settings()`，`Settings` 还会回退读取 `.env` 和 `../.env`。只要 Docker 里的生产库在运行，一次普通的 `pytest` 就会对它执行上面这些语句。

Day103 第一次全量 pytest 出现 52 个 ERROR、7 个 FAILED，直接原因是当时 Docker 没有运行，fixture 连不上，表面上是“环境问题”。真正的缺陷是测试可以指向生产配置。

## 二、隔离规则

1. `AGENT_DISABLE_DOTENV=1` 时 `Settings` 不再读取 `.env`。`tests/conftest.py` 在任何导入之前设置它；Shadow 脚本启动的 Python 进程也设置它。生产启动不设置，行为不变。
2. 真实服务测试只从 `INTEGRATION_ENV_FILE` 指向的文件取连接信息（`tests/integration_env.py`）。仓库根目录的 `.env` 不会被打开。
3. 没有设置时，真实服务测试被跳过，计入“未执行”，不计入通过。设置 `INTEGRATION_REQUIRED=1` 后，缺少环境会失败，不再跳过。
4. 环境文件必须通过隔离检查，否则测试失败（不是跳过）：
   - 含 `INTEGRATION_ISOLATED=day104`；
   - PostgreSQL、Redis 主机是回环地址；
   - 库名以 `it_` 开头，且不是 `enterprise`、`postgres`、`day83_auth_shadow`；
   - PostgreSQL 端口不是 5432、55540，Redis 端口不是 6379、56390；
   - 文件不能是仓库根目录的 `.env`。
5. Redis 不使用 `FLUSHDB` / `FLUSHALL`。测试只写自己前缀的 key，按前缀 `SCAN` 后 `DEL`。

## 三、运行方式

```powershell
cd agent-python
.\.venv\Scripts\python.exe tests\run_day104_integration_env.py up      # 创建隔离的 PostgreSQL + Redis
$env:INTEGRATION_ENV_FILE = (Resolve-Path tests\_integration\it.env).Path
$env:INTEGRATION_REQUIRED = "1"
.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider -q -rfEs
.\.venv\Scripts\python.exe tests\run_day104_integration_env.py down    # 只删除这两个容器
```

`up` 做的事：

- 创建 `enterprise-agent-it-pg`（pgvector/pgvector:0.8.7-pg16，127.0.0.1:55600，库 `it_day104`）和 `enterprise-agent-it-redis`（redis:7.4.12-alpine，127.0.0.1:56400）。
- 数据放在 tmpfs，不创建也不删除 Docker volume。
- 密码随机生成，只写入 `agent-python/tests/_integration/it.env`（已加入 `.gitignore`）。
- 用生产同一份 `01-init.sh` 创建 `agent_app`、`agent_migrator` 等角色和 `agent`、`business` schema。
- 检查 `system_identifier` 与生产、Shadow 都不同。
- Docker 没有运行时，脚本直接停止并报告，不会自己启动 Docker。

迁移使用 `agent-python/migrations/` 的 001–007，由测试里的 `apply_migrations` 在隔离库里执行。授权迁移 `database/postgres/migrations/authorization/` 下的 006、007、009 没有在任何地方执行。

## 四、哪些测试需要真实服务

| 类别 | 文件 | 数据影响（均只在隔离库） |
|---|---|---|
| 迁移与基础 | `test_migration_command.py`、`test_thread_fence_postgres.py`、`test_infrastructure.py` | 执行迁移；删除 `thread_run`；加列 |
| 入库与检索 | `test_knowledge_ingest.py`、`test_vectorization.py`、`test_retrieval.py`、`test_hybrid_search_postgres.py`、`test_pgvector_eval_postgres.py`、`test_rag.py` | 插入并删除自己的文档；grant/revoke；加列 |
| 检查点与 RLS | `test_checkpoint_rls_postgres.py`、`test_fenced_saver_postgres.py`、`test_knowledge_qa_checkpoint_postgres.py` | 写入并删除自己的 thread；`disable row level security`、`drop policy`（应被拒绝） |
| Memory | `test_memory_postgres.py`、`test_memory_recall_postgres.py` | 创建并删除自己租户的记忆与审计 |
| Redis | `test_redis_thread_lock_redis.py`、`test_knowledge_qa_ticket_redis.py` | 只写自己前缀的 key |
| PostgreSQL + Redis | `test_knowledge_qa_lease_redis.py`、`test_knowledge_qa_multiprocess.py`（含子进程） | 租约、fence、检查点，按租户和前缀清理 |

默认不运行：`RUN_PGVECTOR_LIVE=1` 才会调用真实 SiliconFlow（`test_pgvector_eval_postgres.py` 的 1 个用例）。

需要授权 schema（`auth.*`）的真实 Grant 兑换测试不在隔离库里运行，它们由 Shadow 脚本覆盖（见下）。

## 五、Day100–102 Shadow 脚本与 Day103 预算

Day103 起，停机等待时间由 `app.core.runtime_budget` 计算：

```text
graph_wall    = Embedding + (Rerank 启用时) + Chat + SQL 预算 + 10s
required_wait = max(Java 超时, graph_wall + 15s)
```

显式设置的 `KNOWLEDGE_QA_WORKER_JOIN_SECONDS` 小于 `required_wait` 时，应用启动失败。旧脚本写死的 8、12、16、20 秒在默认的脚本环境（Embedding 4s、Chat 8s、SQL 预算 10s）下要求 47 秒，因此全部会被拒绝。

处理方式：

- 脚本不再写等待值，由应用按预算推导。`tests/shadow_budget.py` 读取与应用相同的环境变量，调用 `validate_runtime_budget`，脚本里没有重复的公式。
- `run_day100_shutdown.python_env` 不再接收固定等待。传入显式值时同样走 Day103 校验，不满足就抛 `IncompatibleWait`，不会等到 uvicorn 启动后才失败。
- `scenario_process` 在启动前按最终环境再校验一次；`drain` 的结果新增 `budget` 字段：`graph_wall_seconds`、`required_wait_seconds`、`worker_wait_seconds`、应用启动日志里的预算是否与脚本一致、实际停机耗时、进程是否退出。
- 非法配置仍被拒绝：Day103 脚本场景 C 的 5 种非法配置、`tests/test_runtime_budget.py`、`tests/test_shadow_budget.py` 都覆盖。
- 测试探针（`DAY103_RUNTIME_PROBE`、`DAY103_GRAPH_WALL_MS`）只能缩短总时限，没有放宽任何生产上限。

### 场景对照

没有场景被删除或合并。只改变了等待值来源，原场景的触发条件和断言不变。

| 脚本 | 场景 | 原等待 | 现在 | 覆盖关系 |
|---|---|---|---|---|
| `run_day100_shutdown.py` | C 消费前持有 | 12 | 推导 43 | 同场景，同断言 |
| | A 正常完成后停机 | 20 | 推导 47 | 同上 |
| | B 模型挂起时停机 | 12 | 推导 42 | 同上 |
| | D 节点内持有 | 16 | 推导 43 | 同上 |
| | E 两个租户，一个票据响应挂起 | 20 | 推导 47 | 同上 |
| | F 重复停机信号 | 16 | 推导 43 | 同上 |
| `run_day100_chat_hold.py` | b-chat | 12 | 推导 42 | 同上 |
| `run_day101_sql_timeout.py` | a、bg、c、d、e、h | 12 | 推导 47 | 同上 |
| | f 停机时语句超时 | 8 | 推导 47 | 同上 |
| `run_day102_db_budget.py` | a、d | 12 | 推导 47 | 同上 |
| | f 停机时语句超时 | 8 | 推导 47 | 同上；预算探针场景推导 39 |

这些场景里的请求都在几秒内结束，远小于旧等待值，所以推导出的更长等待不会改变它们的行为。这些脚本没有一个场景依赖“等待超时”本身。等待超时后连接池保持打开、有工作线程时拒绝关池，由单元测试 `test_knowledge_qa_worker_lifecycle.py` 覆盖；等待值的计算与拒绝由 `test_runtime_budget.py` 和 Day103 脚本场景 C 覆盖。

### 其他修正

- `run_day95_shutdown.psql` 指定 `encoding="utf-8"`，不再依赖控制台代码页（含中文 SQL 的脚本在 GBK 控制台下会写入失败）。
- Windows 工具输出（`netstat`、`taskkill`、`tasklist`）用 `errors="replace"` 解码，设置 `PYTHONUTF8=1` 不会再让清理步骤抛 `AttributeError` 而遗留后台线程。
- `run_day100_shutdown.call_python` 捕获停机时流被截断的 `IncompleteRead`，保留已收到的内容。
- `run_day103_runtime_budget.py` 不再传占位的 `join_seconds="0"`。
- Shadow 脚本启动的 Python 子进程显式设置 `PYTHONUTF8=1`、`PYTHONIOENCODING=utf-8`。脚本按 UTF-8 读取子进程日志并匹配中文标记（“模型 HTTP 总时限到达”等）；不设置时，日志按控制台代码页（GBK）写入，标记匹配不到，会误报 `budget_reached: false`、`close_after_workers: null`。
- `shutdown_report` 和各脚本里的 `drain` 等待 “Finished server process”，并按日志里的真实 uvicorn 进程号判断退出（venv 的 `python.exe` 启动器会先于真实进程退出）。

### 生产环境快照（`production_snapshot`）

原来的 `run_day95_shutdown.production_snapshot` 会读取仓库根目录 `.env`，再只读连接生产库取计数。这违反“不读取生产凭据、不连接生产库”的约束，已替换：现在只调用 `docker inspect` 读取三个生产容器（postgres、redis、minio）的 ID、启动时间、重启次数和状态，不读 `.env`，不连接任何数据库。Day96–103 的脚本都从 `run_day95_shutdown` 导入，因此一并生效。

- 披露：替换之前，Day104 内运行 Shadow 脚本时旧快照代码执行过约 9 次只读连接，只做 `select count(*)` 一类查询，没有写入，口令没有输出。
- 新快照只能证明容器没有重建、重启或停止，不能证明库内数据没变。库内数据没有变化的证据是：本次任务没有任何指向生产库的连接或写入路径。
- `run_day93_shadow.py`、`run_day94_shutdown.py` 仍保留旧快照实现（自带 `production_snapshot`），Day104 没有运行它们。重跑前应先替换。

### 尚未更新的旧脚本

`run_day95_shutdown.py`、`run_day96_shutdown.py`、`run_day97_shutdown.py`、`run_day98_shutdown.py`、`run_day99_grant_loss.py` 仍自带固定的等待值（8 或 20 秒）。它们不在 Day104 范围内，没有重新运行。按 Day103 规则，在默认模型超时下这些值会被拒绝启动。需要重跑它们之前，应先改成 `shadow_budget.derive_worker_wait`。

## 六、已知限制

- 隔离库没有授权 schema，涉及 `auth.*` 的 Grant 兑换与 Memory Recall 同事务的真实路径只在 Shadow 脚本里运行。
- 普通 `pytest`（不设置 `INTEGRATION_ENV_FILE`）会跳过约 100 个真实服务用例，它们是“未执行”，不是“通过”。
- Shadow 脚本使用现有 `day83_auth_shadow`：它们只插入自己的会话和请求记录，不迁移、不清理，但会改动该库的角色口令。
