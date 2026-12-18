# TXT 支持：隔离数据库集成测试环境核查

核查时间：2026-12-17 10:26（Asia/Shanghai）

本次只读查看仓库定义、环境文件中的非秘密字段，以及已有容器的名称、状态、镜像和挂载类型。没有启动或停止容器，没有连接数据库，没有执行迁移或测试，没有读取或记录密码。

## 结论

**暂时不能进入集成测试。**

仓库里已经定义了一套与 `day119accept` 分开的一次性 PostgreSQL/Redis 环境，对应环境文件也存在。当前 PostgreSQL 容器处于退出状态，数据目录是 tmpfs，停止后不能把库当成仍然可用。本进程也没有设置 `INTEGRATION_ENV_FILE`。

唯一缺少的必要条件：一个正在运行、并且数据目录已经完成初始化的 `enterprise-agent-it-pg`。在它恢复运行之前，不能安全执行 `ingestion_db` 测试。

## 1. 现有隔离测试库的客观证据

专用环境由 `agent-python/tests/run_day104_integration_env.py` 定义，不是 `deploy/docker-compose.stack.yml` 里的服务，也没有 Compose project。

| 项 | 设计值 | 本次看到的实例 |
| --- | --- | --- |
| PostgreSQL 容器 | `enterprise-agent-it-pg` | 存在，`be48c5c7f098`，状态 `exited`，已退出约 10 天 |
| 镜像 | `pgvector/pgvector:0.8.7-pg16` | 与设计一致 |
| 地址 | `127.0.0.1:55600` | 端口绑定仍记录为 `127.0.0.1:55600->5432` |
| 数据库 | `it_day104` | 环境文件中的 `POSTGRES_DB=it_day104` |
| 管理角色 | `it_admin` | 环境文件中的 `POSTGRES_ADMIN_USER=it_admin` |
| 数据目录 | 容器 tmpfs `/var/lib/postgresql/data` | inspect 确认是 tmpfs，不是命名卷 |
| 初始化脚本 | 只读绑定 `tests/_integration/init` | inspect 确认绑定到 `/docker-entrypoint-initdb.d` |
| 标签 | `enterprise-agent.purpose=day104-integration` | 容器标签一致 |
| Redis | `enterprise-agent-it-redis`，`127.0.0.1:56400` | 存在，`588c1daf231d`，同样 `exited` |
| 环境文件 | `agent-python/tests/_integration/it.env`，已在 `.gitignore` | 文件存在，含 `INTEGRATION_ISOLATED=day104` |

`database/postgres/init/01-init.sh` 在该库初始化时创建 `vector` 扩展，并创建非超级用户 `agent_migrator`、`agent_app`。`agent` schema 归 `agent_migrator` 所有。`agent_app` 获得连接、schema 使用，以及后续由迁移角色建表时的增删改查默认权限。两个角色都是 `NOSUPERUSER`，不能建库或建角色。

本次没有查询 `pg_extension`，因此没有在退出的实例上重新确认 pgvector 版本。镜像和初始化脚本都要求安装 `vector`。

当前 shell 的 `INTEGRATION_ENV_FILE` 未设置。文件本身可以指向这套环境，路径是上面的 `it.env`。测试只接受该变量指向的文件，不读取仓库根目录 `.env`。

## 2. 与 day119accept 的隔离证据

| 项 | 集成环境 | day119accept |
| --- | --- | --- |
| 容器 | `enterprise-agent-it-pg`，已退出 | `day119accept-postgres-1`，本次仍在运行 |
| 编排 | `docker run`，无 Compose project | Compose project `day119accept` |
| 端口 | `127.0.0.1:55600` | `127.0.0.1:55721` |
| 数据库名 | `it_day104` | `day119_accept` |
| 数据目录 | tmpfs | 命名卷 `day119accept_postgres-data` |
| 标签 | `day104-integration` | 无该标签 |

`tests/integration_env.py` 另外要求：`INTEGRATION_ISOLATED=day104`、主机必须是本机回环、数据库名必须以 `it_` 开头，并拒绝 `enterprise`、`postgres`、`day83_auth_shadow` 以及端口 `5432` 和 `55540`。`day119_accept` 不以 `it_` 开头，因此现有校验会直接失败，不会连到验收库。

端口 `55721` 没有写进拒绝列表。隔离不依赖这一条，而依赖数据库名前缀、隔离标记，以及上面这组独立容器和端口。把环境文件改成指向验收端口，同时伪造一个 `it_` 库名，不在本次允许的配置里，本次也没有这样的文件。

