# Phase 6.2.1：隔离环境业务验收账号准备审查

审查日：2026-12-09。只读。没有读取 `deploy/stack.env` 或 `.env`，没有读取密码、密码 Hash 或 JWT 密钥，没有改账号、数据库、配置或服务。

## 1. 现有账号初始化机制

| 机制 | 是否存在 | 依据 |
| --- | --- | --- |
| 开发测试里的建用户方法 | 有，但不能用于运行中的隔离环境 | `IdentityService.createUser` 和 `assignRole` 只被 Java 集成测试在测试事务里调用。没有对应的 HTTP 接口 |
| 隔离环境专用建号任务 | 无 | Compose 初始化脚本只建角色和 schema，不插入业务用户。`database/postgres/seed` 在架构文档里被提到，仓库中没有这个目录，Compose 也不会执行它 |
| 受保护的管理员初始化 | 无运行时流程 | 没有启动任务或迁移会创建管理员。Flyway V1 只建表和权限目录 |
| 注册或密码重置接口 | 无 | `AuthController` 只有 `POST /api/auth/login` 和 `POST /api/auth/logout`。`IdentityController` 只有查询和角色检查 |
| 验收账号说明 | 有用法，没有可提交的口令 | `docs/operations/demo-walkthrough.md` 写明登录走前端，口令放在 Git 忽略的 `deploy/stack.env`。示例文件 `deploy/stack.env.example` 只有空的 `SMOKE_PASSWORD=` 占位，没有口令 |

`day119_accept` 的只读计数（不含登录名和密码）：租户 `day119`、`day120x`、`day121`、`day121x` 都是 `active`。用户数分别是 2、1、2、1。每个租户有 1 条 `tenant_admin` 角色分配。账号已经存在，口令不在仓库和本次可见的非敏感状态里。

## 2. 登录链路

`POST /api/auth/login`，JSON 字段为 `tenantCode`、`username`、`password`。服务按租户编码找到租户，再按该租户内的登录名核对口令。租户和用户都必须是 `active`。失败统一返回 401，不区分用户不存在和口令错误。

登录成功后 JWT 放在浏览器 `sessionStorage`。前端登录页就是这条正常流程，不需要单独的验收入口。后续请求由 Java 按令牌里的用户和租户做权限检查。本次没有尝试登录，也没有猜测口令。

## 3. 合同审查和知识问答所需权限

固定角色与权限在 `IdentityService`：

| 角色 | 权限 |
| --- | --- |
| `tenant_admin` | `tenant:manage`、`contract:read`、`contract:write`、`contract:submit`、`approval:decide`、`policy:manage`、`memory:read_tenant`、`memory:manage_tenant` |
| `contract_manager` | `contract:read`、`contract:write`、`contract:submit` |
| `approver` | `contract:read`、`approval:decide` |

业务接口的实际检查：

- 知识入库和合同读取：`contract:read`（`ContractKnowledgeLookup`）。
- 创建审查并启动工作流：`contract:submit`（`ApprovalService`）。
- 批准或驳回：`approval:decide`。
- 知识问答流会把 `memory:read_tenant` 传给 Python，表示能否按租户范围读取。该权限只配在 `tenant_admin` 上。

因此一次完整的入库、问答、审查和审批，需要同一租户里的 `tenant_admin`，或者同时持有 `contract:read`、`contract:submit`、`approval:decide` 和 `memory:read_tenant` 的用户。隔离库里四个租户都已有 `tenant_admin` 分配。仅有 `contract_manager` 不足以覆盖租户级知识问答。

## 4. 三种方案

### A. 使用已有且由用户掌握凭据的验收账号

可行，而且是当前唯一安全路径。隔离库里已有管理员用户。口令由当初填写 `deploy/stack.env` 的人掌握，演示文档也把登录交给这个人。代理不读取该文件，就不接触口令。

风险：如果当事人已经忘记口令，这条路径失效。不能靠猜口令或读 Hash 找回。

### B. 通过已有的受授权初始化机制新建账号

不可行。不存在面向隔离环境、可在不直写数据库的情况下创建用户的受授权流程。`createUser` 不是对外接口，种子目录也不在仓库和启动路径中。若把测试代码或直接 `INSERT` 当成机制，就会违反本次边界。

### C. 没有机制时的人工步骤

在 A 的口令仍然有效时，不需要新步骤。若口令已丢失，当前没有安全的补救机制。这时应停止验收，由环境管理员在另一次明确授权的任务中准备账号。本次不能重置密码、插入用户或加接口。

## 5. 推荐方案

采用 **A**。

由掌握隔离环境登录口令的人，在前端登录页使用已有 `tenant_admin` 完成后续模型验收。口令只留在该用户本人的输入中，不贴进对话、日志或仓库。代理侧继续不读取 `stack.env`。

不采用 B。不在本次执行 C 里的任何写操作。

## 6. 需要用户完成的操作

1. 确认自己仍记得当初写进 `deploy/stack.env` 的 `SMOKE_PASSWORD`，以及对应的租户编码和用户名。这些值不要发给代理，也不要写入 Git。
2. 浏览器只打开 `day119accept` 的前端地址，用该租户的管理员登录。
3. 登录成功后，再用这个会话做知识入库、问答和合同审查。记录状态码和业务结果，不记录 Token 或口令。
4. 如果口令已经丢失：停止。不要要求代理读环境文件、读密码 Hash 或改数据库。需要另开一个被授权的账号准备任务后才能继续 Phase 6.2 的业务链路。

## 7. 本次未做的事

没有读取 `deploy/stack.env` 或 `.env`。没有查询密码 Hash、JWT 密钥或其他密钥。没有登录尝试。没有新增、修改、禁用用户，没有改权限、迁移、重启或改配置。只读查询限定在 `day119_accept` 的租户、用户数量和角色分配数量。
