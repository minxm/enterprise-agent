# V1.0 收尾：TXT 合同真实业务链路验收准备

准备时间：2026-12-18

本次只核对当前代码入口，并准备一份虚构 TXT 合同和人工验收步骤。没有修改业务代码、迁移、容器、验收库，没有登录，没有上传，没有调用模型，没有创建合同或审批任务，没有提交 Git。

已知前提沿用此前核查：TXT 业务代码已在 `day119accept` 运行，验收库迁移 001–009 已执行，`it_day104` 集成测试已通过，验收库还没有 TXT 知识文档。那些结论不是本次重新探测得到的。开始人工操作前，先打开下面的登录地址；打不开就停止，不要重启或重建容器。

## 1. 实际业务链路和代码入口

下面的路径和方法名来自当前仓库代码。

### 1. 前端合同文件上传

页面不是独立的“上传页”。路由在 `frontend/src/router/index.tsx`：`/contracts` 渲染 `ContractsPage`。

`frontend/src/pages/contracts/index.tsx` 的 `upload` 调用 `uploadStoredFile`。成功后同一页的 `register` 调用 `registerContractForFile`，先建合同，再把该文件按原始文件关联。

表单字段是合同编号、标题、合同类型、相对方、金额、币种。金额必须匹配 `frontend/src/contracts/upload.ts` 的 `canonicalAmount`：最多 16 位整数，可选最多两位小数。

### 2. Java 文件上传 API

`frontend/src/api/files.ts` 的 `uploadStoredFile` 向 `POST /api/v1/files/upload` 提交字段名 `file`。

`StoredFileController.upload`（`backend-java/src/main/java/com/example/enterprise/file/StoredFileController.java`）调用 `StoredFileService.upload`。

### 3. 文件存储和文件类型校验

`StoredFileService.upload` 要求当前租户与登录用户一致，拒绝空文件和超过 `StorageProperties.getMaxBytes` 的文件，然后调用 `FileTypes.detect`。

`FileTypes.detect` 对扩展名 `txt` 调用 `detectText`。`isText` 拒绝空文件、PDF 头、OLE 头、ZIP 头和 NUL；先按严格 UTF-8 解码，带 UTF-8 BOM 时走 BOM 分支，否则再试 GB18030。通过后扩展名记为 `txt`，媒体类型 `text/plain`。Java 上传响应只有扩展名，不返回 `source_encoding`。

通过后 `MinioObjectStorage.upload` 写入对象存储，`StoredFileRepository.insert` 写入文件元数据，状态为 `ready`。

合同创建和关联：

- `ContractController` 的 `POST /api/v1/contracts` 进入 `ContractService.create`。
- `POST /api/v1/contracts/{contractId}/files` 进入 `ContractService.linkFile`。
- 前端关联角色固定为原始文件，见 `linkFileBody`。

### 4. 合同审查任务创建入口

审查前必须先有版本。合同详情 `frontend/src/pages/contracts/detail.tsx` 的 `createVersion` 调用 `createContractVersion`，对应 `ContractController` 的 `POST /api/v1/contracts/{contractId}/versions`。按钮文案是「用该文件创建版本」。

详情页「发起智能审核」只导航到 `/reviews`，不在详情页调用模型。`reviewWorkbenchPath` 生成 `/reviews?contractId=...&versionId=...`。

`frontend/src/pages/reviews/index.tsx` 的 `start` 调用 `startContractReview`。`frontend/src/api/reviews.ts` 的 `startContractReview` 向 `POST /api/v1/contracts/{contractId}/reviews` 提交 `{ versionId }`。

`ContractReviewController.start` 读取 `versionId`，用 `ContractService.getVersion` 取出该版本的 `fileId`，再调用 `ApprovalService.createBound`。`createBound` 在知识状态不是 `ready` 时拒绝。这个判断由 `ApprovalService` 的构造器交给 `ContractKnowledgeService.status`：状态不是 `ready` 就抛出「知识入库尚未完成」。合同状态必须是 `draft` 或 `rejected`。任务插入为 `pending`，合同转为 `pending_review`。

前端能否点击「发起审查」由 `canStartReview` 决定：不能已有待审批任务，合同状态须允许创建版本，扩展名须通过 `supportsKnowledge`（`pdf`、`docx`、`txt`），知识状态必须是 `ready`。

### 5. Java 到 Python 的调用链

知识入库：