同机还停着 `day105`、`day107`、`day108`、`day109` 的其他测试容器。它们使用别的端口和标签，不是 `ingestion_db` 的指定目标。

## 3. 测试 fixture 的副作用

`ingestion_db` 在 `agent-python/tests/test_knowledge_pipeline.py`。只有设置了可用的 `INTEGRATION_ENV_FILE` 才会连接；否则跳过。连接成功后，fixture 调用 `apply_migrations`，把 `agent-python/migrations` 里尚未记录的版本应用到目标库，其中包括 009。它不删除库、不重建卷、不执行 truncate。

使用该 fixture 的测试有两个：

- `test_pdf_docx_and_txt_are_stored_in_pgvector_once`
- `test_vector_update_failure_rolls_back_and_retry_keeps_one_document`

结束后按本次生成的 `tenant_id` 和 `file_id` 删除 `knowledge_ingestion` 与 `knowledge_document`。chunk 因外键 `ON DELETE CASCADE` 一起删除。这只删除测试自己插入的行。

第二个测试会临时撤销 `agent_app` 对 `agent.knowledge_chunk` 的 `UPDATE`，并在 `finally` 中授权回来。这是整个测试库上的角色权限变化，不是单行数据变化。进程在恢复前中断时，该权限会留下被撤销的状态。

`run_day104_integration_env.py down` 只删除带 `day104-integration` 标签的那两个容器，并删除 `it.env`。它不删除 Docker 命名卷，也写明不触碰其他容器。本次没有执行 `up`、`status` 或 `down`。

## 4. 迁移 009 的执行风险

`009_txt_knowledge_document.sql` 由 `agent_migrator` 执行。`apply_migrations` 拒绝超级用户，也拒绝用 `agent_app` 执行。每个迁移文件在一个事务内跑完，成功后才写入 `agent.schema_migrations`。版本已存在时跳过该文件，所以重复调用迁移器不会再次执行 009。

SQL 本身不能单独重复执行：`ADD COLUMN` 和 `ADD CONSTRAINT` 都没有 `IF NOT EXISTS`。中途失败会随事务回滚，版本号不会记下。

其他风险：

- `ALTER TABLE` 会锁 `agent.knowledge_document`，并扫描现有行来校验新的 CHECK。
- 新约束要求 TXT 行有 `utf-8`、`utf-8-sig` 或 `gb18030`，PDF/DOCX 行的 `source_encoding` 必须为空。现有 PDF/DOCX 在加列后得到空值，能够满足约束。若表中已经有其他 `file_type`，或 PDF/DOCX 行被写成非空编码，迁移会失败。
- 它依赖 001 中的约束名 `knowledge_document_file_type_check`。名称不同则 `DROP CONSTRAINT` 失败。
- 009 不修改 RLS、租户策略、chunk 表或文件唯一索引。
- 没有向下迁移脚本。

这些是源码上的执行条件。本次没有对任何库执行 009，也没有查询 `day119accept` 里是否已经有该列。

## 5. 现有用例能验证什么

`test_pdf_docx_and_txt_are_stored_in_pgvector_once` 在迁移后的库中实际入库三类文件，并用假的 Embedding 客户端写向量。它会检查：

- TXT 文档 `file_type=txt`，`source_encoding=gb18030`，正文包含预期中文。
- TXT chunk 序号连续，`SqlContractText` 只能按当前租户和文件读到这些 chunk，另一租户读到空列表。
- 用其他租户查询同一文件时文档数为 0。知识表启用了强制 RLS，策略比较 `app.tenant_id`。
- 同一租户的新 PDF、DOCX 可以入库并生成与 chunk 数量一致的 1024 维向量。
- 同一 PDF 再次处理不会新增第二份文档。

它没有查询 `knowledge_chunk.metadata`。入库代码会把 `file_type` 和 `source_encoding` 写入该 JSON，但这个集成测试不断言 chunk 元数据。

它也没有保留一份 009 之前的历史行再迁移。PDF/DOCX 兼容只体现在迁移完成后新写入的 PDF/DOCX 仍可入库，以及约束允许这两类旧行的编码为空。

## 6. 当前能否执行

不能。环境定义、隔离标记和未提交的环境文件都存在，但 PostgreSQL 没有在运行。tmpfs 上的数据随容器停止消失，不能把 10 天前的退出容器当作一份已初始化的测试库。

本次因此没有设置 `INTEGRATION_ENV_FILE`，没有启动容器，也没有运行集成测试。
