# Phase 2 · 租户默认角色初始化机制调查

调查时间：2026-12-22

本次只调查源码、迁移脚本和已有只读记录，并设计最小修复方案。没有连接或修改 `day119accept`，没有执行迁移，没有插入或修改角色数据，没有改 V10、V11，没有部署或重启，没有提交 Git。

历史租户的角色计数沿用同日《员工邀请验收环境部署准备核查》的只读结果。那次查询发生在本任务之前。本任务没有再打开验收库。

2026-12-22 后续实现把 V12 写进仓库，并只在独立库 `phase2_it` 上执行。实现和真实库结果见 `docs/project/phase-2-tenant-default-role-initialization-implementation.md`。验收库仍未迁移。

## 结论

部分租户缺少标准角色，不是因为当前 `IdentityService.createTenant` 漏写了角色。当前新租户入口会在同一事务里写入三个固定角色及其标准权限。

`day119`、`day120x`、`day121`、`day121x` 来自后来的隔离验收脚本。这些脚本直接插入租户，并且只创建 `tenant_admin`。`reg-7c1365e375e64b478a1c597f28cc77f7` 走企业注册，因此有三个角色。

推荐修复：

1. 新租户继续只通过现有 `createTenant` 初始化三角色，不改邀请接受逻辑，不重构 RBAC。
2. 新增 `V12` 数据迁移，只给缺少的租户补 `contract_manager` 和 `approver` 及其标准权限。
3. 已有角色行和已有 `role_permission` 一律不改、不删、不覆盖。

V12 已按本节设计实现，文件是 `V12__backfill_missing_tenant_employee_roles.sql`。它只在 `phase2_it` 上执行过，没有应用到 `day119_accept`。

对完成标准的直接回答：

1. **为什么部分租户缺少标准角色？** 四个历史租户不是 `createTenant` 创建的，而是验收脚本按“只建管理员角色”写入的。
2. **新租户如何保证角色完整？** 注册和验收账号初始化都调用 `createTenant`。该方法在插入租户后写入三个角色和对应权限，失败则整笔事务回滚。
3. **历史租户如何安全补齐？** 用 V12 按 `(tenant_id, code)` 只插入缺失角色，再只给这些新角色写入标准权限。
4. **如何确保已有角色和权限不被破坏？** V12 不 `UPDATE`、不 `DELETE` 现有角色和权限关联；已存在的角色编码直接跳过。
5. **修复后员工邀请是否能在所有租户正常分配角色？** 在 V12 成功且每个租户都有邀请所需角色行之后，接受逻辑可以按当前租户找到 `contract_manager` 或 `approver`。角色行在而权限缺失时，用户能被赋角，但权限仍以该角色现有 `role_permission` 为准。V12 不修补这种权限漂移。

## 1. 根因分析

当前生产代码里，角色初始化只有一个入口：`IdentityService.createTenant`。它从第一次身份提交 `f5ba936` 起就写入三个角色。后来 V6 只给 `tenant_admin` 增加了两个记忆权限，没有改成“只建管理员”。

验收库里的四个早期租户不是这条路径产生的。本地忽略文件中的脚本直接写库：

| 租户 | 来源脚本 | 写入的角色 |
| --- | --- | --- |
| `day119` | `deploy/_day119_smoke.py` | 只有 `tenant_admin` |
| `day120x` | `deploy/_day120_approval.py` | 只有 `tenant_admin` |
| `day121` | `deploy/_day121_regression.py` | 只有 `tenant_admin` |
| `day121x` | `deploy/_day121_regression.py` | 只有 `tenant_admin` |

这些脚本的租户 ID、角色 ID 与验收库只读记录一致，例如 `day119` 为 `11111111-1111-4111-8111-111111111111`。`createTenant` 使用 `UUID.randomUUID()`，不会生成这种固定 ID。

脚本还插入了无角色用户：`day120reader` 属于 `day119`，`day121reader` 属于 `day121`。这与 2026-12-22 只读结果一致：这两个租户各有 1 个用户没有角色。V12 不应给这些用户补角色。

`reg-7c1365e375e64b478a1c597f28cc77f7` 的编码符合注册服务生成的 `reg-` 加 32 位十六进制，只读结果是 3 个角色、13 条角色权限。这与 `createTenant` 的标准集合一致。

因此差异来自两套建租户方式并存，不是邀请功能写坏了角色表，也不是 V10、V11 删了角色。

## 2. 角色数据模型