1. 详情页 `ingest` 调用 `submitContractKnowledge`，即 `POST /api/v1/contracts/{contractId}/files/{fileId}/knowledge`。
2. `ContractKnowledgeController.start` 调用 `ContractKnowledgeService.start`。
3. `ContractKnowledgeLookup.load` 用 `KnowledgeFileTypes.accepts` 接受 `pdf`、`docx`、`txt`，拒绝 `doc`。
4. `KnowledgeFileTicketStore.issue` 签发文件票据。
5. `KnowledgeIngestionClient.start` 用内部令牌调用 `POST /internal/v1/knowledge/ingestions`。路径默认值在 `AgentServiceProperties.knowledgeIngestionPath`。
6. Python `internal_knowledge_ingestion.start` 返回 `processing`，并异步执行 `KnowledgePipeline.run`。
7. `KnowledgePipeline.run` 经 `JavaFileClient.fetch` 请求 `GET /internal/v1/files/{fileId}/content`。
8. `InternalFileController.content` 校验内部令牌和票据，`InternalFileService.read` 再次用 `KnowledgeFileTypes.accepts` 过滤扩展名。

审查：

1. `startContractReview` 成功后，审查页调用 `streamApprovalRun`，即 `POST /api/v1/approval-tasks/{approvalId}/run`。
2. `ApprovalController` 通过 `HttpApprovalNotifier.start` 调用 Python `POST /internal/v1/contract-reviews/start`。
3. Python `start_contract_review` 进入 `ContractReviewService.stream_start`。
4. 图节点 `draft_review` 在模型模式调用 `review_with_model`，否则调用 `SqlContractText.read`。模型开关来自 `ContractReviewService._model_enabled`。当前 `deploy/docker-compose.stack.yml` 把 `CONTRACT_REVIEW_MODEL_ENABLED` 设为 `"true"`。这只说明仓库里的 Compose 文件如此；本次没有进入容器核对运行中的环境变量。

### 6. TXT 解析、编码识别和分块

`KnowledgePipeline._process` 在 `parse` 阶段调用 `extract_document`。`extract_document` 对 `txt` 调用 `_extract_txt`（`agent-python/app/documents/extract.py`）。

`_extract_txt` 的识别顺序是：UTF-8 BOM 记为 `utf-8-sig`；否则严格 UTF-8，成功记为 `utf-8`；UTF-8 失败再严格 GB18030，成功记为 `gb18030`。换行会规范为 LF。空文本、控制字符、无法解码和超长文本在这一步失败，不入库。

本次验收文件是无 BOM 的 UTF-8，预期 `source_encoding` 为 `utf-8`。

`chunk` 阶段调用 `chunk_text`（`agent-python/app/knowledge/chunking.py`）。默认块大小 800 字符，重叠 120 字符。分块会去掉两端空白，所以入库正文不必保留文件末尾换行。

### 7. 知识文档和 chunk 入库

`store` 阶段调用 `KnowledgeIngestionService.ingest`。`_insert_document` 写入 `agent.knowledge_document`，包括 `file_type` 和 `source_encoding`。`_insert_chunks` 写入 `agent.knowledge_chunk` 的 `chunk_index`、`content`，以及 metadata 里的 `char_start`、`char_end`、`file_type`、`source_encoding`。

`embed` 阶段调用 `VectorizationService.vectorize`。成功后 `KnowledgePipeline` 把任务标为成功，`document_id` 回写到入库状态。

页面能看到的是 `KnowledgeView`：`knowledgeStatus`、`stage`、`error`、`documentId`。状态文案在 `knowledgeStatusLabel`：`ready` 显示「已入库」。页面不显示编码，也不显示 chunk 正文。

### 8. 向量检索及租户隔离

合同审查读原文不走向量检索。`SqlContractText.load_chunks` 在 `tenant_transaction` 内按 `tenant_id` 和 `file_id` 读取 `knowledge_document` 与 `knowledge_chunk`。其他租户读不到行时，它抛出 `ReviewFlowError`，详情是「知识入库尚未完成」。

向量检索在知识问答。页面 `/knowledge` 的默认策略是 `vector`，标签「向量检索」。问答运行时 `RetrievalStrategyRouter._vector_search` 调用 `VectorRetriever.search`。`VectorRetriever.search` 在 `tenant_transaction` 内查询，SQL 同时限制 `c.tenant_id`。

知识问答引用来源由 `frontend/src/pages/knowledge/index.tsx` 的 `SourceList` 显示 `content`。引用结构 `Citation` 含 `documentId`、`chunkId`、`content`。历史引用正文由 `_load_citation_text` 按当前租户和 chunk id 读取。

