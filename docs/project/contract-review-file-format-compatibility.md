# 合同审查文件格式兼容性调查

## 调查范围与结论

本次只读检查前端上传、Java 文件存储与合同版本、Java 入库/审批接口、Python 文件读取与解析、知识入库、分块/向量/RAG、风险摘录核验及现有测试源码。未修改业务源码、配置或数据库；未执行测试、迁移、真实模型调用、审批创建、容器操作或服务重启。未读取运行环境密钥或合同原文。

核心原因是：**上传支持代表原文件可存入对象存储，不代表 Agent 已实现该格式的文本提取和审查能力。** 上传 UI、Java 文件类型识别接受 PDF/DOCX/DOC/TXT；知识入库与审查前端只开放 PDF/DOCX，Python 文件客户端和解析器也只接受 PDF/DOCX。Java 审查创建接口没有单独的扩展名白名单，而是依赖“该版本文件已完成知识入库”的门槛。

| 格式 | 上传 | 解析和审查入口 | 完整审查链路现状 | 主要阻断 | 最小实施方向 | 现有测试覆盖（仅源码检查，未运行） |
|---|---|---|---|---|---|---|
| PDF | 支持 | Python `pypdf`；前端允许 | 支持有文本层且未加密的 PDF | 扫描件无 OCR；加密或无可提取文本会失败 | 保持现状，清楚提示无文本层/加密文件不可处理 | Java 验证 PDF 类型；Python 有 PDF 提取、损坏、加密、空文本测试；入库集成覆盖 PDF |
| DOCX | 支持 | Python `python-docx`；前端允许 | 支持正文段落和正文表格，能进入现有入库/审查 | 不读取 Word 页眉/页脚等非正文结构；损坏或无正文文本失败 | 保持现有解析能力并提示解析边界 | Java 上传类型测试；Python 段落、表格、损坏等测试；入库集成覆盖 DOCX |
| DOC | 支持存储 | 无 DOC 解析器；前端禁止入库/审查 | 不能进入当前 Agent 入库链路 | Python 仅接受 PDF/DOCX；当前 Agent 镜像无 LibreOffice/soffice；知识表也不接受 `doc` | 在 Agent 侧隔离转换为文本或 DOCX，再复用现有清洗、分块和入库；保留原文件校验和与类型 | Java 只测 OLE 文件头识别；Python 明确测试 DOC 不支持；无转换/端到端测试 |
| TXT | 支持存储，但 Java 只接收严格 UTF-8 | 无 TXT 解析器；前端禁止入库/审查 | 不能进入当前 Agent 入库链路 | Python 仅接受 PDF/DOCX；知识表不接受 `txt`；Java 不接受 GBK/GB18030 | 先确定编码策略，再增加轻量 TXT 解码/换行规范化；复用现有文本链路；记录来源类型 | Java 测试 UTF-8 中文 TXT 上传；没有 BOM、GBK/GB18030、换行和 TXT 入库/审查测试 |

## 上传链路：文件可保存，不等于可解析

- `frontend/src/pages/contracts/index.tsx` 的文件选择器 `ACCEPT` 为 `.pdf,.docx,.doc,.txt`；`frontend/src/contracts/upload.ts` 的 `ACCEPTED_EXTENSIONS` 同样列出四种格式。上传表单说明也列出四种格式。前端校验只按扩展名、文件大小和空文件做拦截。
- Java `StoredFileController.upload` 接收 multipart 内容，`StoredFileService.upload` 校验非空和大小后调用 `FileTypes.detect`。`FileTypes.detect` 按扩展名识别 PDF、DOCX、DOC、TXT，并校验部分文件签名/内容：DOC 只核对 OLE Compound File 头；TXT 拒绝已知 PDF/DOC/ZIP 签名、NUL 字节，并使用严格 UTF-8 解码。
- `StoredFileService.upload` 将**原始字节**写入对象存储，并将文件名、object key、MIME、大小、扩展名、SHA-256、租户/上传者等元数据写入 `business.stored_file`。合同关联和 `ContractService.createVersion` 保存文件 ID 及版本关系；这里不解析文档正文。对象存储中出现 `.doc` 或 `.txt`，只能证明该文件被接受并存档。
- 上传时空字节被拒绝。UTF-8 BOM 是合法 UTF-8，因此可通过当前 TXT 校验，但 Java 不剥离 BOM；CR/LF 是合法 UTF-8 内容，会被接受。GBK/GB18030 中文通常不是严格 UTF-8，当前上传校验会拒绝。仅空格/换行的非空 TXT 可通过上传类型检查，是否存在可用正文须由解析阶段判断。

