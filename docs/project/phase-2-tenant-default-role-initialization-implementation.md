# Phase 2 · 租户默认角色补齐迁移实现

实现时间：2026-12-22

本次新增 V12，并只在独立持久化库 `phase2_it` 上验证。没有连接 `day119accept`、生产库或旧 `it_day104`。没有修改 V1 至 V11，没有修改 `IdentityService.createTenant` 或邀请业务代码，没有重建 `phase2_it`，没有删除数据卷，没有执行 `docker compose down -v`，没有部署验收环境，没有提交或推送 Git。

为验证缺失角色、完整角色和权限漂移，在 `phase2_it` 上新增了四个专用测试租户。这些插入只发生在该隔离库。

## 结论

V12 已由正式迁移入口、以 `business_migrator` 成功应用到 `phase2_it`。缺少的 `contract_manager` 和 `approver` 已按 Java 正式定义补齐。迁移前已存在的 93 个角色，其 ID、名称和权限集合全部未变。库中没有重复角色编码。`business_app` 在对应租户上下文中能查到邀请所需角色，并且看不到其他租户的角色。

可以在隔离库上认为历史角色补齐方案成立。验收库尚未执行 V12，本次也没有部署。

下面几类结果分开记录。静态检查和 Mock 不算真实数据库通过。

| 类别 | 结果 |
| --- | --- |
| 源码检查 | 完成 |
| SQL 静态检查 | 完成 |
| 真实 PostgreSQL 迁移测试 | 在 `phase2_it` 上完成 |
| Mock / 无数据库测试 | 本次未跑，不算通过 |
| 验收库迁移 | 未执行 |

## 1. 正式角色定义

以当前 `IdentityService` 为准：

| 角色编码 | 名称 | 标准权限 |
| --- | --- | --- |
| `tenant_admin` | 租户管理员 | `tenant:manage`、`contract:read`、`contract:write`、`contract:submit`、`approval:decide`、`policy:manage`、`memory:read_tenant`、`memory:manage_tenant` |
| `contract_manager` | 合同管理员 | `contract:read`、`contract:write`、`contract:submit` |
| `approver` | 审批人 | `contract:read`、`approval:decide` |

测试脚本权限与正式定义分开：

| 脚本 | 写入内容 | 与正式定义的差异 |
| --- | --- | --- |
| `agent-python/tests/run_day119_deploy.py` | 三个固定角色，权限清单与 Java 相同 | 无权限差异。目标是独立库 `ea_day119` |
| `agent-python/tests/run_day110_review.py` | 补 `approver`，名称是 `approver` | 多授 `contract:submit`。V12 没有采用这份授权 |

V12 给新角色写入的权限只来自上表。`approver` 没有 `contract:submit`。

## 2. 迁移设计与实现

文件：`backend-java/src/main/resources/db/migration/V12__backfill_missing_tenant_employee_roles.sql`

行为：

1. 先确认四个员工权限码都在目录中。缺码则整笔失败。
2. 暂时关闭 `business.role` 和 `business.role_permission` 的 RLS，与 V6 相同。
3. 对每个租户检查 `contract_manager`、`approver` 是否已存在。
4. 只插入缺失角色，名称用「合同管理员」「审批人」。
5. 只给本次 `INSERT ... RETURNING` 得到的新角色写标准权限。
6. 已有角色即使权限不同，也不更新、不删除、不补权。
7. 不碰 `tenant_admin`，不碰 `user_role`，不改租户行。
8. 使用 `ON CONFLICT ON CONSTRAINT role_code_unique DO NOTHING` 和 `role_permission_pkey DO NOTHING`。
9. 若仍有租户缺少这两个角色，迁移失败。
10. 重新 `ENABLE` 并 `FORCE` 两张表的 RLS。

Flyway 在 PostgreSQL 上把该版本放在一个事务里。失败会回滚数据和 RLS 状态。

`BusinessSchemaGuard` 按 classpath 中的 `V*.sql` 收集版本，因此加入 V12 后，正式进程会要求历史中已有版本 12。本次没有改 Guard 代码。