页面没有“换成另一个租户再读同一 chunk”的按钮。跨租户核对只能使用另一个已经存在的登录身份。不要为了这一项注册新租户或新用户。

### 9. 真实模型审查入口

`ContractReviewService._bind_model` 在 `_model_enabled` 为真时把模式设为 `model`。`draft_review` 看到模型模式后调用 `review_with_model`。

`review_with_model` 用 `load_chunks` 取出全部分块，再调用 `compose_model_review`。聊天客户端不可用、批次失败或没有通过摘录校验的风险时，`_failed_model_fallback` 改走 `keyword_fallback`，结果里的 `method` 为 `keyword_fallback`，`modelReviewStatus` 为 `failed`。

成功结果的 `method` 为 `model_structured`。有批次失败但仍保留已核实风险时，`method` 为 `model_structured_partial`。

### 10. 风险结果和原文摘录核验

`compose_model_review` 对每条模型风险调用 `_ground_risk`。通过条件是：`evidence_status` 为空或 `verified_contract_text`，摘录非空，并且摘录是同一 `chunk_id`、同一 `chunk_index` 的 `content` 的连续子串。通过后的风险写入结果的 `risks`，其中保留 `chunk_id`、`chunk_index`、`original_text`。

`_envelope` 同时写 `findings` 和 `excerpts`。模型结果的 `excerpts[].text` 是 `original_text` 的前 500 字，不是整段 chunk。

Java `ApprovalService.persistAgentEvents` 从 SSE 取出审查 JSON，经 `JdbcApprovalStore.recordReview` 存入审批任务。

### 11. 审查结果进入人工审批

创建审查时任务已经是 `pending`。审查页流式过程结束后 `fetchApproval` 读取 `GET /api/v1/approval-tasks/{approvalId}`。

展示组件是 `frontend/src/contracts/ReviewFacts.tsx`，审查页和 `frontend/src/pages/approvals/detail.tsx` 都使用它。模型风险在页面上显示等级、类别、描述、合同原文摘录、`chunk_index`、核对建议、置信度和「已核实合同原文」。

`ReviewFacts` 不渲染 `chunk_id`。`chunk_id` 仍在该审批接口返回的 `reviewResult` JSON 的 `risks[]` 里。审批详情加载时已经请求这个接口，可在浏览器开发者工具里查看该响应。不要另造读取接口。

审批列表路由是 `/approvals`，详情是 `/approvals/{approvalId}`。同意和驳回分别是 `POST /api/v1/approval-tasks/{approvalId}/approve` 与 `/reject`。本轮通过标准只要求任务出现并且结果能展示。不要点击同意或驳回，那会改变合同状态。

方法提示文案在 `frontend/src/contracts/review.ts`：

| `method` | 页面提示 |
| --- | --- |
| `model_structured` | 模型审查已完成。模型风险说明不是已核实的合同事实，也不是法律意见。只有标为已核实合同原文的摘录经过入库分块校验。 |
| `model_structured_partial` | 模型审查部分完成。以下仅展示通过对应文本分块原文校验的模型风险；本次审查不完整，请人工补充核对。 |
| `keyword_fallback` | 关键词降级审查。本次没有采用模型结构化风险，结论来自关键词提取。 |

若降级提示写明「模型审查失败」或「没有可采用的已核实结构化风险」，仍按关键词降级记录，不能算真实模型审查通过。

## 2. 验收 TXT 文件

路径：`docs/project/test-data/txt-contract-acceptance.txt`

编码：UTF-8，无 BOM。主体、金额、日期和期次在文件内一致。

登记时与文件保持一致：

| 字段 | 填写 |
| --- | --- |
| 合同编号 | `QL-FW-2026-014` |
| 标题 | 青岚内部工单原型技术服务合同 |
| 合同类型 | 技术服务 |
| 相对方 | 澄溪技术服务有限公司 |
| 金额 | `186000` |
| 币种 | `CNY` |

公司、联系人和地址都是虚构的。`prototype-ql@chengxi.example` 只是示例域名。

## 3. 预设风险及对应原文

这些是人工核对基准，不是模型必须逐条命中的清单。模型多报、少报或换一种合理说法，先对照原文判断，不要当成程序故障，也不要因此改提示词。

