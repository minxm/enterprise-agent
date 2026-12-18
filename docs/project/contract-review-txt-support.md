# V1.0：TXT 合同文件智能审查支持

## 1. 修改文件和原因

### Python Agent

- `agent-python/app/documents/extract.py`：在既有解析入口增加 TXT 解析。支持严格 UTF-8、UTF-8 BOM、GB18030 解码，规范换行，拒绝空白、不可解码、控制字符及超长文本。PDF/DOCX 的解析分支没有改变。
- `agent-python/app/clients/java_backend/file_client.py`：允许 Java 内部文件读取客户端传递 TXT 原始字节，原有文件 ID、租户、合同 ID、SHA-256 校验不变。
- `agent-python/app/knowledge/pipeline.py`：把 TXT 编码、空白、长度和控制字符错误映射为用户可读的入库失败原因；失败仍停止在解析阶段，不进入向量化或合同审查。
- `agent-python/app/knowledge/ingest.py`：沿用原有解析、分块和持久化流程；保存来源类型 `txt`、实际采用的 `source_encoding` 及原始字节 SHA-256。chunk 元数据包含来源类型和编码。
- `agent-python/migrations/009_txt_knowledge_document.sql`：新增独立 agent-schema 迁移，允许知识文档类型 `txt`，并新增来源编码列及约束。历史 `001`–`008` 未修改。

### Java 和前端

- `backend-java/src/main/java/com/example/enterprise/file/FileTypes.java`：TXT 上传内容校验从仅 UTF-8 扩展为严格 UTF-8/UTF-8 BOM/GB18030；TXT MIME 改为不声明固定 charset 的 `text/plain`。无效 TXT 返回可理解的编码提示。
- `backend-java/src/test/java/com/example/enterprise/file/FileRulesTest.java`：增加 BOM、GB18030、空/非法编码和安全错误文本测试。
- `frontend/src/contracts/review.ts`：将 TXT 纳入可入库和审查类型判断，格式判断忽略扩展名大小写。
- `frontend/src/pages/contracts/detail.tsx`：让 TXT 附件显示入库状态和入库操作；继续明确 DOC 仅支持存档。
- `frontend/src/pages/contracts/index.tsx`：上传能力提示说明 PDF/DOCX/TXT 可审查、DOC 仅存档，并标出 TXT 编码和字符上限。
- `frontend/src/contracts/review.test.ts`、`frontend/src/contracts/upload.test.ts`：覆盖 TXT 审查入口和上传类型提示行为。
- `agent-python/tests/test_extract.py`、`agent-python/tests/test_knowledge_pipeline.py`、`agent-python/tests/test_contract_review_model.py`：增加编码、失败状态、共享入库链路、隔离数据库路径及严格摘录的测试。

## 2. TXT 编码和文本边界

TXT 解析策略为：

1. 有 UTF-8 BOM 时使用严格 `utf-8-sig` 解码；BOM 被去除，BOM 后出现非法字节立即失败，不回退猜测其他编码。
2. 无 BOM 时先严格尝试 UTF-8；只有 UTF-8 解码失败时才严格尝试 GB18030。
3. 两种编码都失败时返回“TXT 编码无法识别，请另存为 UTF-8 或 GB18030 后重试”。所有解码器均使用 strict 行为，没有 `ignore`、`replace` 或静默删字符路径。
4. CRLF 和单独 CR 统一成 LF；允许 TAB、换行和换页，拒绝 NUL 及其他控制字符。全空白内容失败，不会进入分块或模型调用。
5. 继续遵循现有 20 MiB 原始文件上限，额外将解码后的 TXT 正文限制为 100,000 字符。超限在解析阶段明确报错。

Python `DocumentExtractionResult.source_encoding` 返回本次实际使用的 `utf-8`、`utf-8-sig` 或 `gb18030`。成功入库后，该值保存在 `agent.knowledge_document.source_encoding`，并复制到各 chunk 的元数据。原始文件 checksum 仍按 Java 提供的原始字节计算，不因 BOM 或换行规范化改变。

没有 BOM 且字节严格符合 UTF-8 时按 UTF-8 处理；纯文本文件本身不携带可验证 charset 声明，因此这里采用 UTF-8 优先的确定性规则，只有 UTF-8 严格解码失败才选择 GB18030。没有使用概率性、可丢字符的解码器。

## 3. 知识库类型和迁移

现有 `agent.knowledge_document_file_type_check` 只允许 PDF/DOCX。迁移 `009_txt_knowledge_document.sql`：

