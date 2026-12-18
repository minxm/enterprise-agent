# TXT 合同审查支持：PostgreSQL / pgvector 数据库集成测试

验收时间：2026-12-17 10:50（Asia/Shanghai）

本次只连接已恢复的独立测试库 `it_day104`，执行项目现有迁移入口，并运行 TXT 入库相关的 `ingestion_db` 测试。没有部署服务，没有调用真实模型，没有连接验收库。

## 结论

**通过**：可以进入 TXT 受控部署准备。

迁移 001–009 已在 `it_day104` 执行完成。UTF-8、UTF-8 BOM 和 GB18030 的文档类型、`source_encoding`、chunk 元数据都已写入。非法编码、空文件、纯空白、控制字符和超长文本在解析阶段失败，没有入库。向量写入和同租户检索通过，跨租户不可见。PDF 与 DOCX 仍按原类型入库，编码字段为空。测试结束后，本次写入的文档、chunk 和入库任务行都已删除。

本次没有因此部署，也没有调用真实模型。

## 1. 实际连接的数据库及隔离证据

执行迁移前核对：

| 项 | 结果 |
| --- | --- |
| 容器 | `enterprise-agent-it-pg`，状态 `running` |
| 容器 ID | `be48c5c7f098b26ff89ff5e60088c07c8e78c4b0442e9abc142fb6c3907f9b92`，与恢复报告一致 |
| 镜像 | `pgvector/pgvector:0.8.7-pg16` |
| 宿主机端口 | `127.0.0.1:55600 -> 5432` |
| 容器内连接 | `current_database()=it_day104`，服务器端口 5432，版本 PostgreSQL 16.15 |
| pgvector | 0.8.7 |
| 环境文件 | `agent-python/tests/_integration/it.env` 存在 |
| 隔离标记 | `INTEGRATION_ISOLATED=day104` |
| 非秘密目标 | `POSTGRES_HOST=127.0.0.1`，`POSTGRES_PORT=55600`，`POSTGRES_DB=it_day104` |
| 迁移前记录表 | `agent.schema_migrations` 不存在，适合按 001–009 完整执行 |

`tests/integration_env.py` 只读取进程环境变量 `INTEGRATION_ENV_FILE`，不读取仓库根目录 `.env`。文件必须带 `INTEGRATION_ISOLATED=day104`，主机必须是回环地址，库名必须以 `it_` 开头，并拒绝 `enterprise`、`postgres`、`day83_auth_shadow` 以及端口 5432 和 55540。`day119_accept` 不满足 `it_` 前缀。测试进程设置了 `INTEGRATION_REQUIRED=1` 和 `AGENT_DISABLE_DOTENV=1`，因此缺文件会失败，而不是连到别的库后跳过。没有修改 `it.env`。

迁移脚本在调用 `apply_migrations` 前再次核对主机、端口、库名和隔离标记。连接后的 `current_database()` 仍是 `it_day104`。

## 2. 迁移执行版本及结果

入口是 `app.persistence.migrate.apply_migrations`。全新库上新执行 9 个版本，每个文件一个事务，并写入 `agent.schema_migrations`。没有改历史迁移文件，也没有手改记录表。

| 版本 | 名称 |
| --- | --- |
| 001 | knowledge |
| 002 | chunk_embedding |
| 003 | chunk_bigram |
| 004 | langgraph_checkpoint |
| 005 | memory |
| 006 | thread_run |
| 007 | checkpoint_rls |
| 008 | knowledge_ingestion |
| 009 | txt_knowledge_document |

核对结果：

- `agent.knowledge_document.source_encoding` 类型为 `text`。
- 约束 `knowledge_document_file_type_check` 与 `knowledge_document_source_encoding_check` 已存在。
- `agent.knowledge_chunk.embedding` 为 `public.vector(1024)`，pgvector 0.8.7。
- chunk 索引与项目迁移一致：主键、`(document_id, chunk_index)` 唯一约束、`knowledge_chunk_tenant_document_idx`、`knowledge_chunk_content_bigram_idx`。现有迁移没有另建向量近似索引，检索使用 pgvector 的余弦距离运算符。
- `knowledge_document` 与 `knowledge_chunk` 均启用并强制 RLS，策略名都是 `tenant_isolation`。009 没有改这些策略。

测试 fixture 会再次调用同一入口。结束后记录表仍是这 9 个版本。

## 3. TXT 编码测试结果

`test_txt_source_encodings_are_stored_and_invalid_text_is_not_persisted` 通过真实解析和入库：