依据 `V1__create_identity.sql`、`V6__grant_tenant_memory_permissions.sql` 和当前 Java。

### 2.1 表和约束

| 表 | 要点 |
| --- | --- |
| `business.role` | `tenant_id` 非空。`UNIQUE (tenant_id, code)`。`code` 只能是 `tenant_admin`、`contract_manager`、`approver`。另有 `UNIQUE (id, tenant_id)` 供复合外键 |
| `business.permission` | 全局权限目录，无 `tenant_id`，无 RLS |
| `business.role_permission` | 主键 `(role_id, permission_id)`。角色外键是 `(role_id, tenant_id)`，不能把一个租户的权限行挂到另一个租户的角色上 |
| `business.user_role` | 用户和角色都必须与同一 `tenant_id` 匹配 |

`business.role`、`business.role_permission`、`business.user_role` 都是 `ENABLE` 且 `FORCE ROW LEVEL SECURITY`，策略为 `tenant_id = app.tenant_id`。`business.tenant` 和 `business.permission` 无 RLS。

V1 写入 6 个权限码：`tenant:manage`、`contract:read`、`contract:write`、`contract:submit`、`approval:decide`、`policy:manage`。V6 再写入 `memory:read_tenant`、`memory:manage_tenant`，并只把这两项补给已有 `tenant_admin`。2026-12-22 只读结果是目录中仍为这 8 个权限码。

### 2.2 标准角色和权限

必须以当前 `IdentityService` 的固定映射为准，不能按“目录里有什么就授什么”。测试脚本里的授权不是正式定义。

| 角色编码 | 名称 | 标准权限 |
| --- | --- | --- |
| `tenant_admin` | 租户管理员 | `tenant:manage`、`contract:read`、`contract:write`、`contract:submit`、`approval:decide`、`policy:manage`、`memory:read_tenant`、`memory:manage_tenant` |
| `contract_manager` | 合同管理员 | `contract:read`、`contract:write`、`contract:submit` |
| `approver` | 审批人 | `contract:read`、`approval:decide` |

两处会写角色的测试脚本与正式定义的关系：

| 来源 | 角色 | 权限 | 是否正式定义 |
| --- | --- | --- | --- |
| `IdentityService` | 三个固定角色 | 上表 | 是。V12 只抄这一份 |
| `agent-python/tests/run_day119_deploy.py` | 三个固定角色 | 与上表相同 | 测试脚本，目标库不是 `phase2_it` 或 `day119_accept` |
| `agent-python/tests/run_day110_review.py` | 只补 `approver`，名称写成 `approver` | `contract:read`、`contract:submit`、`approval:decide` | 否。多授了 `contract:submit`，名称也不是「审批人」 |

V12 给新 `approver` 只写 `contract:read` 和 `approval:decide`，不抄 `run_day110_review.py`。

完整新租户应有 3 个角色、13 条 `role_permission`。`IdentityIntegrationTest` 在 `createTenant` 之后断言 `tenant_admin` 有 8 项权限，并且本租户能找到 `approver`。

`createTenant` 按权限码查 `business.permission.id`。目录缺码时，创建租户失败，不会插入半套角色后继续提交。

### 2.3 已观察到的权限差异

当前标准集合与权限目录一致：`tenant_admin` 的 8 项正好等于目录中的 8 个码。

历史验收脚本给 `tenant_admin` 授权的写法是：

```sql
insert into business.role_permission (role_id, permission_id, tenant_id)
select '<role_id>', id, '<tenant_id>' from business.permission
```

这会把当时目录中的全部权限授给 `tenant_admin`，不是按 Java 映射逐项写入。V6 之前目录是 6 项，V6 再给已有 `tenant_admin` 补上 2 项记忆权限。2026-12-22 只读结果是四个历史租户各有 8 条 `role_permission`，注册租户有 13 条。就总量而言，历史 `tenant_admin` 与当前标准 8 项相符。

这不是授权定义冲突，但是实现差异：脚本按“目录全选”授权，Java 按固定清单授权。以后若目录新增权限码，再跑这些脚本会把新码授给 `tenant_admin`。V12 不得沿用“全选目录”的写法，也不得借补齐员工角色去改这些已有 `tenant_admin` 权限。

本次没有重新逐行核对每个历史角色的权限码。若后续只读发现某个已有角色的权限集合与上表不一致，先记录差异，V12 仍然不覆盖。

## 3. 新租户创建链路

当前会创建租户的生产入口有两个，都调用 `IdentityService.createTenant`：