- 将允许值扩展为 `pdf`、`docx`、`txt`。
- 新增可空 `source_encoding` 列。既有 PDF/DOCX 行保持 NULL；TXT 行必须记录支持范围内的编码，PDF/DOCX 行必须为 NULL。
- 不改表的 RLS、租户约束、文件唯一索引、chunk 表和历史数据。

Python 迁移策略沿用 `app/persistence/migrate.py`、`agent.schema_migrations` 和现有迁移锁，不建立第二套迁移工具。新生产版本会通过 schema guard 要求 009 已应用；本次没有运行迁移。开发环境启动会沿用仓库已有的自动迁移机制，因此当前运行中的服务不会因这次源码修改自动获得 TXT 能力。

升级影响：DDL 扩宽 CHECK 并增加一列，不重写现有数据；执行期间仍需评估 agent 表上的短时 DDL 锁和约束校验扫描。兼容旧 PDF/DOCX 行。旧应用回滚后可继续处理 PDF/DOCX，但旧代码不支持新 TXT 文档。仓库没有自动向下迁移；若要恢复旧约束，必须先处理 TXT 知识文档及其 chunk/embedding 数据，删除会丢失 TXT 入库记录，因此推荐保留向前迁移并回滚应用代码，而非回滚数据库结构。

**迁移状态：文件已新增，未应用到任何数据库。** 新代码发布到需要现有数据库的环境前，必须先按既有迁移操作流程执行 009；本任务未部署或重启服务。

## 4. 原文摘录核验

没有修改 `app/agents/contract_review/model_review.py` 的校验规则，也没有修改 `chunk_text`。审查仍按 `SqlContractText` 查询当前租户、当前任务文件 ID 的知识 chunk；每条风险必须通过对应 `chunk_id`、`chunk_index` 和同一 chunk 内容的连续子串核验。相邻 chunk、其他文件或其他租户内容均不能为该摘录提供依据。

TXT 解码并进行换行规范化后的文本是现有分块和模型提示词的输入；模型风险必须与该分块文本逐字匹配。规范化没有放宽 `original_text` 匹配，也没有跨 chunk 或跨文件搜索。测试覆盖从带 BOM TXT 解析、实际分块到 Mock 模型输出，并确认错误 chunk ID 上的摘录进入关键词降级而不作为模型风险。

## 5. 测试结果

2026-12-17 复核。实现已在工作区中，本次没有改业务源码，也没有对 `day119accept` 执行迁移。

- Python：`test_extract.py`、`test_contract_review_model.py`、`test_knowledge_pipeline.py`，排除会连接数据库的用例后 **71 passed，1 deselected**。覆盖 UTF-8、BOM、GB18030、非法字节、空白、控制字符、20 MiB 文件限制、100,000 字符限制、用户可读错误、TXT 文件客户端、分块/Embedding 控制流、PDF/DOCX 原有解析，以及 Mock 模型下 TXT 分块的原文摘录核验。
- 依赖 `ingestion_db` 的 PostgreSQL/pgvector 用例 **1 skipped**。原因是没有设置 `INTEGRATION_ENV_FILE`。该 fixture 会调用 `apply_migrations`。当前没有一份已声明隔离、且不是 `day119_accept` 的测试库，因此没有运行。这不能当作数据库验收。
- 前端 Vitest：`review.test.ts`、`upload.test.ts`、`knowledge.test.ts` **22 passed**。
- Java：`FileRulesTest` **5 passed**，覆盖 UTF-8 BOM、GB18030、空文件和非法 TXT。Maven 只编译了本机 `backend-java/target`，没有重启或部署正在运行的服务。
- 未发起审批，未调用真实模型，未修改运行中的容器或数据卷。

## 6. 尚未完成事项和风险

1. 必须在经确认的隔离数据库/验收环境中执行 agent migration 009，并运行 PostgreSQL/pgvector 集成测试；本任务没有执行。
2. Python 新代码与 009 迁移部署后，才可端到端验收上传 TXT、实际 Java 文件票据读取、知识入库状态、审批报告持久化和前端状态。当前运行容器未更新。
3. 当前实施只支持 TXT，不支持 DOC；DOC 仍为仅上传存档。
4. 实际编码按 UTF-8 优先、失败后 GB18030 回退；无 BOM 的纯文本没有 charset 元数据，实际被采用的解码器会被记录，但原始制作者指定的意图无法从字节本身验证。

