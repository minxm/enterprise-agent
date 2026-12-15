# 合同智能审查关键词降级诊断

## 结论摘要

两份合同的审查均在运行时启用了模型，并且均实际收到了多个模型批次的成功响应。降级不是因为模型未启用、客户端无法初始化、网络/认证失败，也不是因为两份合同的所有风险摘录都无法核实。

本次能确认的直接原因是：模型在后续批次返回了可解析的 JSON，但其中风险对象不符合应用的数据结构校验。第一份合同在第 7 批的 `risk_level` 字段校验失败；第二份合同在第 9 批的 `clause_name` 字段校验失败。`compose_model_review` 遇到该异常后无法返回完整模型结果，`review_with_model` 捕获异常并转入 `keyword_fallback`，因此之前批次已经通过摘录核验的风险也没有成为本次最终审查结果。

两份合同的摘录核验确实有部分失败，但分别有 1 条和 2 条通过原文摘录校验，不能解释为“所有模型风险均被摘录校验过滤”。模型为何生成不符合字段约束的具体值无法从现有日志确认；日志没有保留模型响应正文，本诊断也没有读取或输出响应正文。

## 范围与证据来源

- 仅进行运行配置、已有审查记录、已入库分块状态、现有容器日志和源码的只读核对；没有重新执行审查、修改配置或数据、重启服务、执行迁移或运行测试。
- 时间均为 `Asia/Shanghai`。容器日志原始时间为 UTC，报告已换算为本地时间。
- 任务以审批 ID 标识，不列合同原文、模型请求/响应正文、密钥、Token、密码或完整连接信息。
- 运行中 Python 容器的相关源码文件 SHA-256 与工作区中的对应源码一致；以下代码判断可对应到当前工作区源码。

## 1. 运行配置核对

运行中的 Python 进程 `day119accept-python-1` 的 PID 1 环境和已加载 `settings` 对象，经只输出允许字段的只读检查，结果如下：

| 配置项 | 运行时实际值 |
| --- | --- |
| `CONTRACT_REVIEW_MODEL_ENABLED` 环境变量 | `true` |
| `settings.contract_review_model_enabled` | `true` |
| `AGENT_DISABLE_DOTENV` | `1` |
| `settings.contract_review_batch_chars` | `6000` |
| `settings.chat_timeout_seconds` | `60` 秒 |
| `settings.chat_max_tokens` | `1024` |

`agent-python/app/core/config.py:26-30` 规定 `AGENT_DISABLE_DOTENV=1` 时不读取 `.env`；`Settings` 默认值在 `config.py:91-92`，其中模型开关的代码默认值为 `false`、批次字符上限默认值为 `6000`。但当前运行值不是按默认值推定：`deploy/docker-compose.stack.yml:128-148` 为 Python 服务设置了 `AGENT_DISABLE_DOTENV=1` 和 `CONTRACT_REVIEW_MODEL_ENABLED="true"`，且运行进程中已加载的环境变量与 `settings` 对象均确认模型开关为 `true`。因此当前运行配置来源是容器进程环境变量，`.env` 文件没有参与该进程的 Settings 加载。

`CHAT_MODEL` 没有在运行环境中显式设置，使用源码默认模型名。模型客户端所需的凭据和地址配置均已确认存在，但具体值未读取、未输出。`agent-python/app/main.py:169-205` 在开关为真时构造 `ChatClient` 并注入合同审查服务。两份审查的实际模型批次日志进一步证明客户端已初始化并运行到请求阶段。

## 2. 两份合同对应记录与分块

| 审批任务 ID | 创建时间 | 审查结果方法 | 入库状态及分块 | 模型批次计划与完成情况 |
| --- | --- | --- | --- | --- |
| `263aa1a6-74a2-4471-a69e-38d3a3f5b2c5` | 2026-12-15 13:58:07 | `keyword_fallback` | PDF，`ready`；声明及实际均为 65 块；空块 0；索引连续 0–64；分块字符数 546–799 | 计划 10 批；前 6 批成功解析结构化风险，第 7 批收到响应后结构校验失败；第 8–10 批未执行 |
| `a00145c2-6a33-4f14-950e-ef37ae31cd20` | 2026-12-15 14:21:20 | `keyword_fallback` | PDF，`ready`；声明及实际均为 75 块；空块 0；索引连续 0–74；分块字符数 620–799 | 计划 11 批；前 8 批成功解析结构化风险，第 9 批收到响应后结构校验失败；第 10–11 批未执行 |

