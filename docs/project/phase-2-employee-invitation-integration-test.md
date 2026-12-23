# Phase 2 · 员工邀请真实 PostgreSQL 集成测试

测试时间：2026-12-22

本次在独立持久化库 `phase2_it`、Flyway V12 上重新验证员工邀请闭环。没有连接 `day119accept`、生产库或旧 `it_day104`。没有新增迁移，没有修改 V1 至 V12，没有修改邀请业务实现，没有部署或重启验收服务，没有删除数据卷，没有执行 `docker compose down -v` 或 Docker 全局清理，没有提交或推送 Git。

2026-12-18 的 V11 结果仍是当时的记录。本报告以本次 V12 后的重跑为准。

## 结论

**A. 集成测试通过**

员工邀请的真实 PostgreSQL 测试在 V12 之后通过。只有 `tenant_admin` 的租户能被 V12 规则补齐员工角色，随后可以接受邀请。已有完整角色的租户没有产生重复数据。测试结束后没有租户缺少标准员工角色，测试前已有的 99 条角色指纹全部未变。

下面各类结果分开计数。Mock、跳过和未执行都不算真实数据库通过。

| 类别 | 结果 |
| --- | --- |
| 源码检查 | 完成 |
| Mock / 无数据库测试 | 31 个通过，失败 0，跳过 0 |
| 真实 PostgreSQL：`Phase2InvitationPostgresIT` | 15 个，通过 15，失败 0，跳过 0 |
| 前端 Vitest | 137 个通过，失败 0，跳过 0 |
| 前端生产构建 | 退出码 0 |
| 身份、注册、登录的全量开发环境集成测试 | 未执行，不算通过 |

## 1. 源码检查

已核：

- V10 邀请表、角色检查约束只允许 `contract_manager` 和 `approver`，令牌列只存 SHA-256 十六进制。
- V11 在触发时重读邀请最终行。
- V12 只插入缺失的员工角色，并且只给本次新角色写入 Java 正式权限。`approver` 为 `contract:read`、`approval:decide`。`contract_manager` 为 `contract:read`、`contract:write`、`contract:submit`。
- `InvitationService` 创建时校验角色白名单，接受时按当前租户 `findRoleByCode`，找不到则「邀请角色不可用」。
- `IdentityService` 正式映射未改。
- `Phase2InvitationPostgresIT` 只连接 `127.0.0.1:55640/phase2_it`。缺角色用例仍会暂时删除本测试租户的 `approver`，但在 `finally` 中按标准权限恢复。测试结束时检查没有任何租户缺少员工角色。

实施前核对：

1. Flyway 历史停在 V12。
2. V1 至 V12 全部 `success = true`。
3. V12 校验和为 `-1447849604`，与 2026-12-22 首次应用时相同。
4. 邀请测试通过注册或专用夹具创建自己的租户。缺角色删除受 RLS 限制，只作用于当前测试租户。
5. 原缺角色用例若不恢复，会留下缺少 `approver` 的测试租户。本次先补上恢复，再执行测试。

## 2. 数据库身份和迁移状态

| 项 | 值 |
| --- | --- |
| Compose project | `phase2-it` |
| 容器 | `phase2-it-postgres`，healthy，启动时间仍是 `2026-12-22T08:36:45.025117719Z` |
| 绑定 | `127.0.0.1:55640` |
| 数据库 | `phase2_it` |
| 数据卷 | `phase2-it-postgres-data` |
| 持久化标记 | `phase2-it-persist-2026-12-18` |
| 测试前历史 | V1 至 V12，全部成功 |
| 测试账号 | 迁移 `business_migrator`，业务 `business_app` |

测试进程内身份：

- `current_database()` = `phase2_it`
- `current_user` = `business_app`
- `rolsuper` = false
- `server_version` 以 `16.15` 开头
- JDBC 目标 `127.0.0.1:55640/phase2_it`

`BusinessSchemaMigration.runOnce` 日志：当前版本 12，无需迁移。测试日志：`PHASE2_MIGRATION executed=0 repeat=0`，版本列表为 `1:true` 至 `12:true`。

测试后历史仍是 12 行，V12 校验和仍是 `-1447849604`。`role`、`role_permission`、`user_role`、`employee_invitation`、`employee_invitation_audit` 仍是 `FORCE ROW LEVEL SECURITY`。持久化标记仍在。

凭据只从本机环境读入进程，没有写入本报告。

## 3. Mock / 无数据库测试

运行时没有设置数据库口令。这些不是真实数据库测试。

| 类 | 通过 | 失败 | 跳过 | 性质 |
| --- | --- | --- | --- | --- |
| `InvitationServiceTest` | 16 | 0 | 0 | Mockito，不连接数据库 |
| `JwtServiceTest` | 10 | 0 | 0 | 无数据库 |
| `TenantContextTest` | 5 | 0 | 0 | 无数据库 |

合计 31 个通过，退出码 0。

## 4. 真实 PostgreSQL 测试

`Phase2InvitationPostgresIT`：15 个，通过 15，失败 0，跳过 0，退出码 0。

### 4.1 邀请闭环

创建：