为避免既有真实库测试在 V12 之后误判历史，`Phase2InvitationPostgresIT` 的版本清单补上了 `12:true`。没有改邀请接受逻辑。

## 3. 源码检查

已核：

- `IdentityService` 的角色名和权限映射未改。
- 注册和验收账号初始化仍只调用 `createTenant`。
- V1 至 V11 文件未改。
- V12 不含 `UPDATE`、`DELETE`、`user_role`、`tenant_admin` 写入，也不改 Flyway 历史表。
- V12 给 `approver` 的权限只有 `contract:read` 和 `approval:decide`。

## 4. SQL 静态检查

| 检查 | 结果 |
| --- | --- |
| 只插入缺失的两个员工角色 | 是 |
| 已有 `(tenant_id, code)` 跳过 | 是，`NOT EXISTS` 加唯一约束冲突忽略 |
| 只给新角色写权限 | 是，权限插入来自 `RETURNING` |
| 覆盖已有 `role_permission` | 无 |
| 修改 `tenant_admin` | 无 |
| 修改 `user_role` | 无 |
| 按目录全选授权 | 无 |
| 抄测试脚本的 `approver` + `contract:submit` | 无 |
| 关闭 RLS 后恢复 `FORCE` | 是 |

## 5. 真实数据库身份

| 项 | 值 |
| --- | --- |
| Compose project | `phase2-it` |
| 容器 | `phase2-it-postgres`，healthy，启动时间仍是 `2026-12-22T08:36:45.025117719Z` |
| 绑定 | `127.0.0.1:55640` |
| 数据库 | `phase2_it` |
| 数据卷 | `phase2-it-postgres-data` |
| 持久化标记 | `phase2-it-persist-2026-12-18` |
| 迁移前历史 | V1 至 V11，全部成功，执行者 `business_migrator` |
| 迁移入口 | `spring-boot:run`，profile `migrate` |
| 迁移账号 | `business_migrator` |
| 业务核对账号 | `business_app`，`rolsuper = false` |

口令从本机环境文件读入进程，没有写入本报告。

## 6. 迁移前后数量

夹具插入发生在 V12 之前。下表的“迁移前”含这四个专用租户。

| 时点 | 租户 | 角色 | `role_permission` | `user_role` |
| --- | --- | --- | --- | --- |
| 原库，夹具前 | 29 | 85 | 373 | 36 |
| 夹具后、V12 前 | 33 | 93 | 415 | 36 |
| V12 后 | 33 | 99 | 430 | 36 |

V12 新增 6 个角色、15 条权限，用户角色数不变。

第一次正式迁移日志：`business schema 迁移完成，新执行 1 个版本`。历史到达版本 12，校验和 `-1447849604`，`success = true`，执行者 `business_migrator`。V1 至 V11 的校验和与迁移前相同。

迁移后 `role`、`role_permission`、`user_role` 仍是 `relrowsecurity = true` 且 `relforcerowsecurity = true`。

## 7. 场景结果

专用租户编码：

| 场景 | 租户编码 | 迁移前 | 迁移后 |
| --- | --- | --- | --- |
| A 缺少两个角色 | `v12-missing-20261222` | 只有 `tenant_admin`，角色 ID `a2222222-2222-4222-8222-222222222201` | 三个角色。新 `contract_manager` 权限为 `contract:read,contract:submit,contract:write`。新 `approver` 权限为 `approval:decide,contract:read`。原管理员 ID 和 8 项权限不变 |
| B 已有完整角色 | `v12-complete-20261222` | 三个角色，固定 ID `b2222...201/202/203` | 角色 ID、名称、权限都不变，没有第四个角色 |
| C 权限漂移 | `v12-drift-20261222` | 已有 `approver`，ID `c2222222-2222-4222-8222-222222222203`，名称「漂移审批人」，权限 `approval:decide,contract:read,contract:submit` | 该角色未重建。名称和三项权限保持原样，没有被改回标准两项。因迁移前缺少 `contract_manager`，只新增了该角色及其三项标准权限 |
| 部分缺失 | `v12-partial-20261222` | 有 `tenant_admin` 和标准 `approver`，缺 `contract_manager` | 只新增 `contract_manager`。原 `approver` ID `d2222222-2222-4222-8222-222222222203` 不变 |