| 入口 | 调用链 | 随后分配给新用户的角色 |
| --- | --- | --- |
| `POST /api/auth/register` | `RegistrationService.register` → `createTenant` → `createUser` → `assignRole(tenant_admin)` | 只把管理员分给注册人 |
| 验收账号初始化 | `AcceptanceAccountInitializer.initialize` → 同样三步 | 只分配 `tenant_admin` |

`createTenant` 的顺序是：

1. 插入 `business.tenant`。
2. `set_config('app.tenant_id', 新租户, true)`。
3. 按固定映射插入三个 `role` 行。
4. 为每个角色插入对应 `role_permission`。

`RegistrationService.register` 带 `@Transactional`。`createTenant`、`createUser`、`assignRole` 也是事务方法，会加入同一事务。任一步失败，租户、角色、权限、用户和用户角色一起回滚。验收账号初始化同样是外层事务。

当前初始化逻辑没有遗漏角色。注册成功后管理员仍然只有 `tenant_admin`，这是用户角色分配，不是租户缺少员工角色。员工角色行会留在该租户中，供以后邀请接受时查找。

其他 `insert into business.role` 出现在测试、上述验收脚本，以及隔离测试脚本中，不是正式注册路径。`database/postgres/init` 只建数据库角色和 schema，不建业务租户。

仓库里还能看到两处会写角色的隔离脚本，它们不解释 `day119_accept` 的四个历史租户：

| 脚本 | 目标库 | 写入内容 |
| --- | --- | --- |
| `agent-python/tests/run_day119_deploy.py` | 独立 Compose 项目 `enterprise-agent-day119`，库 `ea_day119` | 三个固定角色，权限按与 Java 相同的固定清单写入 |
| `agent-python/tests/run_day110_review.py` | 隔离测试库 | 给已有租户补 `approver`，并授 `contract:submit`、`approval:decide`、`contract:read` |

后者与当前 `IdentityService` 不一致：标准 `approver` 只有 `contract:read` 和 `approval:decide`，不含 `contract:submit`。这是测试脚本的授权差异，不是验收库现状。V12 不得抄这条测试授权。

因此：新租户已经能保证三角色完整。本次不需要为新租户再做一套初始化，也不需要改邀请代码来“顺便建角色”。

## 4. 历史租户差异

2026-12-22 部署准备核查的只读结果：

| 租户编码 | 用户 | 角色数 | `contract_manager` | `approver` | `role_permission` 行数 |
| --- | --- | --- | --- | --- | --- |
| `day119` | 2 | 1 | 无 | 无 | 8 |
| `day120x` | 1 | 1 | 无 | 无 | 8 |
| `day121` | 2 | 1 | 无 | 无 | 8 |
| `day121x` | 1 | 1 | 无 | 无 | 8 |
| `reg-7c1365e375e64b478a1c597f28cc77f7` | 1 | 3 | 有 | 有 | 13 |

四个历史租户从 2026-12-07 起就在库中。2026-12-11 的只读恢复核对记录当时是 4 个租户、4 个角色、4 条用户角色。这与“每个历史租户只有 `tenant_admin`”相符。

本任务没有改这些数据，也没有重查验收库。若部署前数据已变化，要以当时的只读结果为准。

## 5. 员工邀请兼容性

接受邀请时，服务先用租户编码找到租户，再 `applyTenant`，然后：

1. 按邀请行上的 `role_code` 调用 `findRoleByCode`。该查询受 RLS 限制，只能看到当前租户的角色。
2. 角色码必须仍是 `contract_manager` 或 `approver`。创建接口、请求校验和 V10 检查约束都拒绝 `tenant_admin`。
3. `assignRole` 要求用户和角色在当前租户可见。`user_role` 的复合外键拒绝跨租户分配。
4. 找不到角色时返回「邀请角色不可用」。`Phase2InvitationPostgresIT.missingRoleRollsBackTheClaim` 已在 `phase2_it` 上证明：此时邀请回到 `pending`，不会留下新用户。

邀请可以依赖统一的默认角色，但依赖的是“目标租户里已经有对应角色行”，不是接受时临时创建角色。接受路径不应在找不到角色时自动插入角色，否则会把数据修复藏进公开接口。

创建邀请目前不检查角色行是否存在。历史租户上可以发出一张接受时必然失败的邀请。V12 补齐角色后，这条失败路径才会消失。是否让创建阶段提前检查角色，不是这次最小修复的必要部分。

## 6. 推荐修复方案

最小方案分两层，互不替代。