- 管理员只能在当前租户创建邀请。
- 没有 `tenant:manage` 的用户返回 403。
- 请求体里的 `tenantId` 被拒绝。
- 角色只接受 `contract_manager` 和 `approver`。直接插入 `tenant_admin` 被数据库拒绝。
- 同一登录名已有未过期邀请时返回冲突。
- `token_hash` 等于明文令牌的 SHA-256，明文不入库、不进审计、不进日志。

接受：

- 正确令牌创建的账号属于邀请租户，角色与邀请一致。
- 密码以 `$2` 开头的编码保存，并能按现有口令校验匹配。
- 错误令牌、错误租户编码返回「邀请无效」。
- 过期、撤销、已使用令牌分别被拒绝。
- 接受时改登录名返回「邀请对象不一致」。
- 同一登录名可以在另一个租户单独建账号。

事务：

- 同租户登录名冲突时，邀请回到 `pending`，不留下新角色关联。
- 暂时删掉本测试租户的 `approver` 后再接受，返回「邀请角色不可用」，邀请仍是 `pending`，没有新建账号。随后恢复该租户的标准 `approver`。
- 临时收回审计表 `INSERT` 后再接受，接受失败并回滚。`finally` 中授回权限。
- 同一邀请的两个并发接受只有一个成功。

隔离和权限：

- 租户 B 看不到、改不了租户 A 的邀请。
- `app.tenant_id` 置空后，邀请可见行数为 0。
- `business_app` 对邀请表无 `DELETE`，对审计表无 `UPDATE/DELETE`，对 Flyway 历史只有 `SELECT`。建表和伪造历史返回 SQLSTATE `42501`。
- 本库上的注册和登录可用。错误口令返回 401。

### 4.2 V12 回归

- 新建只有 `tenant_admin` 的专用租户后，执行与 V12 相同的 SQL。该租户得到三个角色。原 `tenant_admin` ID 不变。
- 新补齐的 `approver` 权限恰好是 `contract:read`、`approval:decide`，没有 `contract:submit`。
- 新补齐的 `contract_manager` 权限恰好是 `contract:read`、`contract:write`、`contract:submit`。
- 再次执行同一 SQL，角色数仍是 3，角色 ID 不变。
- 该租户随后能创建并接受 `approver` 与 `contract_manager` 邀请。被邀请审批人具备 `approval:decide`，不具备 `contract:submit` 或 `tenant:manage`。
- 另一个租户看不到这些新角色 ID，也不能把它们赋给自己的用户。
- 已有三个角色的注册租户再次执行 V12 SQL 后，三个角色 ID 和 `tenant_admin` 权限集合不变。
- 2026-12-22 留下的夹具租户 `v12-complete-20261222` 的 `contract_manager` ID 仍是 `b2222222-2222-4222-8222-222222222202`。漂移租户的 `approver` 仍保持 `approval:decide`、`contract:read`、`contract:submit`。

Flyway 本身不会重跑已成功的 V12。上述再次执行是测试里用 `business_migrator` 重放同一份 V12 SQL，用来证明补齐规则可重复，并且不改已有角色。

## 5. 前端 Vitest 和生产构建

`frontend` 目录：

| 项 | 结果 |
| --- | --- |
| `npm test`（`vitest run`） | 退出码 0；28 个文件通过；137 个测试通过；失败 0；跳过 0 |
| `npm run build`（`tsc --noEmit` 与 `vite build`） | 退出码 0 |

构建产物为 `dist/assets/index-DDvDeO1V.css` 和 `dist/assets/index-DCM0fknd.js`。Vite 提示单个 JS 块超过 500 kB，构建本身成功。没有部署。

## 6. 未执行和跳过的测试

本次真实库运行没有失败，也没有跳过。

以下全量 Spring 测试需要 `dev` 配置、开发库和 Redis。本次没有为它们改连验收库，也没有把它们算作通过：

| 类 | 状态 |
| --- | --- |
| `AuthIntegrationTest` | 未执行 |
| `IdentityIntegrationTest` | 未执行 |
| `RegistrationIntegrationTest` | 未执行 |

未覆盖：邮件或短信发送、邀请码、部门、计费、账号切换。没有用浏览器点选页面。

## 7. 测试数据清理

测试前：33 个租户，99 个角色，430 条 `role_permission`，36 条 `user_role`。没有租户缺少员工角色。

测试后：51 个租户，153 个角色，664 条 `role_permission`，63 条 `user_role`。新增 18 个测试租户、54 个角色，正好是每个新租户三个标准角色。

清理结果：

- 测试前 99 条角色指纹在测试后全部仍在，ID、名称和权限集合未变。
- 没有 `(tenant_id, code)` 重复。
- 没有租户缺少 `contract_manager` 或 `approver`。
- 缺角色用例删除的是本测试新建租户上的 `approver`，结束后已按标准权限恢复。
- 没有删除非本测试创建的角色或权限。
- 测试租户留在 `phase2_it` 中，与此前邀请集成测试的做法相同。没有重建数据库，没有删除数据卷。

## 8. Git 工作区

没有提交，也没有推送。本次为满足“测试结束后不留下被删除的标准角色”和 V12 回归，更新了 `Phase2InvitationPostgresIT`。没有改业务实现，没有改 V1 至 V12。

## 明确结论

V12 之后，员工邀请真实 PostgreSQL 闭环通过。只有管理员角色的租户可以按 V12 规则补齐员工角色并接受邀请。已有角色和权限没有被测试破坏。本次停止在隔离库验证，没有部署验收环境。