数据库只读核对还确认两份记录的实际分块数与文档元数据一致，分块字符数合计没有元数据不一致；没有空块或超过 6000 字符的单块。日志中的每个已完成模型批次均处理 7 个文本片段；提交给模型的批次源文本长度约为 5,427–5,533 字符，低于配置的 6,000 字符。上述证据不支持“解析失败、空分块、chunk 数错配或输入批次超过配置上限”是本次降级原因。

## 3. 实际调用与模型输出证据

调用链为：`main._attach_contract_review` 创建并注入模型客户端（`agent-python/app/main.py:169-205`）；`ContractReviewService.stream_start` 绑定本次模型运行上下文后启动审批图（`agent-python/app/agents/contract_review/service.py:81-109`）；`draft_review` 进入模型路径（`agent-python/app/agents/contract_review/builder.py:42-62`）；`review_with_model` 调用 `compose_model_review`（`agent-python/app/agents/contract_review/model_review.py:177-194`）；后者逐批调用 `chat.complete`（`model_review.py:207-265`）。

`ChatClient.complete` 仅在 HTTP 状态为 200 时返回已解析的模型内容；非 200、超时和传输错误分别走异常分支（`agent-python/app/models/chat.py:94-145`）。日志里的 `合同模型批次 index=...` 在 `chat.complete` 返回后才会写入。因此，这两份任务分别至少有 7 个和 9 个批次请求成功完成了 HTTP 200 响应及 Chat 响应封装解析。随后每个批次又出现了模型批次风险数量日志，说明其模型内容进入了结构化输出解析阶段。

对精确 HTTP 状态码需作一项区分：应用没有把每次响应的状态码单独写入审查日志或任务记录。根据 `ChatClient.complete` 的控制流，已记录完成的批次只能经 HTTP 200 分支返回，因此可确认这些已完成批次为 200；但无法还原每个批次底层发送了多少次物理请求，也无法排除同一批次在重试期间出现过未记录的瞬时失败。客户端最多重试 3 次（`chat.py:18,94-145`）。任务日志没有出现网络、认证、超时、服务端异常或客户端未装配错误。

模型输出分两层解析：`_parse_completion` 成功解析 HTTP 响应 JSON，并取出非空 `choices[0].message.content`（`agent-python/app/models/chat.py:148-166`）；随后 `_load_json_object` 成功解析模型内容为 JSON 对象，`_parse_risks` 的 Pydantic 结构校验失败并记录了具体字段（`agent-python/app/agents/contract_review/model_review.py:294-327`）。因此这不是“模型没有响应”或“JSON 语法无法解析”，而是模型内容未通过应用结构字段校验。

### 审批 `263aa1a6-74a2-4471-a69e-38d3a3f5b2c5`

- 模型执行时间：2026-12-15 13:58:11–13:58:40。
- 计划 10 批，日志确认前 7 批均收到模型返回；前 6 批完成结构化风险解析，风险条数依次为 `1、0、1、1、1、1`，合计 5 条。
- 这 5 条中有 4 条因 `reason=excerpt` 未通过精确原文摘录核验；1 条通过摘录核验。
- 第 7 批模型内容的 JSON 语法解析成功，但结构校验报 `ModelOutputError reason=schema:risk_level`，日志时间为 `2026-12-15 13:58:40.956`。该批没有可用的结构化风险条数日志；第 8–10 批没有执行。
- 所有摘录拒绝日志的原因均为 `excerpt`。按 `_reject_reason` 的校验顺序（`model_review.py:330-344`），这表示对应 `chunk_id` 和 `chunk_index` 已匹配，失败点是摘录不是该片段原文的连续子串，不是 chunk ID/索引对应错误。

### 审批 `a00145c2-6a33-4f14-950e-ef37ae31cd20`

- 模型执行时间：2026-12-15 14:21:25–14:22:26。
- 计划 11 批，日志确认前 9 批均收到模型返回；前 8 批完成结构化风险解析，风险条数依次为 `1、0、1、1、1、1、1、3`，合计 9 条。
- 这 9 条中有 7 条因 `reason=excerpt` 未通过精确原文摘录核验；2 条通过摘录核验。
- 第 9 批模型内容的 JSON 语法解析成功，但结构校验报 `ModelOutputError reason=schema:clause_name`，日志时间为 `2026-12-15 14:22:26.379`。该批没有可用的结构化风险条数日志；第 10–11 批没有执行。
- 所有摘录拒绝日志的原因均为 `excerpt`，其含义与上一任务相同：对应 chunk ID 和索引存在，原文连续子串核验失败。

日志仅记录失败字段名，不记录导致校验失败的具体值或类型；模型输出正文和 `finish_reason` 均未留存。因此无法判断字段错误是否由模型生成偏差、输出长度截断或其他生成行为导致。没有发现当前批次字符数超过配置值的证据；由于没有保留 `finish_reason`，也无法绝对排除模型输出达到 1024 token 上限后截断。