### 6.1 新租户

保持现状。正式创建租户只走 `createTenant`。不新增角色，不改权限映射，不把角色初始化搬到邀请接受里。

不要再用 `deploy/_day119_smoke.py` 这类脚本给正式库补租户。它们只写 `tenant_admin`，其中 `day119` 脚本还会更新已有用户的口令摘要。

### 6.2 历史租户

新增业务 Flyway 版本 `V12`，只补缺失的 `contract_manager` 和 `approver`。不修改已经存在的 V10、V11 文件。

`day119_accept` 目前仍停在 V9。以后若部署邀请，执行顺序必须是 V10、V11、V12。V12 不依赖邀请表，但 Flyway 不能跳号。

不在应用启动时补角色。prod 进程继续只校验迁移版本。

## 7. V12 迁移设计

文件名：`V12__backfill_missing_tenant_employee_roles.sql`。

### 7.1 执行身份和 RLS

迁移由 `business_migrator` 执行。该角色不是超级用户，也没有 `BYPASSRLS`。`role` 和 `role_permission` 是 `FORCE ROW LEVEL SECURITY`，迁移会话默认看不到各租户的角色行。V6 已经用同一办法处理过：在同一事务里暂时关闭这两张表的 RLS，写完后重新 `ENABLE` 并 `FORCE`。

V12 必须同样恢复 `FORCE`。失败时整笔迁移回滚，RLS 状态也回到迁移前。

`business.tenant` 和 `business.permission` 无 RLS，可以直接读取。

### 7.2 写入规则

对每个已有租户、每个缺失的员工角色：

1. 若 `(tenant_id, code)` 已存在，跳过该角色，不改 `id`、`name`、`created_at`。
2. 若不存在，插入新角色。名称使用与 Java 相同的「合同管理员」「审批人」。
3. 只给**本次新插入的角色**写入第 2.2 节的标准权限。
4. 权限按 `business.permission.code` 查找。缺码则让迁移失败，不插入不完整角色。
5. 已有角色即使缺少某项标准权限，也不补、不删、不改。
6. 不插入、不更新、不删除 `user_role`。
7. 不改 `tenant_admin`。
8. 使用 `ON CONFLICT DO NOTHING`，避免重复执行或并发下撞上唯一约束后失败。Flyway 成功后不会重跑该版本；冲突忽略是为了部分角色已存在的情况。

伪代码：

```sql
ALTER TABLE business.role DISABLE ROW LEVEL SECURITY;
ALTER TABLE business.role_permission DISABLE ROW LEVEL SECURITY;

-- 只插入缺失的 contract_manager / approver
-- 只给本次新角色按固定权限码写入 role_permission
-- 已有角色不更新

ALTER TABLE business.role ENABLE ROW LEVEL SECURITY;
ALTER TABLE business.role FORCE ROW LEVEL SECURITY;
ALTER TABLE business.role_permission ENABLE ROW LEVEL SECURITY;
ALTER TABLE business.role_permission FORCE ROW LEVEL SECURITY;
```

不要写成“给所有 `contract_manager` 补权限”。那会改变已有角色的权限，违反本次约束。

不要按租户编码白名单只修 `day119` 等四个租户。按“缺哪个补哪个”处理，才能覆盖以后可能出现的部分缺失，也不会误伤已经完整的注册租户。

### 7.3 对已有数据的安全性

| 情况 | V12 行为 |
| --- | --- |
| 只有 `tenant_admin` | 新增两个员工角色及 5 条标准权限 |
| 三个角色都在 | 不插入角色，不改权限 |
| 只有其中一个员工角色 | 只补缺失的那个 |
| 已有角色名称或权限与标准不同 | 保持原样 |
| 注册租户已有 13 条权限 | 行数和角色 ID 不变 |
| 无角色用户 | 仍然无角色 |

V12 不假设租户一定已有 `tenant_admin`。若某个租户连管理员角色都没有，V12 仍只补两个员工角色，不在本次扩大成管理员修复。当前五个验收租户都有 `tenant_admin`。

### 7.4 和 Java 映射保持一致

V12 的角色码、名称和权限码必须抄自当前 `IdentityService`，不能抄验收脚本的“全选目录”。实现后应加测试，防止两处清单再次分叉。本次不把 Java 映射抽成共享模块，避免扩大成 RBAC 重构。

## 8. 测试方案

测试只在隔离库进行，不连接 `day119accept`。真实库测试继续沿用 `business_migrator` 跑 Flyway，再用 `business_app` 做业务断言。

