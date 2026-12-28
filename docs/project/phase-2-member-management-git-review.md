# Phase 2 · 成员管理 Git 入库审查

审查时间：2026-12-25 17:27–17:35（Asia/Shanghai）  
仓库：`D:\enterprise-agent`  
分支：`main`  
`HEAD`：`62c88a74449f530c0f461ed170e5d4dbd790092f`

本次只审查工作区、对照成员管理材料，并整理提交方案。没有执行 `git add`、`git commit`、`git push`、`git reset`、`git checkout` 或 `git clean`。没有修改业务代码或数据库迁移。没有启动 Docker Desktop 或容器。没有连接或修改 `day119accept`。没有部署，没有构建镜像。没有读取或输出 `.env`、`stack.env`、`deploy/integration/.env` 或其他秘密配置内容。

## 最终结论

**可以提交。**

当前未提交内容中，成员管理源码、测试和五份成员管理文档构成一个完整功能单元。没有混入其他功能代码。V1–V12 迁移、员工邀请、注册和登录主流程均无工作区改动。未发现应排除的临时调试代码、生产口令、JWT 或数据库备份进入待提交清单。实现报告和独立真实 HTTP 验收报告中的结果，能与本机已有执行记录对上。

这只表示源码和文档可以进入 Git 提交阶段。它不表示 `day119accept` 已经可以部署。`docs/project/phase-2-member-management-controlled-deployment-plan.md` 的结论仍是存在阻塞项，当前不能进入授权执行部署。Docker Engine 当前不可用，本次没有复核验收栈。

提交时必须排除既有未跟踪文件 `docs/project/phase-2-acceptance-environment-recheck.md`。该文件记录的是 2026-12-23 至 2026-12-24 的验收环境核查，不是成员管理产物。

下面几项不阻止入库，提交时要知情：

1. 授予 `tenant_admin` 时，真实 HTTP 返回 400「请求参数不合法」，与设计文案「成员角色不合法」不完全相同。角色不会被改写。
2. `AuthIntegrationTest`、`IdentityIntegrationTest`、`RegistrationIntegrationTest` 在成员管理实现和验收中未跑，不能算通过。
3. 独立集成验收覆盖的是隔离环境真实 HTTP，没有启动前端页面做浏览器验收。
4. 本机 `backend-java/target/surefire-reports/TEST-com.example.enterprise.config.Phase2MemberPostgresIT.xml` 当前记录的是随后一次无凭据跳过：8 项全部 skipped。真实库 8 项通过记录在实现阶段 Maven 输出中。跳过结果不能当成真实库通过。
5. 受控部署方案第 1.1 节仍写成员管理代码尚未进入当前分支。该表述对应当时工作区状态。提交后如需同步文档，应另开任务，本次不改该文件。

## 1. Git 当前状态

核对命令：

```
git rev-parse --abbrev-ref HEAD
git rev-parse HEAD
git rev-parse origin/main
git status
git diff --cached --stat
git diff --stat HEAD
git stash list
git status --short --untracked-files=all
git status --ignored --short
```

| 项 | 实际值 |
| --- | --- |
| 当前分支 | `main` |
| `HEAD` | `62c88a74449f530c0f461ed170e5d4dbd790092f` |
| 最新提交说明 | `docs: record phase 2 employee invitation git sync` |
| 作者与时间 | `limin`，2026-12-24 11:47:17 +0800 |
| `origin/main` | `62c88a74449f530c0f461ed170e5d4dbd790092f` |
| 相对远程 | `main...origin/main`，ahead/behind 为 0/0 |
| 远程 | `https://github.com/minxm/enterprise-agent.git` |
| 已暂存 | 无 |
| stash | 空 |
| 已跟踪修改 | 3 个文件，36 行新增，5 行删除 |

已修改未暂存：

- `frontend/src/auth/RequireAuth.test.tsx`
- `frontend/src/layouts/MainLayout.tsx`
- `frontend/src/router/index.tsx`

未跟踪：