| 预设问题 | 对应原文 | 不应误判的相邻条款 |
| --- | --- | --- |
| 付款条件与验收标准不匹配 | 「第一期人民币93,000元，于乙方提交阶段成果后10个工作日内支付，不以验收通过为前提。」验收仍可能不通过：「验收不通过的，乙方应免费修改后再次提交。」 | 第二期原文是「于甲方书面确认验收通过后15个工作日内支付。」这一期本身是清楚的。 |
| 验收期限和逾期后果不明确 | 「甲方应在合理期限内组织验收。本合同不另行约定验收天数。」以及「本合同不约定甲方逾期未验收的后果，也不约定修改次数上限。」 | 验收核对项是清楚的：新建、处理中、已关闭。 |
| 违约责任缺少明确计算标准 | 「除本合同已明确计算方式的迟延交付外，违约方应赔偿守约方因此受到的相应损失。」以及「本条不另行列明赔偿项目、计算方式或赔偿上限。」 | 迟延交付已有标准：「每迟延一日按当期未交付部分对应金额的万分之三支付迟延履行金，累计不超过该部分金额的百分之十。」不要把这一句再当成缺少计算标准。 |
| 知识产权归属约定不完整 | 「为本合同新制作的界面、流程说明和配置，其知识产权由双方在验收后另行书面协商确定。协商完成前，本合同不约定该等成果的归属，也不约定甲方能否复制或修改。」 | 乙方既有工具仍归乙方，并给予甲方内部使用许可。这是完整的。 |
| 保密义务期限缺失 | 「双方应对本合同内容和未公开的业务资料保密，不得向无关第三方披露。」全文没有保密期限，也没有写合同终止后是否继续保密。 | 保密例外是清楚的：已合法公开的信息，以及依法律法规必须披露的信息。 |

建议同时保留的明确条款：

- 「本合同总价为人民币186,000元（含税）。其中第一期人民币93,000元，第二期人民币93,000元。」
- 「服务期限自2026年3月16日起至2026年9月15日止。」
- 工单状态只包含新建、处理中和已关闭三档。
- 争议提交本合同签订地有管辖权的人民法院诉讼。

向量检索用的独有句子是：「工单状态只包含新建、处理中和已关闭三档。」

## 4. 逐步操作说明和预期结果

环境：Compose 项目 `day119accept`。此前记录的前端发布地址是 `http://127.0.0.1:18081`，Java 发布地址是 `http://127.0.0.1:18080`。本次没有重新查看端口。登录使用既有验收身份，租户编码为 `phase62accept`。口令不写入本文，也不要写入验收记录。

