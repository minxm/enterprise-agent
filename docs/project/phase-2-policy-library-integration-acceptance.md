# Phase 2 · 条款库独立环境交付验收

验收时间：2026-12-31 16:07–16:25（Asia/Shanghai）  
仓库：`D:\enterprise-agent`  
分支：`main`  
`HEAD`：`9d346ccb1dfaf983c6fd3cd98912dc5bbea0a296`

本次以现有条款库实现和 `docs/project/phase-2-policy-library-delivery.md` 为基准，在与 `day119accept` 隔离的环境完成 V13、真实 HTTP、MinIO、浏览器和受影响自动化测试。收尾阶段又在同一隔离库执行 V14，撤销 `business_app` 对 `policy_document` 的 DELETE。没有执行生产迁移，没有重置数据库或数据卷，没有读取或输出密钥、Token 或口令。

## 结论

**条款库 V1 已达到隔离环境交付条件。**

独立库 `phase2_it` 已由 `business_migrator` 执行 V13。管理员可以完成列表、详情、上传登记、下载和停用。文件字节进入隔离 MinIO，元数据写入 `business.stored_file`。普通员工访问条款接口返回 403，跨租户访问返回 404。停用后记录保留，管理员仍可下载，员工仍被拒绝。知识入库、RAG 检索和合同审查引用条款仍未接入，这是后续需求，不是本次缺口。

通过只表示隔离环境可以交付。生产部署前仍需单独审批：备份目标库、按顺序执行 V13 和 V14、重建 Java 和前端。当前验收库若仍停在 V12，不能直接替换带条款库的 Java。

## 1. 实现核对和必要修复

V13、Java 接口和前端页面的主路径一致：

| 能力 | 实现 |
| --- | --- |
| 表 | `business.policy_document`，引用 `stored_file`，状态 `active` / `disabled` |
| 权限 | `policy:manage`，租户取自 JWT / `TenantContext` |
| 接口 | `GET /api/v1/policies`、`GET /{id}`、`POST /`、`GET /{id}/download`、`POST /{id}/disable` |
| 页面 | `/policies`，管理员可见菜单；员工直接打开显示「无权管理条款库」 |
| 文件 | 复用现有 `StoredFileService`、桶 `enterprise-agent`、对象键 `{tenant_id}/files/{yyyy}/{MM}/{file_id}.{ext}` |

核对中发现并修复了两处必要问题：

1. 通用文件接口原先只检查 `contract:read`。合同管理员和审批人都有该权限，因此可能通过 `GET /api/v1/files`、`GET /api/v1/files/{fileId}`、下载和删除读到或删掉条款文件。现已把已被 `policy_document` 引用的文件从通用文件列表、详情、下载和删除中排除。条款下载改走 `openPolicyFile`，只在条款接口完成 `policy:manage` 检查后读取。
2. 保存条款后，上传控件仍显示刚才选中的文件名。现已在提交后重建上传控件。

未改动的设计选择：

- 对象键沿用现有 `stored_file` 规则，不另写 `{tenant_id}/policies/{policy_id}/{file_id}`。这与「遵循现有 MinIO 和租户隔离机制」一致。
- 停用只改条款状态，不删除 `stored_file` 和 MinIO 对象。管理员停用后仍可下载，便于核对留存文件。
- 前端没有单独详情页。列表已展示标题、文件名和状态，详情由 `GET /api/v1/policies/{id}` 提供。
- 相同标题可以重复登记。重复停用返回当前停用记录，保持幂等。

## 2. 环境身份和隔离证明

不能只凭端口判断环境。本次同时核对了容器、Compose 项目、数据卷、数据库名、标记表和角色属性。

### 2.1 独立 PostgreSQL

验收开始时 `phase2-it-postgres` 容器不存在，数据卷 `phase2-it-postgres-data` 仍在。本次用原 Compose 文件重新创建容器并挂回该卷，没有执行 `docker compose down -v`，没有重置数据卷。