- `backend-java/src/main/java/com/example/enterprise/member/MemberController.java`
- `backend-java/src/main/java/com/example/enterprise/member/MemberRepository.java`
- `backend-java/src/main/java/com/example/enterprise/member/MemberRequests.java`
- `backend-java/src/main/java/com/example/enterprise/member/MemberService.java`
- `backend-java/src/main/java/com/example/enterprise/member/MemberViews.java`
- `backend-java/src/test/java/com/example/enterprise/config/Phase2MemberPostgresIT.java`
- `backend-java/src/test/java/com/example/enterprise/member/MemberControllerTest.java`
- `backend-java/src/test/java/com/example/enterprise/member/MemberServiceTest.java`
- `docs/project/phase-2-acceptance-environment-recheck.md`
- `docs/project/phase-2-member-management-code-review.md`
- `docs/project/phase-2-member-management-controlled-deployment-plan.md`
- `docs/project/phase-2-member-management-design.md`
- `docs/project/phase-2-member-management-implementation.md`
- `docs/project/phase-2-member-management-integration-acceptance.md`
- `frontend/src/api/members.test.ts`
- `frontend/src/api/members.ts`
- `frontend/src/pages/members/index.tsx`
- `frontend/src/pages/members/members.test.tsx`

`git ls-files` 对成员管理 Java 包、`frontend/src/api/members.ts` 和 `frontend/src/pages/members` 返回空。这些路径尚未进入 `main`。

本报告写入后，工作区会新增未跟踪文件 `docs/project/phase-2-member-management-git-review.md`。

## 2. 成员管理相关文件清单

对照设计、实现、代码审查、集成验收和受控部署方案后，成员管理入库文件如下。实现报告列出的新增和修改文件当前都在工作区中。

### 2.1 修改

| 文件 | 变更 |
| --- | --- |
| `frontend/src/router/index.tsx` | 已登录路由增加 `/members` |
| `frontend/src/layouts/MainLayout.tsx` | 独立调用 `listMembers()` 探测后显示「成员管理」；邀请菜单仍只根据 `listInvitations()` |
| `frontend/src/auth/RequireAuth.test.tsx` | 把 `/members` 列入未登录应跳转登录页的路径 |

这 3 个已跟踪 diff 都只服务成员管理入口、路由和未登录保护。邀请菜单探测逻辑仍保留。

### 2.2 新增：Java 后端

- `backend-java/src/main/java/com/example/enterprise/member/MemberController.java`
- `backend-java/src/main/java/com/example/enterprise/member/MemberService.java`
- `backend-java/src/main/java/com/example/enterprise/member/MemberRepository.java`
- `backend-java/src/main/java/com/example/enterprise/member/MemberRequests.java`
- `backend-java/src/main/java/com/example/enterprise/member/MemberViews.java`

四个接口为 `GET /api/v1/members`、`GET /api/v1/members/{userId}`、`POST /api/v1/members/{userId}/role`、`POST /api/v1/members/{userId}/disable`。控制器、服务和仓储均标注 `@Profile({"dev", "prod"})`。`SecurityConfig` 未改；`/api/v1/members` 走现有 `anyRequest().authenticated()`。权限检查在 `MemberService.openManagedTenant` 中要求 `tenant:manage`。

### 2.3 新增：前端

- `frontend/src/api/members.ts`
- `frontend/src/api/members.test.ts`
- `frontend/src/pages/members/index.tsx`
- `frontend/src/pages/members/members.test.tsx`

### 2.4 新增：测试

- `backend-java/src/test/java/com/example/enterprise/member/MemberServiceTest.java`：12 个 `@Test`
- `backend-java/src/test/java/com/example/enterprise/member/MemberControllerTest.java`：3 个 `@Test`
- `backend-java/src/test/java/com/example/enterprise/config/Phase2MemberPostgresIT.java`：8 个 `@Test`
- `frontend/src/api/members.test.ts`：2 个用例
- `frontend/src/pages/members/members.test.tsx`：5 个用例

源码中的用例数量与实现报告记录的通过数一致。

### 2.5 新增：文档

- `docs/project/phase-2-member-management-design.md`
- `docs/project/phase-2-member-management-implementation.md`
- `docs/project/phase-2-member-management-code-review.md`
- `docs/project/phase-2-member-management-integration-acceptance.md`
- `docs/project/phase-2-member-management-controlled-deployment-plan.md`
- `docs/project/phase-2-member-management-git-review.md`（本报告）