## 4. 降级分支与逐项判定

源码 `review_with_model` 在模型客户端缺失时直接走 `ModelUnavailable` 降级；模型开启后，`compose_model_review` 内任意未被专门放行的异常会被捕获，日志只记录异常类和安全的 `reason`，之后调用 `keyword_fallback`（`agent-python/app/agents/contract_review/model_review.py:177-204`）。本次异常为 `ModelOutputError`，具体 `reason` 分别为 `schema:risk_level` 和 `schema:clause_name`。由于异常发生在 `compose_model_review` 返回之前，先前批次收集的模型风险不会组成最终结果；`keyword_fallback` 会重新从已入库合同文本生成并标记 `method=keyword_fallback`。

| 分类 | 本次证据结论 |
| --- | --- |
| A. 模型未启用，未调用 | 否。进程环境及 Settings 均为 `true`，且存在成功完成的模型批次日志。 |
| B. 模型已启用，但初始化/配置加载失败 | 否。客户端初始化失败不会产生已完成批次日志；本次有成功批次返回。 |
| C. 已请求，但网络、认证、服务端或超时失败 | 对已完成批次否：它们通过 HTTP 200 分支返回。没有该类异常日志。因状态码和重试尝试未逐次持久化，不能还原所有底层请求尝试的完整历史。 |
| D. 请求成功，但输出解析/结构校验失败 | 是，具体为结构校验失败。模型 JSON 语法解析成功，但第 7/9 批分别在 `risk_level` / `clause_name` 字段校验失败。 |
| E. 模型返回风险，但摘录无法核实 | 部分是。第一份拒绝 4/5、通过 1/5；第二份拒绝 7/9、通过 2/9。不是全部过滤。 |
| F. 调用与结构化输出均成功、摘录通过，仍被其他业务逻辑降级 | 没有证据表明是该情形。两次审查在全部批次完成前已因字段校验异常中断，且该异常本身足以触发当前降级分支。 |

## 5. 根因确定程度与缺失证据

可以确认的直接根因是：**模型后续批次返回的 JSON 风险结构不满足 Pydantic 模型约束，触发 `ModelOutputError`；当前业务代码将该异常作为整体模型审查失败处理并切换到关键词审查。** 摘录核验失败造成了部分风险被拒绝，但不是这两次最终进入 `keyword_fallback` 的充分解释；若流程正常完成且至少保留一条通过核验的风险，代码会返回模型结果。这里的审查流程则在后续结构校验错误时提前中止。

无法确认的部分是模型具体返回了什么非法字段值，以及它为何会不合规。现有日志没有响应正文、字段错误细节、响应 `finish_reason`、每次网络尝试的 HTTP 状态码和重试次数；这些信息不能通过当前保留的记录恢复。为避免读取或输出合同/模型正文，本次没有尝试获取这些内容。若后续需要进一步定位“模型为什么生成该错误字段”，需要在不记录敏感正文的前提下补充结构校验错误类型/字段约束类别、响应完成原因和重试状态等安全诊断数据；本任务不包含该改动。

## 6. 代码位置索引

- 配置加载及默认值：`agent-python/app/core/config.py:26-30,91-92`。
- 运行容器环境配置：`deploy/docker-compose.stack.yml:128-148`。
- 模型服务装配：`agent-python/app/main.py:169-205`。
- 审批开始时绑定模型运行上下文：`agent-python/app/agents/contract_review/service.py:81-109,160-166`。
- 审批图进入合同审查：`agent-python/app/agents/contract_review/builder.py:42-62`。
- 模型调用及失败后关键词降级：`agent-python/app/agents/contract_review/model_review.py:177-204,207-265`。
- 模型 JSON 与 Pydantic 校验：`agent-python/app/agents/contract_review/model_review.py:294-327`。
- chunk ID、索引与连续摘录校验：`agent-python/app/agents/contract_review/model_review.py:330-365`。
- Chat HTTP 请求、状态码处理与响应解析：`agent-python/app/models/chat.py:94-174`。
- 已入库合同文本读取及关键词结果构造：`agent-python/app/agents/contract_review/text.py:49-130`。

## 7. 验收及数据库情况

- 没有重新发起模型审查；没有执行测试。
- 只读查看了现有审批结果、入库文档和文本分块；没有修改数据库数据。
- 没有执行数据库迁移；没有修改源码或运行配置；没有重启 Java、Python 或 Docker 服务。
- 诊断完成后停止；没有开始修复。
