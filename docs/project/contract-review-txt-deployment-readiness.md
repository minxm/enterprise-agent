# V1.0 收尾：TXT 支持受控部署前核查

核查时间：2026-12-17 13:45（Asia/Shanghai）

隔离环境：Compose 项目 `day119accept`。本次只核对运行中的镜像、容器和验收库结构，没有构建镜像，没有重建或重启容器，没有执行迁移，没有上传文件，没有调用模型，没有提交 Git。

## 结论

**不需要再做一次 TXT 受控部署。** 工作区里的 TXT 业务代码已经在 `day119accept` 的 Python、Java 和前端中运行，迁移 009 也已经记在 `day119_accept`。再构建一次只会重启现有服务，不会带来新的 TXT 能力。

尚未做的是验收库上的端到端使用：目前知识文档里没有 `txt` 行。那是一次真实上传和审查验收，不是部署缺口。

`docs/project/contract-review-txt-support.md` 第 3 节和第 6 节仍写着“迁移未应用到任何数据库、运行容器未更新”。那是实现当时的记录。隔离测试库 `it_day104` 和验收库此后都已经有 009。以本次核对为准。

## 1. 工作区与应进入镜像的文件

HEAD 是 `5442ee1`。TXT 实现在其父提交 `0553a7e`（2026-12-16 15:02，Asia/Shanghai）。

未提交的内容不进入运行镜像：

| 路径 | 与运行镜像的关系 |
| --- | --- |
| `agent-python/tests/test_knowledge_pipeline.py` | 测试，Python 镜像不复制 `tests` |
| `docs/project/contract-review-txt-*.md`、DOC 决策文档 | 文档，不进入镜像 |
| `.gitignore` | 不进入镜像 |

下列业务文件的工作区 SHA-256 与正在运行的 Python 容器一致：

| 文件 | SHA-256 |
| --- | --- |
| `app/documents/extract.py` | `8d2c17f265eae4df01aea196f3cf47d88bc33bd14444e15f5b57e26e4b4aebc9` |
| `app/clients/java_backend/file_client.py` | `34377b030e47e898ec7f5d169d3bb9b324a911dfeff6d519abad64e8566f3e0e` |
| `app/knowledge/ingest.py` | `0962a04c650ed32f897daf59c33ecc963fa8359cf6e6e58b13d48dcf69cca98a` |
| `app/knowledge/pipeline.py` | `0ec1315f62dd846a625e03da4c4ea8508d996aee2dbc9868c3e550599aaa96a3` |
| `migrations/009_txt_knowledge_document.sql` | `c7e99313404f27bd16470a4b4839e88b4f364f610b649c83f7aaedf2cf3e4c23` |

`model_review.py` 仍是批次诊断部署时的 `4b2b4870d336ad241c423d92afa2e1de327f62d24b4bc909bd56b9561deee03e`。摘录核验规则没有为 TXT 另改。

## 2. 运行中的服务

| 服务 | 容器 | 状态 | 本次是否改动 |
| --- | --- | --- | --- |
| Python | `fa63d2772fb3`，镜像 `b3e44c8cffed`，2026-12-17 09:52 启动 | 运行中，`APP_ENV=prod` | 否 |
| 前端 | `ce22a1bf4955`，镜像 `d9bd5d9636be`，产物 `index-DP_1jW-V.js` | 运行中 | 否 |
| Java | `791bfa16c3f0`，镜像 `192b3fad1b9a`，2026-12-16 15:04 构建 | 运行中 | 否 |
| PostgreSQL | `7f1d1e8f1350`，`127.0.0.1:55721`，库 `day119_accept` | 运行中，启动时间未变 | 否 |
| agent-migrate | `day119accept-agent-migrate-1` | 退出码 0，结束于 2026-12-16 15:04:36 | 否，没有重新启动 |

Python 在 2026-12-17 09:52:17 的启动日志是「agent schema 兼容，未执行迁移」。生产进程只核对版本，不执行 SQL。这与 Compose 里 `APP_ENV=prod`，以及 `prepare_database` 在生产环境只调用 `assert_schema_ready` 一致。

前端包 `index-DP_1jW-V.js` 含有 `GB18030` 和「DOC 当前仅支持存档」。

Java 镜像里的 `FileTypes.class` 含有 `GB18030`、「TXT 内容无效」和 `text/plain`。该镜像构建于 15:04:18，比 TXT 提交 `0553a7e` 晚约两分钟，因此这次构建已经带上 TXT 上传校验。

## 3. 验收库迁移

只读查询 `day119_accept`，没有改数据。

`agent.schema_migrations` 已记录 001 到 009，其中 009 的名称是 `txt_knowledge_document`。

`knowledge_document_file_type_check` 允许 `pdf`、`docx`、`txt`。`source_encoding` 列类型为 `text`。`knowledge_document_source_encoding_check` 存在。

2026-12-16 15:04 结束的 `agent-migrate` 日志是「agent schema 迁移完成，新执行 1 个版本」。日志没有打印版本号。结合当时新镜像里的迁移文件和现在目录中的 009，这一次新执行的就是 009。之后的 Python 启动没有再执行迁移。

当前知识文档按类型计数：`pdf` 12 行，`docx` 1 行，没有 `txt` 行。现有 PDF/DOCX 记录还在。因为还没有 TXT 知识行，此时若只回滚应用代码，不需要先删除 TXT 入库数据。数据库约束本身没有向下迁移脚本，不建议为了回滚去改这条已经生效的约束。

## 4. 已有测试不能代替验收库端到端

隔离库 `it_day104` 上，迁移 001–009 和两条 `ingestion_db` 测试已经通过，见 `docs/project/contract-review-txt-database-integration.md`。那次没有连接 `day119_accept`。

因此可以确认解析、编码、chunk 元数据、向量和租户隔离在独立库上成立。还不能据此说验收环境已经用一份真实 TXT 合同走过 Java 上传、票据读取、入库状态和审批报告。验收库里的零条 TXT 记录说明这条使用路径还没有发生。

DOC 仍是仅存档。这与 `docs/project/contract-review-doc-format-decision.md` 的结论一致，不属于 TXT 部署的未完成项。

## 5. 如果将来要重新部署，顺序是什么

当前不需要执行。记录顺序，避免以后把生产进程当成迁移器：

1. 先用含有 009 的 Python 镜像运行一次性的 `agent-migrate`。它执行 `python -m app.persistence.migrate`，并且会跳过已记录的版本。
2. 确认 `schema_migrations` 已包含 009 之后，再启动 `APP_ENV=prod` 的 Python。新进程若发现 009 缺失，会在启动检查失败，不会自己补迁移。
3. Java 与前端只在对应主源码或页面文案变化时才需要新镜像。本次两者都已经包含 TXT 行为。

不要用 `docker compose down`、删除卷或全局清理来“顺便”部署。

## 6. 本次没有执行的操作

- 没有 `docker build`，没有 `compose up`，没有重启 Python、Java、前端、PostgreSQL、Redis 或 MinIO。
- 没有再次启动 `agent-migrate` 或 `business-migrate`。
- 没有对 `day119_accept` 或 `it_day104` 执行迁移、写入或删除。
- 没有运行 pytest，没有上传 TXT，没有创建审批，没有调用真实模型。
- 没有提交或推送 Git。