没有遗漏实现和测试所依赖的源码文件。成员管理第一版不需要新迁移，工作区中也没有新增 `V13` 或改动 V1–V12。

## 3. 无关变更和风险文件清单

| 检查 | 结果 |
| --- | --- |
| 其他功能代码改动 | 无。3 个已跟踪 diff 都只服务成员管理入口 |
| V1–V12 迁移 | `git diff HEAD -- backend-java/src/main/resources/db/migration` 无输出 |
| 员工邀请、注册、登录主流程 | `invitation`、`auth`、`identity`、`registration`、`SecurityConfig`、登录页、邀请页均无工作区改动 |
| Python / Compose / Dockerfile | 无未提交修改 |
| 临时调试代码 | 成员管理生产代码中没有 `System.out`、`console.log`、`TODO` 或 `FIXME`。`Phase2MemberPostgresIT` 打印不含口令的库身份行，与邀请套件同类 |
| 待提交清单中的构建产物 | 无。`frontend/dist/` 和 `backend-java/target/` 已被忽略 |
| 待提交清单中的验收脚本和结果 | 无。隔离验收脚本和结果留在仓库外 `D:\WindowsTemp\phase2-member-accept\`，其中 `runtime.env` 本次未读取 |
| 数据库备份或 dump | 未跟踪清单中没有 dump、backup 或 `.sql` 备份文件 |

必须排除、不得进入成员管理提交的文件：

- `docs/project/phase-2-acceptance-environment-recheck.md`  
  既有未跟踪文件。记录 2026-12-23 至 2026-12-24 的验收环境核查和基础容器受控启动。员工邀请部署和 git sync 提交当时已故意留在工作区。它不是成员管理功能或验收产物。

本机存在、但已被 Git 忽略、不得提交的秘密或本地文件：

- `.env`
- `deploy/integration/.env`
- `deploy/stack.env`
- `deploy/stack.auth.env`
- `frontend/.env.development`
- `frontend/.env.production`

`git check-ignore -v` 显示：`deploy/integration/.env` 和 `.env` 由 `.gitignore:5:.env` 忽略，`deploy/stack.env` 由 `.gitignore:13:deploy/stack.env` 忽略。本次没有读取这些文件内容。

测试夹具说明：

- `Phase2MemberPostgresIT` 使用与已入库 `Phase2InvitationPostgresIT` 相同的隔离测试口令常量，以及仅用于该测试进程的 JWT 测试密钥。数据库口令仍从环境变量读取。这不是生产账号，也不是 `day119accept` 口令。
- 集成验收报告记录了专用登录名和租户编码，并写明不记录密码、JWT、邀请令牌或数据库口令。抽查报告和仓库外 `results-rerun.txt`，登录结果只记录 `tokenPresent=True/False`，没有写入 Token 正文。

## 4. 设计、实现、测试及验收材料完整性

| 材料 | 路径 | 完整性 |
| --- | --- | --- |
| 设计 | `docs/project/phase-2-member-management-design.md` | 完整。结论是沿用现有架构，第一版不新增表或字段 |
| 实现 | `docs/project/phase-2-member-management-implementation.md` | 完整。文件清单、四个 API、测试结果和未运行项都已记录 |
| 代码审查 | `docs/project/phase-2-member-management-code-review.md` | 完整。结论是可以进入独立集成验收 |
| 独立真实 HTTP 验收 | `docs/project/phase-2-member-management-integration-acceptance.md` | 完整。结论是通过，可以准备受控部署 |
| 受控部署方案 | `docs/project/phase-2-member-management-controlled-deployment-plan.md` | 完整。结论是存在阻塞项，当前不能进入授权执行部署 |

设计要求的最小范围已经落地：当前租户成员列表、成员详情、普通员工角色调整、普通员工停用、管理员页面和侧栏入口。未做重新启用、管理员任免、审计平台，也未改 `/api/v1/identity/users`。这些与设计排除项一致。

源码对照要点：

- 列表和详情查询不选择 `password_hash`、`token_version`。
- 角色调整请求体只接受 `contract_manager` 或 `approver`，并拒绝未知字段。
- 停用使用单条 `UPDATE`，同时把 `status` 设为 `disabled` 并把 `token_version` 加一。
- 前端角色选项只有两个员工角色。管理员行不显示改角色和停用。
- 普通员工直接打开页面时，列表 403 显示「无权管理成员」。`request.ts` 仍只在 HTTP 401 时清除登录态。

### 4.1 报告结果与已有执行记录

本次没有重跑测试。对照的是实现阶段和验收阶段留下的记录。

| 报告记录 | 已有执行记录 | 对照 |
| --- | --- | --- |
| `MemberServiceTest` 12 通过 | surefire XML：`tests="12" failures="0" skipped="0"`，时间 2026-12-24 13:47:37；Maven 输出 `Tests run: 12, Failures: 0, Errors: 0, Skipped: 0` | 一致 |
| `MemberControllerTest` 3 通过 | 实现阶段 Maven 输出 3 通过。代码审查于 14:14 复跑后，当前 surefire XML 为 `tests="3" failures="0" skipped="0"`，时间 2026-12-24 14:14:21 | 一致 |
| 定向 Mock / 无数据库合计 46 通过 | Maven 输出 `Tests run: 46, Failures: 0, Errors: 0, Skipped: 0`，`BUILD SUCCESS` | 一致 |
| `Phase2MemberPostgresIT` 8 通过 | 实现阶段 Maven 输出 `PHASE2_MEMBER_DB_IDENTITY database=phase2_it user=business_app rolsuper=false jdbc_target=127.0.0.1:55640/phase2_it`，`Tests run: 8, Failures: 0, Errors: 0, Skipped: 0` | 一致 |
| `Phase2InvitationPostgresIT` 15 通过 | 同一轮 Maven 输出 `Tests run: 15, Failures: 0, Errors: 0, Skipped: 0`，合计 23 | 一致 |
| 无凭据时成员和邀请套件跳过 23 | 随后 Maven 输出成员 8 skipped、邀请 15 skipped。当前两份 surefire XML 仍是这次跳过结果，文件时间 2026-12-24 13:49:06 | 一致。跳过不是通过 |
| 前端 Vitest 30 个文件、144 项通过 | 实现阶段 `npm test` 输出 `Test Files 30 passed (30)` | 一致 |
| 前端生产构建产物 `index-DPc7z4xX.js`、`index-DDvDeO1V.css` | 本机 `frontend/dist/assets/` 仍保留这两个文件，时间 2026-12-24 13:48:03。`dist/` 已被忽略，不进入提交 | 一致 |
| 真实 HTTP 12 项验收 | 仓库外 `D:\WindowsTemp\phase2-member-accept\results-rerun.txt` 记录目标 `http://127.0.0.1:18090`。列表 200、员工四接口 403、跨租户 404、授予管理员 400「请求参数不合法」、停用后旧 JWT 401、重新登录 401、未登录 401，与验收报告第 4 节一致 | 一致 |

