# 合同模型审查修复版本受控部署报告

部署核验时间：2026-12-15 16:59（Asia/Shanghai）  
隔离环境：Compose 项目 `day119accept`，配置文件 `deploy/docker-compose.stack.yml`

## 1. 部署范围

本次仅重建 Python 审查服务和前端服务。先阅读了批次容错修复报告及此前真实模型回归报告，并核对了工作区状态、Compose 服务定义、镜像构建方式、容器和端口。Compose 服务使用现有 `day119` 镜像标签；Python 和前端分别由 `agent-python/Dockerfile`、`frontend/Dockerfile` 构建。

工作区存在本次相关源码变更：

- Python：`agent-python/app/agents/contract_review/model_review.py`
- 前端：`frontend/src/approval/catalog.ts`、`frontend/src/contracts/ReviewFacts.tsx`、`frontend/src/contracts/review.ts`
- 对应 Python 与前端单元测试文件也有工作区变更；本次未运行测试。

工作区还有与本次无关的既有修改和未跟踪文件，本次没有清理、覆盖、提交或推送这些内容。

## 2. 部署操作

分别使用 Dockerfile 从当前工作区构建 `enterprise-agent-python:day119` 和 `enterprise-agent-frontend:day119`。随后对 `python`、`frontend` 单独执行 Compose `up -d --no-deps --no-build --force-recreate`。没有启动迁移服务，也没有执行数据库迁移。

| 服务 | 部署前 | 部署后 | 结果 |
|---|---|---|---|
| Python | `a992a373…`，运行/健康 | `d51426d8…`，运行/健康 | 已更新 |
| 前端 | `4975bbf…`，运行/健康 | `20ab010f…`，运行/健康 | 已更新 |
| Java | `5a1ab858…`，运行/健康 | `5a1ab858…`，运行/健康 | 未更新 |
| PostgreSQL | `7f1d1e8f…`，运行/健康 | `7f1d1e8f…`，运行/健康 | 未更新 |
| Redis | `5fb642ab…`，运行/健康 | `5fb642ab…`，运行/健康 | 未更新 |
| MinIO | `c54192bf…`，运行/健康 | `c54192bf…`，运行/健康 | 未更新 |

## 3. Python 版本核验

工作区 `agent-python/app/agents/contract_review/model_review.py` 的 SHA-256：

`621adf42704dd7760d1c080e11c24c86de91c6f2d0304ac54b8e4d7e3bd4c748`

容器 `/app/app/agents/contract_review/model_review.py` 的 SHA-256：

`621adf42704dd7760d1c080e11c24c86de91c6f2d0304ac54b8e4d7e3bd4c748`

哈希完全一致。容器运行健康，容器内文件包含逐批处理、单次结构校验重试、失败批次继续处理、保留已核验风险和完整/部分/失败状态映射的修复逻辑。运行配置中的模型开关在部署前核对为启用；本次没有更改模型配置，也没有发起模型请求。

## 4. 前端版本与页面核验

前端容器运行健康，端口映射仍为 `127.0.0.1:18081`。容器构建产物 `/usr/share/nginx/html/assets/index-vnOWG6fw.js` 包含 `model_structured_partial` 和“模型审查部分完成”文案，确认部分成功展示逻辑已打入产物。

通过桌面 Chrome 访问运行页面，浏览器渲染了 Enterprise Agent 应用页面（审批中心）。容器内 Nginx 探测返回 HTTP 200。执行环境中的命令行 `curl` 对宿主机映射端口曾返回连接失败，因此宿主机端口的命令行探测未成功；浏览器实际渲染和容器内 HTTP 检查通过。

## 5. 数据与其他服务保护

- PostgreSQL、Redis、MinIO 的容器 ID 与部署前一致，均保持健康。
- 命名数据卷 `day119accept_postgres-data`、`day119accept_redis-data`、`day119accept_minio-data` 仍存在，核验的创建时间均为 `2026-12-07T01:55:39Z`。
- 本次没有执行删除/重建数据卷、Compose `down`、清理操作或数据库迁移命令。
- Java 容器 ID 与部署前一致，未重启、重建或更新。
- 没有创建审批任务、上传或修改合同、查询或覆盖旧审批结果，也没有调用真实模型。

## 6. 结果与限制

Python 和前端均已加载当前工作区修复版本，容器健康检查通过；基础设施和 Java 服务未受更新影响。达到进入下一次真实模型回归验收的部署条件。本报告不代表真实模型回归结果。

Python 镜像按当前 Dockerfile 构建；Dockerfile 的部分 Python 依赖采用非精确版本约束，因此镜像构建解析了构建时可用的依赖版本。容器启动与健康检查正常，真实模型回归仍需按下一步任务单独验收。

本次没有回滚或未完成的容器更新。宿主机映射端口的命令行探测限制已在前文记录；浏览器访问及容器内 HTTP 检查成功。