原库里还有两个注册租户在迁移前缺少 `approver`：`reg-370e23d115ff44b6926a6d6de480457c`、`reg-c7efe578c55d463eaff73071af6fe887`。这与此前邀请集成测试删除 `approver` 且未恢复相符。V12 给它们各补了一个标准 `approver`。它们原来的 `tenant_admin` 和 `contract_manager` ID、权限未变。

迁移前 93 条角色指纹在迁移后全部仍在。新增的 6 条是：

- 场景 A 的两个员工角色
- 场景 C 的 `contract_manager`
- 部分缺失租户的 `contract_manager`
- 上述两个注册租户的 `approver`

场景 B 没有新行。库中 `(tenant_id, code)` 重复数为 0。迁移后没有任何租户再缺这两个员工角色。

## 8. 权限关联差异

| 对象 | 差异 |
| --- | --- |
| 迁移前已有角色 | 权限集合不变，包括场景 C 的非标准 `approver` |
| 场景 A 新角色 | 新增 5 条标准权限 |
| 场景 C 与部分缺失租户的新 `contract_manager` | 各新增 3 条标准权限 |
| 两个原缺 `approver` 的注册租户 | 各新增 2 条标准权限 |
| 合计 | `role_permission` 从 415 到 430，增加 15 |

没有对已有角色做授权或撤权。

## 9. 重复执行

正式入口再次迁移，日志为 `business schema 没有待执行的迁移`。Flyway 历史仍是 12 行，没有改历史表。

幂等性另在隔离事务中验证：用与 V12 相同的 SQL 再执行一次，角色仍是 99，权限仍是 430，插入行数为 0，然后 `ROLLBACK`。回滚后数量不变，RLS 仍是 `FORCE`。这次没有手工改 `flyway_schema_history`。

## 10. 邀请角色查找和租户隔离

以 `business_app` 连接 `phase2_it`：

- 在 `v12-missing-20261222` 的 `app.tenant_id` 下，能查到新补的 `contract_manager` 和 `approver`。
- 同一上下文查场景 B 的 `contract_manager` ID，结果是 0 行。
- 在 `v12-complete-20261222` 下能查到自己的两个员工角色，查场景 A 新角色 ID 是 0 行。
- 在漂移租户下能查到仍保留原 ID 的 `approver`，以及新补的 `contract_manager`。

`business_app` 执行 `ALTER TABLE business.role DISABLE ROW LEVEL SECURITY` 失败，错误是 `must be owner of table role`。

本次没有重跑完整的邀请接受集成测试。角色行已经能按租户查到，这是接受路径查找角色的前提。

## 11. 未解决事项

1. `day119_accept` 没有执行 V10、V11、V12。四个历史验收租户的员工角色仍待以后在该库按同样规则补齐。部署前要再做只读核对。
2. 验收库四个历史 `tenant_admin` 的权限码仍未在本任务中逐项列出。
3. 已有角色若权限不完整或与标准不同，V12 不会修补。场景 C 已证明它会保持漂移。
4. `run_day110_review.py` 的非标准 `approver` 授权仍留在该测试脚本中。
5. `Phase2InvitationPostgresIT.missingRoleRollsBackTheClaim` 仍会删除测试租户的 `approver`。V12 不会因为这次删除而再次执行。
6. 创建邀请仍然不检查角色行是否存在。
7. 本地忽略的验收脚本仍可能只插入 `tenant_admin`。
8. 本次没有把 Java 权限映射抽成与 SQL 共用的单一来源。

## 明确结论

V12 已在 `phase2_it` 上按正式迁移入口执行成功。缺失角色按 Java 正式定义补齐，已有角色和权限保持不变，没有重复角色。员工邀请所需的 `contract_manager` 和 `approver` 可以按租户查到，并且不会串到其他租户。

本次停止在隔离库验证，没有部署验收环境。