实现报告已区分 Mock、跳过和真实 PostgreSQL。验收报告已区分第一次 UTF-8 解析失败轮次和第二次有效 HTTP 轮次。代码审查写明当时没有把未复跑的真实库结果记作审查通过项。这些写法与现有记录相符。

本次审查没有重新连接 `phase2_it`，也没有重新打开隔离 Java 进程。上述对照依据的是本机仍保存的 surefire 报告、构建产物、仓库外验收结果文件，以及实现和验收当时的命令输出记录。

### 4.2 提交内容审查结论

1. 不存在不属于成员管理功能的代码修改。唯一应排除的工作区文件是既有验收环境核查报告。
2. 没有修改 V1–V12 数据库迁移。
3. 没有修改员工邀请、注册、登录主流程的业务代码。成员套件只是调用既有邀请和注册服务做回归。
4. 待提交源码和报告中没有临时调试开关、生产测试账号密码或数据库口令。隔离测试夹具口令与已入库邀请套件相同。
5. 报告中的测试和验收结果与已有真实执行记录一致。
6. 没有遗漏成员管理必要源码或测试。不应提交的临时文件目前都不在未跟踪清单中。`phase-2-acceptance-environment-recheck.md` 必须继续留在提交范围之外。

## 5. 推荐提交分组和提交说明