| 步骤 | 操作 | 预期 |
| --- | --- | --- |
| 1 | 打开 `http://127.0.0.1:18081/login`。填写租户编码、用户名、密码，提交。登录请求是 `POST /api/auth/login`，由 `loginWithPassword` 发出。 | 进入 `/dashboard`。失败提示来自登录页，停止后续步骤。 |
| 2 | 打开 `/contracts`。选择 `txt-contract-acceptance.txt`，点击上传。 | 页面出现「文件已保存」，并列出文件标识、文件名、大小、存储状态 `ready` 和校验和。 |
| 3 | 在同一页登记合同，字段按第 2 节填写。 | 合同创建成功并关联该文件。详情路径为 `/contracts/{合同标识}`。文件行显示扩展名 `txt`。 |
| 4 | 在合同详情确认该文件不是 DOC 提示。 | `supportsKnowledge` 接受 `txt`。页面不出现「不能入库或发起智能审查」。 |
| 5 | 点击「知识入库」，等待状态刷新。 | 状态变为「已入库」（接口值 `ready`）。失败时详情会显示 `error`。 |
| 6 | 确认编码。页面没有编码字段。需要时对验收库做只读查询，按页面上的文件标识过滤 `agent.knowledge_document.file_type` 和 `source_encoding`。查询必须能看见该租户的行；应用侧使用事务内的 `set_config('app.tenant_id', ...)`。不要使用超级用户绕过策略，不要把口令写入记录。 | `file_type` 为 `txt`，`source_encoding` 为 `utf-8`。同一文档的 chunk metadata 也带 `file_type=txt` 和 `source_encoding=utf-8`。正文中的「工单状态只包含新建、处理中和已关闭三档。」保持中文，不出现替换字符。 |
| 7 | 确认 chunk 已保存。页面不列出 chunk。只读查询 `agent.knowledge_chunk`，按该文档连接，查看 `id`、`chunk_index`、`content`。 | 至少一行，`chunk_index` 从 0 连续，`content` 非空，拼接后能覆盖合同正文的实质条款。 |
| 8 | 点击「用该文件创建版本」。没有版本时，审查页不能提交，因为接口要求 `versionId`。 | 版本表出现该 TXT 文件的版本。 |
| 9 | 打开 `/knowledge`。策略保持「向量检索」。新建对话，提问：工单状态只包含新建、处理中和已关闭三档。 | 回答区出现引用来源，来源正文包含这句完整原文。检索数量大于 0，且没有「检索降级」。这是页面上的向量检索核对。 |
| 10 | 租户隔离。页面不能切换租户。若已有另一个验收租户的登录身份，用该身份在知识问答里对同一句话做向量检索。没有第二个身份时，这一项记为页面不能证明，不要注册新租户。 | 另一个租户的引用来源不包含本合同句子，检索结果为空或不引用该文件。 |
| 11 | 从合同详情进入「发起智能审核」，或直接打开 `/reviews` 并选择本合同和刚创建的版本。确认知识入库为「已入库」，点击「发起审查」。 | 创建审批任务，地址带 `approvalId`。审查事件出现「审查已开始」。合同状态变为待审查。 |
| 12 | 看审查页 `ReviewFacts` 顶部的方法提示。 | 通过：提示以「模型审查已完成」开头，对应 `model_structured`。部分完成：提示以「模型审查部分完成」开头，保留已核实风险，但不算完整通过。关键词降级：提示含「关键词降级审查」，本项失败。 |
| 13 | 阅读「模型结构化风险」。 | 每条有风险描述、合同原文摘录、`chunk_index` 和「已核实合同原文」。用第 3 节判断哪些预设问题被合理识别。少识别一条预设问题，只要摘录本身成立，就不单独判失败。 |
| 14 | 在浏览器开发者工具中查看本页已经发出的 `GET /api/v1/approval-tasks/{approvalId}`。解析 `reviewResult`。 | 每条展示中的摘录能在 `risks[]` 找到相同的 `original_text` 和 `chunk_index`，并且该对象有非空 `chunk_id`。页面上的摘录与 JSON 一致。 |
| 15 | 核对摘录是否为该 chunk 的连续原文。页面不展示整段 chunk。用步骤 7 的只读查询，取相同 `chunk_id` 或相同 `chunk_index` 的 `content`，检查摘录是它的连续子串。也可以在知识问答用「向量检索」搜索该摘录：引用来源的 `chunkId` 与 JSON 的 `chunk_id` 相同，且来源正文包含这句摘录。重叠分块可能使相邻 chunk 也含有同一句；通过条件是风险所指向的那个 chunk 包含它。 | 摘录逐字连续出现在对应 `content` 中，没有跨 chunk 拼接。 |
| 16 | 打开 `/approvals`，再进入 `/approvals/{approvalId}`。 | 列表能看到该任务。详情用同一个 `ReviewFacts` 展示风险、摘录和 `chunk_index`。任务状态为待审批。不要点击同意或驳回。 |

## 5. 验收标准

| 验收项目 | 通过标准 |
| --- | --- |
| TXT 上传 | `/contracts` 上传成功，扩展名为 `txt`，存储状态为 `ready`。 |
| 编码识别 | `knowledge_document.source_encoding` 为 `utf-8`，不是 `utf-8-sig` 或 `gb18030`。页面本身不能证明此项。 |
| 文本解析 | chunk 正文包含合同中的中文条款，独有句子完整，没有乱码替换字符。 |
| 数据入库 | 知识状态为 `ready`，对应 `knowledge_document` 与至少一条 `knowledge_chunk` 存在。 |
| 向量检索 | 知识问答选择「向量检索」后，引用来源包含独有句子，且没有检索降级。 |
| 租户隔离 | 另一个已存在租户不能引用该合同原文。没有第二个身份时，此项不能记通过。 |
| 模型审查 | 方法提示为「模型审查已完成」，`method` 为 `model_structured`。 |
| 风险识别 | 展示的风险能对应第 3 节中的主要问题，摘录来自合同原文。不要求五条全部出现。 |
| 原文核验 | 每条展示摘录都是其 `chunk_id` 所指 chunk 的连续子串，`chunk_index` 与页面一致。 |
| 结果展示 | 审查页和审批详情都能看到风险描述、摘录和 `chunk_index`。 |
| 人工审批 | 审批列表和详情能打开该待审批任务。不要求点击同意或驳回。 |