| 输入 | 结果 |
| --- | --- |
| UTF-8 中文合同文本 | `ready`，`source_encoding=utf-8` |
| UTF-8 BOM，正文后带换行 | `ready`，`source_encoding=utf-8-sig`。入库 chunk 按现有分块规则去掉首尾空白，保存的正文是「合同正文。」 |
| GB18030 中文合同文本 | `ready`，`source_encoding=gb18030` |
| 非法字节，以及 BOM 后跟非法字节 | `failed`，错误为「TXT 编码无法识别，请另存为 UTF-8 或 GB18030 后重试」，文档行数 0 |
| 空文件 | `failed`，错误为「文档解析失败」，文档行数 0 |
| 纯空白 | `failed`，错误为「TXT 文件为空或只包含空白字符」，文档行数 0 |
| 含控制字符 | `failed`，错误为「TXT 文件包含不支持的控制字符」，文档行数 0 |
| 超过 100000 字符 | `failed`，错误为「TXT 文本超过处理长度限制」，文档行数 0 |

成功写入的文本中没有 U+FFFD 替换字符。拒绝项都停在解析阶段，没有写成文档或 chunk。

## 4. 文档、编码字段和 chunk 元数据持久化结果

两条测试都读取 `agent.knowledge_document.file_type`、`source_encoding`，以及 `agent.knowledge_chunk.metadata`：

- TXT 文档类型为 `txt`，编码与解析结果一致。
- 每个 chunk 的 `metadata.file_type` 和 `metadata.source_encoding` 与文档一致。
- chunk 正文包含对应原文。原有 GB18030 用例还确认 chunk 序号连续，并且审查读取到的 chunk 正文包含在已存文本中。
- PDF 文档类型为 `pdf`，DOCX 为 `docx`，两者 `source_encoding` 为 NULL。chunk 元数据中的文件类型分别为 `pdf`、`docx`，编码字段为 NULL。

这次为上述核对补充了测试，没有改解析、入库或约束判断。

## 5. 向量入库与检索结果

成功入库的 TXT、PDF、DOCX 都满足向量行数等于 chunk 行数，维度为 1024。

UTF-8 文档通过现有 `VectorRetriever.search` 按文档检索，命中的 chunk 属于该文档，相似度为 1。检索使用测试里的假嵌入客户端，没有调用外部模型。

## 6. RLS 和租户隔离结果

- 用其他租户身份查询同一 TXT 文件，`knowledge_document` 可见行数为 0。
- `SqlContractText.load_chunks` 在本租户能读回全部 chunk。其他租户调用时，查询不到行，并按现有阅读器约定抛出「知识入库尚未完成」。没有返回原文。
- 其他租户的向量检索结果为空列表。

目录查询确认两张知识表仍是强制 RLS。

## 7. PDF/DOCX 兼容性测试结果

`test_pdf_docx_and_txt_are_stored_in_pgvector_once` 通过。PDF 与 DOCX 各入库一份，正文可回读，向量维度 1024。同一 PDF 再次提交复用原文档，attempt 仍为 1。TXT 与这两种格式放在同一次流水线中，没有改变它们的类型和空编码。

## 8. 测试数量

只运行这两个 `ingestion_db` 测试：

- 通过 2
- 失败 0
- 跳过 0
- 同文件中另有 25 个用例未选中，没有执行

第一次执行时，跨租户阅读器的断言以及 BOM 正文断言与现有行为不一致，两条都失败。修正的是测试断言，随后重新执行，两条通过。没有为失败改业务代码，也没有手工补数据。

## 9. 失败说明

最终没有未解决的失败。

中间失败不影响 TXT 功能判断：

- 其他租户调用 `load_chunks` 时，阅读器在零行结果上抛出「知识入库尚未完成」，而不是返回空列表。SQL 层已经看不到文档。测试改为断言这个错误。
- UTF-8 BOM 样本的换行在分块时被去掉首尾空白，chunk 中保留「合同正文。」。编码仍记录为 `utf-8-sig`。测试改为断言这段正文。

## 10. 验收库未被连接或修改的证据

验收容器在迁移和测试前后都是：

| 项 | 值 |
| --- | --- |
| 名称 | `day119accept-postgres-1` |
| ID | `7f1d1e8f1350508fb91ecfb3c06cba5bdc89929c578b8ca3da96183ab01b0970` |
| 状态 | `running` |
| 启动时间 | 2026-12-17 09:50:42（Asia/Shanghai），测试后未变化 |
| 端口 | `127.0.0.1:55721` |

本次连接只使用 `127.0.0.1:55600` / `it_day104`。没有启动、停止或重建验收容器，没有执行 Compose 清理，没有删除卷。

测试容器 ID 和启动时间也未变，仍是 `be48c5c7f098`、10:35:08 启动。

## 11. 源码和测试代码改动

业务源码、迁移文件、Compose、`it.env` 都没有修改。

测试只改了 `agent-python/tests/test_knowledge_pipeline.py`：

- 入库结果多读取 chunk `metadata`，并核对文件类型与编码。
- 新增 UTF-8、UTF-8 BOM、GB18030、非法输入和向量检索用例。
- 跨租户阅读改为断言现有的「知识入库尚未完成」错误。

清理只删除本次测试自己的 `knowledge_ingestion` 和 `knowledge_document` 行，chunk 随文档级联删除。结束后以管理角色统计：文档 0、chunk 0、入库任务 0。迁移记录仍为 9 条。

没有提交或推送 Git。