| 项 | 实际值 |
| --- | --- |
| 容器 | `phase2-it-postgres` |
| 状态 | `running`，healthy |
| 启动时间 | `2026-12-31T08:14:09.531810603Z` |
| Compose 项目 | `phase2-it` |
| Compose 文件 | `deploy/integration/docker-compose.phase2-it.yml` |
| 端口 | `127.0.0.1:55640->5432` |
| 数据卷 | `phase2-it-postgres-data` |
| 数据库 | `phase2_it` |
| 标记 | `public.phase2_it_marker=phase2-it-persist-2026-12-18` |
| 服务器 | PostgreSQL 16.15，pgvector 0.8.7 |
| `business_app` / `business_migrator` | 均非超级用户 |

迁移前 Flyway 为 V1–V12，`business.policy_document` 不存在。迁移后历史为 V1–V13，V13 checksum `-533455414`，安装账号 `business_migrator`。重复迁移执行 0 个版本。标记表在迁移和测试后仍在。

### 2.2 独立 Redis 和 MinIO

| 依赖 | 实际值 |
| --- | --- |
| Redis | 容器 `phase2-policy-accept-redis`，`127.0.0.1:56641`，`PING` 返回 `PONG` |
| MinIO | 容器 `phase2-policy-accept-minio`，API `127.0.0.1:19040`，`/minio/health/live` 返回 200 |
| 桶 | `enterprise-agent`，由 Java 在首次写入时创建 |
| Java | 本机 `prod` 进程，`127.0.0.1:18090` |
| 前端 | 本机 Vite，`127.0.0.1:5173`，代理到 `18090` |
| Python | 未启动。条款库 V1 不调用 Agent Runtime |

运行密钥只放在仓库外 `D:\WindowsTemp\phase2-policy-accept\runtime.env`，本报告不记录。

### 2.3 与 day119accept 的边界

本次没有连接 `day119_accept`，没有对验收库执行 V13，没有读写 `day119accept` 数据卷。

Docker Desktop 在本次启动后，按既有 `unless-stopped` 策略自动拉起了 `day119accept-java-1`、`day119accept-frontend-1` 和 `day119accept-python-1`。`day119accept-postgres-1`、Redis 和 MinIO 保持 exited，启动时间仍为 `2026-12-29T06:19:23.949035796Z`。这些自动拉起不是本次部署，验收流量也没有打到 `18080` / `18081` / `55721`。

本机 `enterprise-agent` 基础设施在 Docker 启动后恢复运行，端口为 `5432` / `6379` / `9000`。本次没有对该库执行 V13。

## 3. V13 执行结果

官方迁移命令在 `backend-java` 以 profile `migrate`、用户 `business_migrator`、目标 `127.0.0.1:55640/phase2_it` 执行。

| 项 | 结果 |
| --- | --- |
| 首次迁移 | `business schema 迁移完成，新执行 1 个版本` |
| 重复迁移 | `business schema 没有待执行的迁移` |
| V13 文件 SHA-256 | `CBBF376378DA110F7775B90CB9EB52015833100DFD644EF91298BB28CF5340DA` |
| RLS | `relrowsecurity=true`，`relforcerowsecurity=true`，策略 `tenant_isolation` |
| 约束 | 标题长度、状态枚举、`(tenant_id, file_id)` 唯一、文件和用户复合外键均存在 |
| Java 启动 | 日志：`business schema 兼容，未执行迁移` |
| `prod` 健康检查 | `GET /actuator/health` 返回 200 |

`business_app` 对 `policy_document` 具备 SELECT、INSERT、UPDATE。V13 写入历史后不能改文件，因此 V14 单独撤销默认权限带来的 DELETE。应用层停用只做 UPDATE，不物理删除。

## 4. 真实接口验收

HTTP 目标为 `http://127.0.0.1:18090`。账号全部走正式注册、登录、邀请和接受邀请。结果原文在仓库外 `D:\WindowsTemp\phase2-policy-accept\results.txt`。报告不记录密码、JWT 或邀请令牌。

| 标识 | 用途 |
| --- | --- |
| 租户 A `reg-94369735aef745049056f5cebb153cd5` | 主验收租户 |
| `placcadm20261231a` | 租户 A 管理员 |
| `placcemp20261231a` | 租户 A 员工，角色 `contract_manager` |
| 租户 B `reg-c8e26287f2954a1e931a3113cc1a0497` | 跨租户对照 |
| `placcadm20261231b` | 租户 B 管理员 |
| `placcemp20261231b` | 租户 B 员工，角色 `approver` |

### 4.1 管理员完整流程