## 审查与入库链路：当前允许格式是 PDF/DOCX

1. 合同详情页 `frontend/src/pages/contracts/detail.tsx` 使用 `supportsKnowledge` 筛选可查询入库状态的附件；其他类型显示“该文件类型不能入库”。`frontend/src/contracts/review.ts` 的 `supportsKnowledge` 只返回 PDF/DOCX，`canStartReview` 对其余类型拒绝并提示“只有 PDF 或 DOCX 可以发起审查”。审查工作台同样调用该限制。
2. Java `ContractKnowledgeController` 提供 `/api/v1/contracts/{contractId}/files/{fileId}/knowledge`。`ContractKnowledgeService.start` 检查合同关联文件并签发一次性文件票据，再经 `KnowledgeIngestionClient.start` 向 Python 发送 ticket、file ID 和 contract ID；启动请求本身不传文件字节，Java 这里没有扩展名白名单。
3. Python 后台任务使用 `JavaFileClient` 凭票据向 Java `InternalFileController` 取回原始文件字节。该内部响应同时通过 `X-File-Extension`、`X-File-Checksum`、文件 ID 等响应头传递元数据。`JavaFileClient._payload` 验证文件 ID、合同 ID、SHA-256 等之后，把允许扩展名限定为 `{pdf, docx}`。DOC/TXT 会变成安全的“文件读取失败”。`KnowledgePipeline.run` 在创建入库任务前先取文件；取文件失败时直接返回，没有该次入库任务记录。后续状态查询对无任务返回 `absent`，因此对 DOC/TXT 而言，“上传成功”后仍可能看不到正在入库或失败的解析状态。
4. `app/documents/extract.py::extract_document` 只接受 PDF/DOCX。PDF 使用 `pypdf.PdfReader` 提取页面文本，不做 OCR，拒绝加密 PDF 和无可提取文字的 PDF。DOCX 使用 `python-docx` 遍历正文段落和正文表格；不读取页眉/页脚。它不包含 DOC/TXT 解析器。
5. `KnowledgePipeline._process` 对文件提取文本、调用 `chunk_text`，之后传给 `KnowledgeIngestionService.ingest`。`app/knowledge/ingest.py::_prepare` 又会基于字节调用一次 `extract_document` 并重新分块，所以新增格式也必须兼容这个二次解析入口，或调整接口避免重复解析。
6. `agent-python/migrations/001_knowledge.sql` 的 `knowledge_document_file_type_check` 仅允许 `pdf`、`docx`。如果以真实来源类型保存 TXT/DOC，数据库约束也要扩展；本次没有执行迁移。通过解析后，分块器处理的是普通文本，`VectorizationService` 对 chunk 内容生成 embedding，RAG 检索使用通用 chunk/vector 数据，不按 PDF/DOCX 分支。
7. 合同审查读取 `agent.knowledge_document` 与关联 `knowledge_chunk`，按租户和审批任务的 `file_id` 加载文本块（`app/agents/contract_review/text.py`）。模型风险核验在 `model_review.py` 检查风险的 chunk ID、chunk index 和原文摘录是否精确包含于对应 chunk。校验依赖的是解析后 chunk 文本及其 ID/序号，不依赖源文件格式。因此，TXT/DOC 一旦安全地产生并持久化正确 chunk，就可复用后续 embedding、检索、审查、摘录校验和报告保存流程。
8. Java `ContractReviewController` 本身没有扩展名检查；审批服务在创建/恢复审批时要求版本文件知识状态为 `ready`。前端类型判断负责提前阻止，Java 知识状态门槛负责后端完整性。这里缺少统一的后端格式能力提示，但当前并非绕过前端即可让 Python 解析 DOC/TXT。

