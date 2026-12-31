# Phase 2 · 条款库交付记录

首次记录时间：2026-12-29 17:50–18:00（Asia/Shanghai）  
本次验收更新：2026-12-31 16:07–16:25（Asia/Shanghai）  
收尾更新：2026-12-31 16:42–17:05（Asia/Shanghai）  
仓库：`D:\enterprise-agent`  
分支：`main`  
当前 `HEAD`：`9d346ccb1dfaf983c6fd3cd98912dc5bbea0a296`

条款库第一版已经实现，并在独立环境完成 V13、真实接口、MinIO、浏览器和受影响自动化测试。收尾阶段落实停用保留规则，并在 `phase2_it` 执行 V14 撤销 DELETE。没有部署到 `day119accept`，没有执行生产迁移，没有读取或输出密钥。完整证据见 `docs/project/phase-2-policy-library-integration-acceptance.md`。

## 最终结论

**条款库 V1 已达到隔离环境交付条件，业务规则已落实。生产部署前仍需备份目标库、按顺序执行 V13 和 V14，并重建 Java 和前端。**

- 独立库 `phase2_it` 已由 `business_migrator` 执行 V13，重复迁移为 0。
- 管理员列表、详情、上传登记、下载和停用通过。
- 文件进入隔离 MinIO，元数据写入 `stored_file`，对象键遵循现有 `{tenant_id}/files/{yyyy}/{MM}/{file_id}.{ext}`。
- 普通员工条款接口返回 403；跨租户返回 404；通用文件接口不能再读取或删除条款文件。
- 停用只改 `status`。数据库记录和 MinIO 文件都保留，管理员停用后仍可查看和下载。
- V14 撤销 `business_app` 对 `policy_document` 的默认 DELETE 权限。应用和测试都不硬删除条款。
- 知识入库、RAG 检索和合同审查引用条款仍未接入。
- 本次没有连接 `day119_accept`，没有改验收库。

## 1. 范围

做：

- V13 创建 `business.policy_document`，文件字节放在 `stored_file` 和 MinIO
- 管理员接口：列表、详情、上传登记、下载、停用
- 前端 `/policies` 页面。只有 `policy:manage` 能看到菜单
- 停用保留记录，不物理删除

不做：

- 条款入库到 `agent.knowledge_document`
- 合同审查或知识问答引用条款
- 部署到 `day119accept`

## 2. 实现文件

新增：

- `backend-java/src/main/resources/db/migration/V13__create_policy_document.sql`
- `backend-java/src/main/resources/db/migration/V14__revoke_policy_document_delete.sql`
- `backend-java/src/main/java/com/example/enterprise/policy/*`
- `backend-java/src/test/java/com/example/enterprise/policy/*`
- `frontend/src/api/policies.ts`
- `frontend/src/api/policies.test.ts`
- `frontend/src/pages/policies/*`
- `docs/project/phase-2-policy-library-integration-acceptance.md`
- 本交付记录

修改：

- `frontend/src/layouts/MainLayout.tsx`
- `frontend/src/router/index.tsx`
- `frontend/src/auth/RequireAuth.test.tsx`
- `frontend/src/pages/dashboard/index.tsx`
- `backend-java/src/test/java/com/example/enterprise/config/Phase2InvitationPostgresIT.java`
- `backend-java/src/main/java/com/example/enterprise/file/StoredFileService.java`
- `backend-java/src/main/java/com/example/enterprise/file/StoredFileRepository.java`
- `backend-java/src/test/java/com/example/enterprise/file/StoredFileServiceTest.java`

工作区还保留先前未跟踪文档 `docs/project/phase-2-acceptance-environment-recheck.md` 和 `docs/project/phase-2-member-management-delivery.md`，它们不是本次条款库实现文件。

## 3. 本次修复

1. 已被条款引用的文件不再出现在通用 `/api/v1/files` 列表、详情、下载和删除中，避免只有 `contract:read` 的员工绕过 `policy:manage`。
2. 条款下载改为 `StoredFileService.openPolicyFile`，不再走合同文件权限检查。
3. 保存条款后清空上传控件中的已选文件名。

## 4. 验收摘要

| 项 | 结果 |
| --- | --- |
| 独立库 | `phase2_it`，`127.0.0.1:55640`，标记 `phase2-it-persist-2026-12-18` |
| V13 | 首次执行 1 个版本，checksum `-533455414`，文件 SHA-256 `CBBF376378DA110F7775B90CB9EB52015833100DFD644EF91298BB28CF5340DA` |
| 隔离 Java | `prod`，`127.0.0.1:18090`，日志「business schema 兼容，未执行迁移」 |
| 隔离 MinIO / Redis | `127.0.0.1:19040` / `127.0.0.1:56641` |
| 真实 HTTP | 管理员流程、员工 403、跨租户 404、非法文件、重复标题、重复停用均符合预期 |
| 浏览器 | 管理员上传、下载、停用通过；员工无菜单，直接打开显示无权且保持登录 |
| Java 单元测试 | 21 通过 |
| `Phase2InvitationPostgresIT` / `Phase2MemberPostgresIT` | 15 + 8 通过，目标仅为 `phase2_it` |
| 前端测试和 `tsc --noEmit` | 通过 |

Python 未启动。条款库 V1 不访问 Agent Runtime，也不让 Python 访问业务库。

## 5. 停用和删除规则

- 停用把 `policy_document.status` 从 `active` 改为 `disabled`，并更新 `updated_by`、`updated_at`。
- 停用后条款仍出现在列表和详情中。前端保留下载按钮，去掉停用按钮。
- `stored_file.status` 保持 `ready`，MinIO 对象不删除。
- 应用代码和测试都不执行 `DELETE FROM business.policy_document`。
- V13 只授予 SELECT、INSERT、UPDATE。初始化脚本的默认权限还会带上 DELETE，因此 V14 撤销该 DELETE。
- 2026-12-31 在 `phase2_it` 上，V14 checksum 为 `25602934`，文件 SHA-256 为 `6EFB143D89C0B474DF5CF376B3AB1461DC33BFC3DC3EF9504945D368969F941A`。`business_app` 的 DELETE 为 false，直接删除返回 SQLSTATE `42501`，原有 4 行以及回归新增的停用行都还在。

## 6. 遗留问题

1. 尚未部署。目标库上线前必须先备份，再执行 V13 和 V14，然后重建 Java 和前端。
2. 条款尚未入库，也不能作为审查或问答依据。
3. 前端没有独立详情页。列表和详情接口已覆盖查看。
4. 本机开发库 `5432` 未执行 V13 或 V14。
5. 多 Agent、记忆 V2.0 和 Grant 迁移的既有部署阻塞仍然存在。

此前 2026-12-29 记录中的「尚未在真实 PostgreSQL 执行 V13」已经由本次独立环境验收补齐。该结论不能外推为 `day119accept` 已部署。
