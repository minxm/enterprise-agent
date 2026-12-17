# 合同模型审查批次诊断统计受控部署

部署核验时间：2026-12-17 09:52（Asia/Shanghai）  
隔离环境：Compose 项目 `day119accept`，配置文件 `deploy/docker-compose.stack.yml`

## 1. 部署前范围核对

工作区未提交、未推送。与本次统计功能相关的源码是：

| 区域 | 文件 | 是否进入运行镜像 |
| --- | --- | --- |
| Python | `agent-python/app/agents/contract_review/model_review.py` | 是。镜像只复制 `app` |
| Python 测试 | `agent-python/tests/test_contract_review_model.py` | 否 |
| 前端 | `frontend/src/approval/catalog.ts` | 是。生产包会解析 `batches` |
| 前端测试 | `frontend/src/approval/catalog.test.ts` | 否。不进入 Nginx 产物 |
| Java | `ApprovalServiceTest.java` | 否。没有 Java 主源码变化 |

另外还有部署前已存在的 `.gitignore` 修改，以及两份未跟踪诊断文档。它们不在 Python 或前端镜像构建上下文的运行产物里，没有清理，也没有提交。

此前本地测试仍是本次实现时的结果：Python Mock 32 项通过，前端 24 项通过，Java `ApprovalServiceTest` 8 项通过。本次部署没有重跑这些测试，也没有调用真实模型。

构建方式沿用现有 Dockerfile，不通过 Compose 构建，因此不会重建 Java 镜像：

- `docker build -t enterprise-agent-python:day119 -f agent-python/Dockerfile agent-python`
- `docker build -t enterprise-agent-frontend:day119 -f frontend/Dockerfile frontend`

开始时 Docker Desktop 引擎没有运行。引擎启动后，带 `unless-stopped` 的 Java、Python、前端容器自行恢复；PostgreSQL、Redis、MinIO 没有重启策略，仍是原来的已退出容器。随后只用 `docker start` 启动这三个已有容器，没有重建。

## 2. 部署前后版本

只重建了 Python 和前端容器。命令是 Compose `up -d --no-deps --no-build --force-recreate python frontend`。没有 `down`、prune、`volume rm`，没有启动 `business-migrate` 或 `agent-migrate`，没有执行数据库迁移。

| 服务 | 部署前 | 部署后 | 结果 |
| --- | --- | --- | --- |
| Python | 镜像 `d20595380f2b…`，2026-12-16 15:04:06 构建；容器 `c21841cca3c8` | 镜像 `b3e44c8cffed…`，2026-12-17 09:51:45 构建；容器 `fa63d2772fb3`，健康 | 已更新 |
| 前端 | 镜像 `122681431dd5…`，2026-12-16 15:03:29 构建；容器 `7b7d40822102`；产物 `index-Dsovcyd5.js` | 镜像 `d9bd5d9636be…`，2026-12-17 09:51:23 构建；容器 `ce22a1bf4955`，健康；产物 `index-DP_1jW-V.js` | 已更新 |
| Java | 镜像 `192b3fad1b9a…`，2026-12-16 15:04:18 构建；容器 `791bfa16c3f0` | 镜像和容器 ID 相同，健康 | 未更新 |
| PostgreSQL | 容器 `7f1d1e8f1350`，引擎停止后为退出 | 同一容器，健康 | 未重建 |
| Redis | 容器 `5fb642abfdfa`，引擎停止后为退出 | 同一容器，健康 | 未重建 |
| MinIO | 容器 `c54192bfcd5e`，引擎停止后为退出 | 同一容器，健康 | 未重建 |

镜像 ID 是 `docker image inspect` 看到的清单 ID。新镜像替换 `day119` 标签后，上面两个旧镜像 ID 在本地已经查不到。没有执行 prune。数据卷没有删除。

## 3. Python 文件核验

工作区与容器 `/app/app/agents/contract_review/model_review.py` 的 SHA-256 一致：

`4b2b4870d336ad241c423d92afa2e1de327f62d24b4bc909bd56b9561deee03e`

部署前容器内仍是上一版 `621adf42704dd7760d1c080e11c24c86de91c6f2d0304ac54b8e4d7e3bd4c748`。新文件包含 `parsed_risk_count`。容器内就绪检查返回 HTTP 200。`CONTRACT_REVIEW_MODEL_ENABLED` 部署前后都是 `true`，模型密钥仍处于已配置状态。没有读取、打印或修改密钥，也没有发起模型请求。

## 4. 前端与 Java

前端容器内 Nginx 返回 HTTP 200。宿主机 `http://127.0.0.1:18081/` 同样返回 HTTP 200。新产物 `index-DP_1jW-V.js` 含有 `parsed_risk_count`，说明批次诊断字段的解析已进入构建结果。样式文件名仍是 `index-Am9Q0FC8.css`。

Java 镜像和容器都没有更换。宿主机 `http://127.0.0.1:18080/actuator/health` 返回 HTTP 200，状态为 UP。Java 仍把审查结果整段写入现有 `review_result`，不按字段裁剪；新增 JSON 字段不需要改 Java。这次没有创建审批，也没有改历史审查结果。兼容性来自未替换的 Java 镜像，以及部署前已经通过的 `ApprovalServiceTest` 保存与读取用例。

## 5. 基础设施保护

三个数据卷的创建时间仍是 `2026-12-07T01:55:39Z`：

- `day119accept_postgres-data`
- `day119accept_redis-data`
- `day119accept_minio-data`

PostgreSQL、Redis、MinIO 的容器 ID 与引擎恢复后、重建应用容器之前一致。`business-migrate`、`agent-migrate`、`minio-init` 仍是原来的退出状态，没有重新执行。没有数据库迁移，没有删除卷。

## 6. 未完成事项

- 没有发起合同审查，也没有调用真实模型。这次只让隔离环境加载新的批次统计代码，供下一次真实模型回归使用。
- 2026-12-16 已保存的数据提供合同审查结果没有回填逐批计数。
- Python 镜像仍按 Dockerfile 中的非精确依赖约束构建，依赖版本是这次构建时解析出来的。容器已经健康，这不代替真实模型回归。
- 工作区改动没有提交或推送。