## 四种格式的具体判断

### PDF

Java/前端/Python 都允许，文本 PDF 可完成当前链路。解析失败主要来自加密、损坏、扫描图像型 PDF 或没有可提取文字，不是扩展名问题。当前无 OCR。建议将“格式支持”提示限定为“可提取文本的 PDF”，避免用户将扫描件误认为保证可审查。

### DOCX

Java/前端/Python 都允许。`python-docx` 能抽取文档正文段落和正文表格，输出文本后走共享分块、embedding、RAG 和审查链路。它不是保真 Office 渲染器，脚注、页眉页脚、文本框等结构需要用实际样本验收；目前没有发现这些结构的完整性测试。

### DOC（Word 97-2003 二进制格式）

当前 Java 只依据扩展名和 OLE 文件头将其当作可存储文件；该检查不能证明它是健康、可解码的 Word 文档。仓库搜索未发现 LibreOffice/soffice、Apache POI HWPF、antiword 等现有解析/转换实现。`agent-python/Dockerfile` 基于 `python:3.12-slim`，只安装 Python 项目依赖，没有安装 LibreOffice。Agent 文件客户端和解析器均拒绝 DOC。

可行路径有两种：

- **优先考虑在 Agent 隔离环境通过 LibreOffice headless 转为 DOCX，再复用 `python-docx`**。官方文档列有无界面启动和 `--convert-to` 命令行转换能力（[LibreOffice 启动参数](https://help.libreoffice.org/latest/en-US/text/shared/guide/start_parameters.html?DbPAR=BASIC%7C&System=Unknown+OS)）。但当前镜像没有它，需评估镜像体积、构建/启动时间、转换并发、临时空间和安全隔离。转换应限制超时与输出大小，使用独立临时目录和独立用户配置，不拼 shell 命令，不允许转换进程访问不必要网络；处理加密、损坏、转换无输出等情况要给安全错误状态。
- **在 Java 侧引入 Apache POI HWPF 抽取文本**。官方称 HWPF 面向 Word 97-2007 二进制格式，但其能力被描述为“moderately functional”，部分能力有限或不完整（[Apache POI HWPF 文档](https://poi.apache.org/components/document/index.html)）。这会把文档解析放到当前 Java 文件服务边界，与现有 Agent 解析路径分离；还需为表格/页眉页脚等合同结构验证。因此不建议只加一个依赖就宣布 DOC 已支持。

最小可用方案是由 Agent 增加受限 DOC 转换和解析入口，并保留原始 `.doc` 文件、原始校验和及来源类型。当前 pipeline/ingest 对同一字节会解析两次，实施时应避免不必要的双重转换。要在 `knowledge_document.file_type` 保留真实来源格式，需数据库迁移放开约束；如果选择归一化格式存储，也必须定义清楚原始来源格式与解析格式字段，不能把 DOC 伪标成 DOCX。未来迁移仍需单独评审和批准。

### TXT（含编码与换行）

上传层仅严格允许 UTF-8，不做 charset 自动识别：UTF-8（含 BOM）和 CR/LF 文件可通过；BOM 目前保留在内容里；GBK/GB18030 字节不符合严格 UTF-8 时会被 Java 拒绝。Python `extract_document` 当前不接受 TXT，未进行 BOM 去除、编码识别或换行统一。空文件在 Java 上传层就会拒绝；非空但只有空白的文件会被上传接收，解析器未来应在去除 BOM/空白后拒绝“无可用文本”。

建议 V1 TXT 首先定为：支持 UTF-8、UTF-8 BOM，解码后去 BOM，并将 CRLF/CR 统一成 LF；空/仅空白内容报明确解析错误。GBK 和 GB18030 应作为产品策略明确决定：如果要求兼容常见中文旧文本，可在 Java 与 Python 两端统一允许并使用严格的 GB18030 后备解码（它兼容 GBK 字符集），只在 UTF-8 严格解码失败时尝试，失败则明确拒绝；不能静默替换错误字节或猜测编码，否则会把错误乱码当合同条款通过摘录核验。TXT 入库后应记录所选编码/来源类型以便诊断。无论选哪种策略，上传校验和 Agent 解码策略要一致。

按当前方案让 `file_type='txt'` 进入知识文档，需要修改上述数据库 CHECK 约束。若只按当前源代码路径实现并保持数据库存储格式有明确语义的类型值，这属于数据库迁移需求；本次未修改或执行迁移。

## 实施建议与测试计划

按任务优先级建议分三步推进：

1. **先接入 TXT**：成本低，无新增系统依赖；统一 Java 上传编码校验和 Python 解码策略，扩展 Agent 文件客户端/解析器/入库二次解析，定义数据库 `file_type` 方案并提交必要迁移审批。复用 `chunk_text`、embedding、RAG、合同 chunk 读取和摘录核验，不另建审查流程。
2. **再接入 DOC**：优先评估 Agent 镜像中的 LibreOffice headless 转换；用真实格式样本验证转换后的正文、表格和中文文本。增加资源、超时、临时文件和并发限制，保留原文件身份、checksum 和 source type。只有在部署体积/安全隔离不可接受时再评估 Java POI。
3. **统一能力声明**：定义前端上传、可入库、可审查、后端可解析的统一能力表。若保留 DOC/TXT 上传但暂不实现审查，应在附件处明确“可存档，暂不支持入库/审查”；如果产品不需要仅存档，才考虑同步收窄上传白名单。Java 入库/审批接口也应返回明确且安全的 unsupported-format 错误，避免只靠前端挡住。

后续测试计划（本次未运行）：

- **上传与编码**：每种扩展名/内容签名匹配和不匹配；UTF-8 中文、UTF-8 BOM、ASCII、CRLF/LF/CR、空文件、空白文件；GBK/GB18030 按最终策略覆盖；非法/截断序列必须明确失败且不产生乱码文本。
- **DOC 转换**：有效、加密、损坏、OLE 假文件、转换超时、无输出、超大输出；中英文段落、表格、页眉页脚及常见合同布局；确认临时文件清理、并发限制、原文件 checksum/source file id 保持。
- **共享链路**：四格式解析结果到清洗/分块/持久化/embedding/RAG；为各格式检查 chunk 元数据和 file ID；模型风险引用指定 chunk 中的连续原文才能通过；错误阶段状态可见；报告仍关联正确合同、文件版本和审批任务。
- **界面/API 一致性**：前端允许格式与 Java/Python 实际能力一致；未支持格式不会生成误导性的“入库中”；直接调用 Java 入库/审批 API 时也得到明确能力错误。

## 本次结果与限制

- 已确认的根因：上传组件与存储服务的四格式白名单没有和 Agent 的解析/入库能力同步；DOC/TXT 只到原文件存储，未到合同文本 chunk。
- 当前 Agent 真实解析能力：PDF、DOCX；PDF 不含 OCR。DOC/TXT 没有可复用的仓库内解析器/转换器。
- 摘录校验和报告处理是格式无关的，但前提是文件文本已解析并以正确 file ID 进入知识 chunk。
- 现有测试源码覆盖 Java 四格式存储类型判断以及 Python PDF/DOCX 解析/入库；未覆盖 TXT 编码、DOC 转换和 DOC/TXT 完整审查。**这些是源码测试覆盖判断，不是测试执行结果。**
- 本次未检查运行中容器/数据库配置与现存文件，也未对具体历史合同抽样；结论来自工作区源码和迁移定义。
- 进入实施阶段后，TXT/DOC 来源类型的持久化方案可能需要数据库迁移。根据本次边界没有生成或执行迁移。
