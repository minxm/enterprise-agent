package com.example.enterprise.internal.auth;

import com.zaxxer.hikari.HikariDataSource;
import java.time.Instant;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.boot.test.context.runner.ApplicationContextRunner;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;

/**
 * One Spring authorization pool issues memory, run, and expire grants.
 */
public final class UnifiedGrantSpringProbe {

    private static final UUID TENANT = UUID.fromString("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1");
    private static final UUID ACTOR = UUID.fromString("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11");
    private final List<Map<String, Object>> cases = new ArrayList<>();

    public static void main(String[] args) {
        System.exit(new UnifiedGrantSpringProbe().run(
                System.getenv("ENTERPRISE_AUTH_DB_URL"),
                System.getenv("ENTERPRISE_AUTH_DB_PASSWORD")));
    }

    private int run(String url, String password) {
        if (url == null || url.isBlank() || password == null || password.isBlank()) {
            fail("spring-settings", "authorization database settings were not provided");
            emit(password);
            return 2;
        }
        HikariDataSource[] pool = new HikariDataSource[1];
        try {
            new ApplicationContextRunner()
                    .withUserConfiguration(AuthorizationDataSourceConfig.class)
                    .withPropertyValues(
                            "enterprise.authorization.datasource.url=" + url,
                            "enterprise.authorization.datasource.username=agent_auth_shadow_authorizer",
                            "enterprise.authorization.datasource.password=" + password,
                            "enterprise.authorization.schema=auth_unified_shadow",
                            "enterprise.authorization.datasource.maximum-pool-size=2",
                            "enterprise.authorization.datasource.connection-timeout-ms=3000")
                    .run(context -> {
                        if (context.getStartupFailure() != null) {
                            fail("spring-context", "startup failed");
                            return;
                        }
                        HikariDataSource dataSource = (HikariDataSource) context.getBean(
                                AuthorizationDataSourceConfig.DATA_SOURCE, javax.sql.DataSource.class);
                        pool[0] = dataSource;
                        DataSourceTransactionManager transactions = context.getBean(
                                AuthorizationDataSourceConfig.TRANSACTION_MANAGER, DataSourceTransactionManager.class);
                        AuthorizationGrantWriter writer = context.getBean(AuthorizationGrantWriter.class);
                        pass("spring-one-pool", transactions.getDataSource() == dataSource
                                && "authorization-grant".equals(dataSource.getPoolName()), Map.of());
                        String request = "day69-spring-" + UUID.randomUUID();
                        Instant expires = Instant.now().plusSeconds(90);
                        AuthorizationGrantWriter.IssuedGrant memory = writer.issueMemory(new AuthorizationGrantWriter.MemoryGrant(
                                request, TENANT, ACTOR, "memory_list_user", null, "user", false, false, null, null, null, expires, "a".repeat(43)));
                        AuthorizationGrantWriter.IssuedGrant run = writer.issueRun(new AuthorizationGrantWriter.RunGrant(
                                request + "-run", TENANT, ACTOR, "knowledge_qa_history", "thread-day69", false, expires));
                        AuthorizationGrantWriter.IssuedGrant expire = writer.issueExpire(new AuthorizationGrantWriter.ExpireGrant(
                                request + "-expire", TENANT, AuthorizationGrantWriter.MAINTENANCE_ACTOR, 5, expires));
                        pass("spring-three-grants",
                                "issued".equals(memory.outcome()) && "issued".equals(run.outcome()) && "issued".equals(expire.outcome()),
                                Map.of("memory", memory.outcome(), "run", run.outcome(), "expire", expire.outcome()));
                    });
            pass("spring-pool-closed", pool[0] != null && pool[0].isClosed(), Map.of());
        } catch (RuntimeException exception) {
            fail("spring-context", "context failed");
        }
        emit(password);
        return cases.stream().allMatch(item -> Boolean.TRUE.equals(item.get("passed"))) ? 0 : 1;
    }

    private void pass(String id, boolean passed, Map<String, ?> detail) {
        Map<String, Object> item = new LinkedHashMap<>();
        item.put("id", id);
        item.put("passed", passed);
        item.put("detail", detail);
        cases.add(item);
    }

    private void fail(String id, String message) {
        pass(id, false, Map.of("message", message));
    }

    private void emit(String password) {
        StringBuilder json = new StringBuilder("{\"cases\":[");
        for (int index = 0; index < cases.size(); index++) {
            if (index > 0) {
                json.append(',');
            }
            json.append(toJson(cases.get(index), password));
        }
        System.out.println("DAY69_JSON:" + json.append("]}"));
    }

    private static String toJson(Object value, String password) {
        if (value == null) {
            return "null";
        }
        if (value instanceof Boolean || value instanceof Number) {
            return value.toString();
        }
        if (value instanceof Map<?, ?> map) {
            StringBuilder json = new StringBuilder("{");
            boolean first = true;
            for (Map.Entry<?, ?> entry : map.entrySet()) {
                if (!first) {
                    json.append(',');
                }
                first = false;
                json.append(toJson(String.valueOf(entry.getKey()), password)).append(':').append(toJson(entry.getValue(), password));
            }
            return json.append('}').toString();
        }
        String text = String.valueOf(value);
        if (password != null && !password.isBlank()) {
            text = text.replace(password, "***");
        }
        return "\"" + text.replace("\\", "\\\\").replace("\"", "\\\"") + "\"";
    }
}