成员管理代码、测试和文档服务于同一功能，适合一个独立提交。受控部署方案虽然结论是暂不能部署，但它是成员管理入库材料的一部分，应与功能一起入库，避免源码已提交而部署方案仍散落在工作区。本审查报告也应进入同一次提交，作为入库决定记录。

不建议把验收环境核查报告拆进这次提交。也不建议把成员管理再拆成后端、前端、文档多次提交：路由、侧栏、API 和页面互相依赖，拆开后中间提交无法单独构成可用功能。

### 建议提交 1：成员管理功能入库

提交范围：第二阶段成员管理第一版源码、测试，以及设计、实现、审查、验收、部署方案和本入库审查报告。

文件清单：

修改：

- `frontend/src/auth/RequireAuth.test.tsx`
- `frontend/src/layouts/MainLayout.tsx`
- `frontend/src/router/index.tsx`

新增：

- `backend-java/src/main/java/com/example/enterprise/member/MemberController.java`
- `backend-java/src/main/java/com/example/enterprise/member/MemberRepository.java`
- `backend-java/src/main/java/com/example/enterprise/member/MemberRequests.java`
- `backend-java/src/main/java/com/example/enterprise/member/MemberService.java`
- `backend-java/src/main/java/com/example/enterprise/member/MemberViews.java`
- `backend-java/src/test/java/com/example/enterprise/config/Phase2MemberPostgresIT.java`
- `backend-java/src/test/java/com/example/enterprise/member/MemberControllerTest.java`
- `backend-java/src/test/java/com/example/enterprise/member/MemberServiceTest.java`
- `frontend/src/api/members.ts`
- `frontend/src/api/members.test.ts`
- `frontend/src/pages/members/index.tsx`
- `frontend/src/pages/members/members.test.tsx`
- `docs/project/phase-2-member-management-design.md`
- `docs/project/phase-2-member-management-implementation.md`
- `docs/project/phase-2-member-management-code-review.md`
- `docs/project/phase-2-member-management-integration-acceptance.md`
- `docs/project/phase-2-member-management-controlled-deployment-plan.md`
- `docs/project/phase-2-member-management-git-review.md`

建议提交说明：

```
feat: add phase 2 member management

Tenant admins can list members, switch employee roles, and disable
ordinary employees without changing invitation, login, or schema.
```

为什么放在一起：

- 后端四个接口、前端页面、路由和侧栏入口必须同时存在，功能才完整。
- 单元测试、真实库测试和前端测试是这次功能的验收证据，应与实现同提交。
- 设计、实现、代码审查、集成验收、部署方案和入库审查记录的是同一功能从设计到可提交的过程。部署方案明确写了代码尚未进入分支，和功能源码一起入库后，后续部署准备可以引用已提交版本。

明确不要加入这次提交：

- `docs/project/phase-2-acceptance-environment-recheck.md`
- 任何 `.env`、`stack.env`、`deploy/integration/.env`
- `frontend/dist/`、`backend-java/target/`
- 仓库外验收脚本、`runtime.env` 和结果文件
- 数据库 dump 或备份

本次审查到此停止。真正执行 `git add` 和 `git commit` 需要下一步指令。提交后是否推送 `origin/main` 也需要单独指令。提交成员管理不等于授权部署 `day119accept`。

## 6. 是否具备进入 Git 提交阶段的条件

**具备进入 Git 提交阶段的条件。最终结论：可以提交。**

理由：

- 当前分支是 `main`，与 `origin/main` 同为 `62c88a7`，工作区没有暂存内容。
- 成员管理相关源码、测试和文档齐全，且与设计、实现、审查、验收材料一致。
- 没有混入其他功能代码，没有改 V1–V12，没有改邀请、注册、登录主流程。
- 没有发现必须先修正才能入库的秘密泄露、临时文件或缺失文件。
- 报告中的测试和真实 HTTP 验收结果能与已有执行记录对上。

进入提交阶段时仍须遵守：

- 只添加第 5 节列出的成员管理文件。
- 继续排除 `docs/project/phase-2-acceptance-environment-recheck.md`。
- 不把忽略规则下的秘密配置、构建产物和仓库外验收文件加入提交。
- 提交不等于部署。Docker Engine 当前不可用，受控部署方案中的阻塞项仍然有效。

本次完成审查报告后停止，等待下一步指令。
