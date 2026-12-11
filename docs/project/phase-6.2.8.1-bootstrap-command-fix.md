# Phase 6.2.8.1：验收账号初始化 Maven 启动命令修正

核验日：2026-12-10。只改了运行手册中的 Maven 用户属性。没有运行 `spring-boot:run`，没有运行 `AcceptanceAccountApplication`，没有连接数据库，没有执行 Flyway，没有启动或重启容器，没有修改 Java 业务代码，没有读取 `deploy/stack.env`。

结论：**命令已修正，允许进入下一轮人工执行准备。** 账号尚未创建，不能视为初始化成功。

## 1. 参数

| 项 | 值 |
| --- | --- |
| 错误参数 | `spring-boot.run.mainClass` |
| 正确参数 | `spring-boot.run.main-class` |
| 专用 main class | `com.example.enterprise.bootstrap.AcceptanceAccountApplication` |

`spring-boot-maven-plugin` 3.5.16 的用户属性是 `spring-boot.run.main-class`。错误属性不会选定入口。两个 main 同时存在时，插件无法自动选择，进程在 Spring 启动前失败，因此也不会启动 `EnterpriseApplication`。

## 2. 插件版本和配置

`backend-java/pom.xml` 的父项目是 `spring-boot-starter-parent` `3.5.16`。`spring-boot-maven-plugin` 没有单独写版本，也没有配置 `main-class` 或 `start-class`。版本跟随父项目，为 3.5.16。

## 3. 修正后的完整命令

工作目录：`D:\enterprise-agent\backend-java`。

```powershell
cd D:\enterprise-agent\backend-java
Remove-Item Env:SPRING_PROFILES_ACTIVE -ErrorAction SilentlyContinue
$env:POSTGRES_HOST = "127.0.0.1"
$env:POSTGRES_PORT = "55721"
$env:POSTGRES_DB = "day119_accept"
# 连接口令只在这个窗口里由操作者自己赋值，不要回显，不要写进命令参数
mvn -DskipTests spring-boot:run "-Dspring-boot.run.main-class=com.example.enterprise.bootstrap.AcceptanceAccountApplication"
```

命令不读取 `deploy/stack.env`，也不包含密码参数。

## 4. 专用 main class

命令中的类名是 `com.example.enterprise.bootstrap.AcceptanceAccountApplication`。该类的 `main` 在 `SpringApplication.run` 之前执行 `setWebApplicationType(NONE)`，并 `setAdditionalProfiles("bootstrap-account")`。类上排除了 `FlywayAutoConfiguration`。这些要求仍在源码中，本次没有改 Java。

## 5. Profile

命令没有添加 `dev`、`prod`、`migrate` 或 `-Dspring.profiles.active`。手册仍要求先清除 `SPRING_PROFILES_ACTIVE`。唯一追加的 profile 来自专用 `main` 中的 `bootstrap-account`。

## 6. 其他文档

全库检索 `spring-boot.run.mainClass` 和 `spring-boot.run.main-class`：

| 文件 | 处理 |
| --- | --- |
| `docs/project/phase-6.2.6-bootstrap-account-runbook.md` | 已改为 `spring-boot.run.main-class`。启动命令和检查清单都已更新 |
| `docs/project/phase-6.2.8-bootstrap-account-result.md` | 保留原命令。该文件记录 2026-12-10 实际失败的启动参数，不是操作步骤 |

其余文档只提到专用类名，没有这条错误的 Maven 用户属性。

## 7. 业务代码和数据库

没有修改 Java 业务代码、`pom.xml`、数据库或环境变量。没有执行数据库读写。