| 步骤 | 结果 |
| --- | --- |
| 空列表 | 200，0 条 |
| 上传 `policy-clause.txt`，标题「账期制度」 | 200，`status=active`，`extension=txt`，`byteSize=39`，checksum `07eaa0138a9621cafa11aa54b103cc81eeb6a06d76b9dafa7ea39c611509a012` |
| 列表 | 200，含刚登记条款 |
| 详情 | 200，返回同一 `id` 和 `fileId` |
| 下载 | 200，正文与上传文件一致，`Content-Disposition` 含原文件名 |
| 停用 | 200，`status=disabled` |
| 再次停用 | 200，仍为 `disabled` |
| 停用后详情 | 200，记录仍在 |
| 停用后下载 | 200，正文仍与原文件一致 |

### 4.2 权限、隔离和非法输入

| 场景 | 结果 |
| --- | --- |
| 未登录列表 | 401，「未认证」 |
| 员工列表、详情、上传、下载、停用 | 403，「无权管理条款库」，响应不含条款数据 |
| 员工通用文件列表 | 200，不含条款 `fileId` |
| 员工通用文件详情和下载 | 404，「文件不存在」 |
| 管理员用通用文件接口读取或删除条款文件 | 404，「文件不存在」 |
| 租户 B 列表 | 200，不含租户 A 条款 |
| 租户 B 详情、下载、停用租户 A 条款 | 404，「条款不存在」 |
| 空白标题 | 400，「条款标题不合法」 |
| `.exe` 或伪 PDF | 400，「不支持的文件类型」 |
| 空文件 | 400，「文件不能为空」 |
| 相同标题再次上传 | 200，生成新条款 |
| 不存在的条款 | 404，「条款不存在」 |
| 员工在停用后下载条款接口 | 403，「无权管理条款库」 |

### 4.3 数据库和 MinIO

条款 `40b54b6d-0452-4571-84dc-58803d6867ce` 属于租户 `47fd07e4-c547-45e5-8f7b-1b7a5c46d486`。对应 `stored_file` 为 `ready`，桶 `enterprise-agent`，对象键 `47fd07e4-c547-45e5-8f7b-1b7a5c46d486/files/2026/12/7d9f07ae-4859-4468-9eef-eac8c66e42b1.txt`。停用后该文件行仍为 `ready`。

隔离 MinIO 中该对象存在，大小 39 字节。下载文件 SHA-256 与库中 checksum 一致。重复标题对应的第二个对象也存在。

以 `business_app` 设置租户 B 的 `app.tenant_id` 后，租户 A 的条款行和文件行均不可见。验收期间 `phase2_it` 上只看到 `business_app` JDBC 连接和本次核对用的 `phase2_admin`，没有出现 `day119_accept`。

## 5. 浏览器验收

