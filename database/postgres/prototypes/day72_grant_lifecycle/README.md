# Day72 授权凭证生命周期影子

这个目录只在独立 PostgreSQL 集群中执行。数据库名必须是 `day72_auth_shadow`。容器名是 `enterprise-agent-day72-auth-shadow`，端口是 `127.0.0.1:55488`，数据卷是 `day72_auth_shadow_data`。

不要把这些脚本指向 `enterprise-agent-postgres-1`、生产端口或生产数据卷。脚本在数据库名或端口不符时会中止。Day71 的容器、数据卷和目录都不在这里删除。

这里的 `auth` 实现 Day72 生命周期契约：

- 消费事实是 `authorization_request.status`，不是凭证行是否还在。
- 重试窗口从台账 `created_at` 起 15 分钟，刷新 `expires_at` 不能把它延长。
- `cleanup_expired_grants` 只终止已经超过重试窗口的 `issued` 请求，不删除窗口内的未消费凭证，也不把它们改成 `consumed`。
- 台账里的终止行至少保留到 `created_at` 之后 30 天。保留期内同一 `request_id` 不会再得到一张新凭证。

登录角色的口令由 `run_day72.py` 在进程内生成，不写入 SQL。

回滚：

```text
docker rm -f enterprise-agent-day72-auth-shadow
docker volume rm day72_auth_shadow_data
```

只删除上面这个容器和这个数据卷。不要删除 `enterprise-agent-postgres-1` 或 `enterprise-agent_postgres-data`。