`model_structured_partial` 表示真实模型有批次失败。已展示的风险仍可做原文核对，但整项模型审查不记完整通过。

## 6. 原文摘录核验方法

对每一条模型风险：

1. 从页面抄下「合同原文摘录」和 `chunk_index`。
2. 从同一次 `GET /api/v1/approval-tasks/{approvalId}` 的 `reviewResult.risks[]` 抄下对应 `chunk_id`。两边的摘录和 `chunk_index` 必须相同。
3. 只读读取该 `chunk_id` 的 `agent.knowledge_chunk.content`。
4. 判断摘录是 `content` 的连续子串：中间不能插入页面上看不到的字，也不能把两个 chunk 拼在一起。
5. 摘录必须能在 `docs/project/test-data/txt-contract-acceptance.txt` 中逐字找到。分块会去掉两端空白，因此摘录可以不含原文两端的换行。
6. 若模型把「万分之三」的迟延履行金说成缺少计算标准，这是判断偏差，不记程序故障。
7. 若摘录不在该 chunk 中，这是原文核验失败。`_ground_risk` 本应挡住这种结果；页面仍出现时，按程序故障记录，不要改提示词。

## 7. 失败分类及排查入口

| 现象 | 分类 | 先看哪里 |
| --- | --- | --- |
| 上传按钮报错，没有「文件已保存」 | 文件上传失败 | 页面错误文案。类型问题来自 `FileTypes.detectText`，存储问题来自 `StoredFileService.upload` 的「文件存储失败」或「文件保存失败」。 |
| 知识状态变为「入库失败」，错误发生在解析 | TXT 解析失败 | 详情上的 `error`。编码、空文件、控制字符和超长都在 `_extract_txt` 失败，任务不会留下文档。 |
| 状态失败且阶段已过解析，或 `ready` 但查不到 document/chunk | 数据库入库失败 | `KnowledgeIngestionService.ingest` 与入库任务状态。不要补写数据库。 |
| 知识问答向量检索没有引用来源、报错或出现「检索降级」 | 向量检索失败 | `/knowledge` 的检索数量、降级原因和 Request ID。审查读 chunk 不经过 `VectorRetriever.search`，所以审查仍可能有结果。 |
| 方法提示为关键词降级，或提示模型审查失败后降级 | 模型调用失败 | `reviewResult.method` 为 `keyword_fallback`。不要把该结果记为模型通过。 |
| 提示没有可采用的已核实结构化风险，或方法为部分完成 | 模型结构化输出失败 | `modelReviewStatus`、`modelBatchSummary`。部分完成只保留已核实风险。 |
| 页面摘录不在对应 chunk 的 `content` 中，或 `chunk_id` 与 `chunk_index` 对不上 | 原文摘录核验失败 | `_ground_risk` 的三个条件：同一 `chunk_id`、同一 `chunk_index`、连续子串。 |
| 审查页或审批详情缺少风险、摘录或 `chunk_index`，或提示结果与当前文件不一致 | 前端展示失败 | `ReviewFacts` 和 `reviewMatchesSelection`。不一致时页面故意不展示摘录。 |
| 审批列表没有任务，详情打不开，或审查创建后没有 `approvalId` | 人工审批流程失败 | `ApprovalService.createBound` 与 `/approvals/{approvalId}`。不要用手动插入任务来补救。 |

关键词降级不是真实模型审查通过。模型少识别某一条预设风险，不是上述任何一种程序失败。

## 8. 本次未执行的操作

- 没有修改生产业务代码和数据库迁移。
- 没有执行迁移，没有连接或修改验收库，没有删除数据。
- 没有重启、重建容器，也没有修改 Docker 数据卷。
- 没有登录 `day119accept`，没有上传文件，没有创建合同、版本、知识文档或审批任务。
- 没有调用真实模型。
- 没有读取或记录密钥、Token、密码。
- 没有提交或推送 Git。

## 9. 是否可以开始人工验收

可以开始人工验收，但只沿用已经运行的 `day119accept`。

材料已经放在 `docs/project/test-data/txt-contract-acceptance.txt`。上传、入库、审查、展示和审批都有现成页面。编码、chunk 正文和 `chunk_id` 需要按本文使用页面已返回的审批 JSON，以及验收库的只读查询；这两项没有单独页面。

开始前只确认 `http://127.0.0.1:18081/login` 能打开。打不开则停止。不要重启容器，不要执行迁移，不要因为模型少报一条风险而修改提示词。
