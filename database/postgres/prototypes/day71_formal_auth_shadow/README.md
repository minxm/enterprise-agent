# Day71 正式授权影子

这个目录只在独立 PostgreSQL 集群中执行。数据库名必须是 `day71_auth_shadow`。容器名是 `enterprise-agent-day71-auth-shadow`，端口是 `127.0.0.1:55487`，数据卷是 `day71_auth_shadow_data`。本机 Windows 排除端口包含 55387–55486，所以不使用 55432。

不要把这些脚本指向 `enterprise-agent-postgres-1` 或生产数据卷。脚本在数据库名不符时会中止。

`auth` 里没有记忆表。`shadow_agent` 只放合成记忆，用来检查上下文、版本、过期和审计。`business` 是空 schema，只为了让影子里的 `business_app` 能设置搜索路径。

登录角色的口令由 `run_day71.py` 在进程内生成，不写入 SQL。

清理函数没有定时任务。Day70 列出了 `cleanup_expired_grants`，但没有规定它是否删除尚未消费的过期凭证。本影子的函数体会删除三张凭证表中已过期的行并保留台账。实测后，同一请求号再次签发得到 `consumed`，第 5.4 节的未消费刷新不再发生。文档写清删除范围之前，不要启用这个函数。

回滚：

```text
docker rm -f enterprise-agent-day71-auth-shadow
docker volume rm day71_auth_shadow_data
```

只删除上面这个容器和这个数据卷。不要删除 `enterprise-agent-postgres-1` 或 `enterprise-agent_postgres-data`。