| 场景 | 做法 | 期望 |
| --- | --- | --- |
| 全新租户 | 调用注册或 `createTenant` | 3 个角色，权限分别为 8、3、2 |
| 历史缺口 | 在测试库插入只有 `tenant_admin` 的租户，再执行到 V12 | 补出两个员工角色及标准权限；原 `tenant_admin` 的 ID 和权限集合不变 |
| 已经完整 | 对注册租户执行 V12 | 角色 ID、名称、权限行都不增加 |
| 部分缺失 | 租户已有 `tenant_admin` 和 `approver`，缺少 `contract_manager` | 只新增 `contract_manager` 及其 3 项权限 |
| 已有权限不被覆盖 | 给已有 `approver` 故意保留非标准权限集合后跑 V12 | 该角色权限保持测试前的集合 |
| 邀请可分配 | 补齐后走邀请接受 | 新用户角色等于邀请上的角色码，且不是 `tenant_admin` |
| 租户隔离 | 租户 B 在自己的 `app.tenant_id` 下查找租户 A 的新角色 | 0 行；接受不能赋到其他租户的角色 ID |
| 缺角色回滚 | V12 之前或测试中删掉目标角色再接受 | 「邀请角色不可用」，邀请仍为 `pending`，无新用户 |
| 迁移身份 | 以 `business_app` 尝试执行同等 DDL/DML | 失败；历史表仍只读 |

Mock 测试不能代替上述真实库结果。跳过的测试不能写成通过。

实现 V12 之后，部署准备核查需要重新做。角色补齐属于数据迁移，必须单独备份。`phase2_it` 上的执行结果见实现报告。`day119_accept` 仍未执行 V12。

## 9. 回滚考虑

本仓库没有自动向下迁移。V12 一旦成功，回退应用不会删除新角色。

若必须撤回 V12 写入的数据，只能删除**本次新插入**的员工角色及其 `role_permission`。删除前要确认没有 `user_role` 指向这些角色。已经被邀请接受并赋角的用户，不能靠删角色 silently 回退。

因此 V12 执行前需要可恢复备份。不要为了重跑而改 Flyway 历史，也不要修改 V10、V11。

RLS 必须在迁移结束时回到 `FORCE`。若迁移失败，依赖事务回滚，然后检查 `relrowsecurity` 和 `relforcerowsecurity`。

## 10. 尚未确定的问题

1. 本任务没有重查 `day119_accept`。部署前要再做一次只读核对，确认五个租户的角色和权限仍与第 4 节一致。
2. 2026-12-22 只核对了权限行数，没有在本任务中逐码列出四个历史 `tenant_admin` 的权限。总量与标准 8 项相符，但逐码清单仍待下一次只读确认。
3. 若发现已有员工角色存在但权限不完整，要单独决定是否另做修补。V12 按当前约束不处理这种情况。
4. 创建邀请是否应在角色行缺失时直接拒绝，可以后补，不是补齐角色的前提。
5. 本地验收脚本仍会只建 `tenant_admin`。它们被 Git 忽略，但若有人再执行，仍可能制造新的缺口。是否删除或改写这些脚本，超出本次最小修复。
6. `phase62accept` 在既往记录中尚未建成。若以后用验收账号工具创建，它会走 `createTenant`，应直接得到三个角色。
7. `run_day110_review.py` 给测试租户的 `approver` 授了 `contract:submit`。这与当前 Java 标准集合不同。该脚本不写 `day119_accept`。若以后在隔离库看到这种授权，应记为测试数据差异，V12 仍不覆盖已有角色权限。
8. `Phase2InvitationPostgresIT.missingRoleRollsBackTheClaim` 会删掉测试租户的 `approver` 且不恢复。V12 成功后若再跑该测试，Flyway 不会重跑 V12，这些测试租户会再次缺角色。
9. 验收库 `day119_accept` 仍停在此前核查到的版本，四个历史租户的员工角色尚未在该库补齐。

## 明确结论

角色阻塞的根因是历史验收脚本只写入了 `tenant_admin`，不是当前新租户初始化缺失。新租户继续使用 `createTenant` 即可保持三角色完整。历史租户应由只补缺失员工角色的 V12 处理，并且不得覆盖已有角色和权限。V12 成功后，员工邀请才能在这些租户上按邀请角色完成分配。

调查阶段没有改代码，也没有执行迁移。随后在 `phase2_it` 上实现并验证了 V12，见实现报告。验收环境仍未部署。