前端：`http://127.0.0.1:5173`，代理到隔离 Java。浏览器：本机 Chrome，Playwright 驱动。截图在仓库外 `D:\WindowsTemp\phase2-policy-accept\`。

| 步骤 | 结果 |
| --- | --- |
| 管理员登录 | 进入 `/dashboard`，侧栏出现「条款库」 |
| 打开 `/policies` | 可见已登记条款、启用/停用状态、下载和停用按钮 |
| 上传 `browser-policy.txt` | 新行出现；保存后上传控件不再保留旧文件名 |
| 下载 | 浏览器得到 `browser-policy.txt`，正文与上传内容一致 |
| 停用 | 该行变为「停用」，停用按钮消失，下载按钮仍在 |
| 员工登录 | 侧栏无「条款库」「成员管理」「员工邀请」 |
| 员工直接打开 `/policies` | 显示「无权管理条款库」，仍保持登录 |
| 窄屏 390px | 无权限提示仍可见 |

Python 未启动。工作台的 Agent 健康检查失败不影响条款库页面操作。

## 6. 自动化测试

只跑了受本次改动影响的测试。

| 命令 | 结果 |
| --- | --- |
| `mvn -Dtest=PolicyServiceTest,PolicyControllerTest,StoredFileServiceTest,FileRulesTest test` | 21 通过，0 失败。其中 `PolicyServiceTest` 7、`PolicyControllerTest` 4、`StoredFileServiceTest` 5、`FileRulesTest` 5 |
| `PHASE2_IT_DATABASE=phase2_it` 且目标 `127.0.0.1:55640/phase2_it` 时运行 `Phase2InvitationPostgresIT,Phase2MemberPostgresIT` | 邀请 15、成员 8，全部通过，0 跳过。迁移校验 13 个版本，`executed=0` |
| `npm test -- src/api/policies.test.ts src/pages/policies/policies.test.tsx src/auth/RequireAuth.test.tsx` | 3 个文件、6 项通过 |
| 上传控件修复后重跑 `src/pages/policies/policies.test.tsx` | 2 项通过 |
| `npx tsc --noEmit` | 通过 |

没有重跑无关全量套件。`FileIntegrationTest` 依赖本机 `dev` 数据源和 MinIO，且本机 `5432` 库未执行 V13，本次没有把它当作通过证据。跳过或未跑的测试不能写成通过。

## 7. 遗留问题

1. 尚未部署。生产或 `day119accept` 上线前必须先备份，再以 `business_migrator` 按顺序执行 V13 和 V14，然后重建 Java 和前端。当前验收库若仍是 V12，直接替换新 Java 会因 `BusinessSchemaGuard` 失败。
2. 条款尚未进入 `agent.knowledge_document`，合同审查和知识问答也不能引用条款。这是后续需求。
3. 架构文档中的条款对象键和 `index_status` 仍是入库后的目标形态。V1 复用 `stored_file`，没有 `index_status`。
4. 前端没有独立详情页。
5. 本机 `enterprise-agent` 开发库本次未执行 V13 或 V14。依赖该库的文件集成测试需要先在隔离或开发库完成迁移后再跑。
6. 多 Agent、长期记忆 V2.0 和 Grant 迁移的既有部署阻塞仍然存在，与条款库 V1 隔离验收分开处理。

## 8. 生产部署前仍需解决的事项

- 对目标库做备份和恢复核对。
- 在目标库按顺序执行 V13 和 V14，确认历史到达 14，且 `business_app` 不能写 Flyway 历史、不能删除 `policy_document`。
- 重建并替换 Java 与前端。条款库 V1 不要求同时替换 Python。
- 部署后用目标环境管理员和员工账号重做列表、上传、下载、停用和越权检查。
- 在完成上述步骤前，不要把本次隔离验收写成 `day119accept` 已上线。

## 9. 2026-12-31 收尾：停用保留与撤销 DELETE

规则已确定：停用只改变有效状态；数据库记录和 MinIO 文件保留；管理员停用后仍可查看和下载；普通员工仍被拒绝；跨租户仍隔离。

代码和测试中没有 `DELETE FROM business.policy_document`。现有删除语句针对合同、版本、角色和 `stored_file`，不依赖条款表 DELETE。因此 V14 只撤销 `business_app` 对该表的 DELETE，不改其他表。

| 项 | 结果 |
| --- | --- |
| V14 执行 | `phase2_it` 新执行 1 个版本，checksum `25602934`，安装账号 `business_migrator` |
| V14 文件 SHA-256 | `6EFB143D89C0B474DF5CF376B3AB1461DC33BFC3DC3EF9504945D368969F941A` |
| `business_app` 权限 | SELECT、INSERT、UPDATE 为 true，DELETE 为 false |
| 直接删除 | SQLSTATE `42501`，删除前后可见行数都是 4 |
| `Phase2InvitationPostgresIT` | 15 通过，历史为 V1–V14，重复迁移 0 |
| `PolicyServiceTest` / `PolicyControllerTest` / `StoredFileServiceTest` | 7 + 4 + 5 通过 |
| 回归 HTTP | 管理员停用后详情 200、下载 200 且正文一致；员工列表和下载 403；跨租户详情和下载 404 |
| 回归条款 | `8e6d2594-adaa-43db-b661-fa937cd2b384`，`stored_file` 仍为 `ready`，MinIO 对象大小 39 |
| 收尾复跑 | 2026-12-31 17:06–17:07 再次跑同一组 31 项测试，全部通过、0 跳过；HTTP 复跑条款 `a8db3d05-ee7c-4558-905c-1302492cc0c3` 仍满足停用后管理员可下载、员工 403、跨租户 404 |

`day119accept` PostgreSQL 在收尾前后都是 exited。没有启动或迁移它。
