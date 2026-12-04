package com.example.enterprise.internal.auth;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import java.time.Instant;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import javax.sql.DataSource;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.boot.test.context.runner.ApplicationContextRunner;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.context.annotation.Primary;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.transaction.PlatformTransactionManager;

/** One shadow authorizer pool beside a separate business pool. */
public final class Day71SpringProbe {
    private static final UUID TENANT = UUID.fromString("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1");
    private static final UUID ACTOR = UUID.fromString("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11");
    private final List<Map<String, Object>> cases = new ArrayList<>();

    public static void main(String[] args) {
        System.exit(new Day71SpringProbe().run());
    }

    private int run() {
        String database = System.getenv("DAY71_DB");
        String port = System.getenv("DAY71_PORT");
        String authPassword = System.getenv("DAY71_AUTHORIZER_PASSWORD");
        String businessPassword = System.getenv("DAY71_BUSINESS_PASSWORD");
        if (!"day71_auth_shadow".equals(database) || "5432".equals(port)
                || authPassword == null || businessPassword == null) {
            fail("spring-target", "shadow target is incomplete");
            emit(authPassword);
            return 2;
        }
        String url = "jdbc:postgresql://127.0.0.1:" + port + "/" + database;
        if (url.contains("user=") || url.contains("password=")) {
            fail("spring-url", "url carries credentials");
            emit(authPassword);
            return 2;
        }
        HikariDataSource[] authPool = new HikariDataSource[1];
        try {
            new ApplicationContextRunner()
                    .withUserConfiguration(AuthorizationDataSourceConfig.class, ShadowBusinessConfig.class)
                    .withPropertyValues(
                            "enterprise.authorization.datasource.url=" + url,
                            "enterprise.authorization.datasource.username=agent_authorizer",
                            "enterprise.authorization.datasource.password=" + authPassword,
                            "enterprise.authorization.schema=auth",
                            "enterprise.authorization.datasource.maximum-pool-size=2",
                            "enterprise.authorization.datasource.connection-timeout-ms=3000",
                            "day71.business.url=" + url,
                            "day71.business.password=" + businessPassword)
                    .run(context -> {
                        if (context.getStartupFailure() != null) {
                            fail("spring-context", "startup failed");
                            return;
                        }
                        DataSource business = context.getBean("dataSource", DataSource.class);
                        DataSource auth = context.getBean(AuthorizationDataSourceConfig.DATA_SOURCE, DataSource.class);
                        PlatformTransactionManager primary = context.getBean(PlatformTransactionManager.class);
                        DataSourceTransactionManager businessTransactions = context.getBean(
                                "transactionManager", DataSourceTransactionManager.class);
                        AuthorizationGrantWriter writer = context.getBean(AuthorizationGrantWriter.class);
                        authPool[0] = (HikariDataSource) auth;
                        pass("spring-separate-pools",
                                business != auth
                                        && primary == businessTransactions
                                        && businessTransactions.getDataSource() == business
                                        && "business-app".equals(((HikariDataSource) business).getPoolName())
                                        && "authorization-grant".equals(((HikariDataSource) auth).getPoolName())
                                        && "business_app".equals(((HikariDataSource) business).getUsername())
                                        && "agent_authorizer".equals(((HikariDataSource) auth).getUsername()),
                                Map.of());
                        String request = "day71-spring-" + UUID.randomUUID();
                        Instant expires = Instant.now().plusSeconds(90);
                        AuthorizationGrantWriter.IssuedGrant memory = writer.issueMemory(new AuthorizationGrantWriter.MemoryGrant(
                                request, TENANT, ACTOR, "memory_list_user", null, "user", false, false, null, null, null, expires));
                        AuthorizationGrantWriter.IssuedGrant again = writer.issueMemory(new AuthorizationGrantWriter.MemoryGrant(
                                request, TENANT, ACTOR, "memory_list_user", null, "user", false, false, null, null, null, expires));
                        AuthorizationGrantWriter.IssuedGrant run = writer.issueRun(new AuthorizationGrantWriter.RunGrant(
                                request + "-run", TENANT, ACTOR, "knowledge_qa_history", "thread-day71", false, expires));
                        AuthorizationGrantWriter.IssuedGrant expire = writer.issueExpire(new AuthorizationGrantWriter.ExpireGrant(
                                request + "-expire", TENANT, AuthorizationGrantWriter.MAINTENANCE_ACTOR, 4, expires));
                        pass("spring-three-grants-and-retry",
                                "issued".equals(memory.outcome()) && "reused".equals(again.outcome())
                                        && memory.grantId().equals(again.grantId())
                                        && "issued".equals(run.outcome()) && "issued".equals(expire.outcome()),
                                Map.of("retry", again.outcome()));
                    });
            pass("spring-pool-closed", authPool[0] != null && authPool[0].isClosed(), Map.of());
            boolean rejected = false;
            try {
                new ApplicationContextRunner()
                        .withUserConfiguration(AuthorizationDataSourceConfig.class)
                        .withPropertyValues(
                                "enterprise.authorization.datasource.url=" + url,
                                "enterprise.authorization.datasource.username=business_app",
                                "enterprise.authorization.datasource.password=" + businessPassword,
                                "enterprise.authorization.schema=auth")
                        .run(context -> {
                            if (context.getStartupFailure() == null) {
                                throw new IllegalStateException("business login was accepted");
                            }
                        });
                rejected = true;
            } catch (RuntimeException exception) {
                rejected = false;
            }
            pass("spring-business-login-rejected", rejected, Map.of());
        } catch (RuntimeException exception) {
            fail("spring-context", "context failed");
        }
        emit(authPassword);
        return cases.stream().allMatch(item -> Boolean.TRUE.equals(item.get("passed"))) ? 0 : 1;
    }

    @Configuration
    static class ShadowBusinessConfig {
        @Bean(name = "dataSource")
        public DataSource dataSource(org.springframework.core.env.Environment environment) {
            HikariConfig config = new HikariConfig();
            config.setJdbcUrl(environment.getProperty("day71.business.url"));
            config.setUsername("business_app");
            config.setPassword(environment.getProperty("day71.business.password"));
            config.setPoolName("business-app");
            config.setMaximumPoolSize(2);
            config.setMinimumIdle(0);
            config.setConnectionTimeout(3000);
            config.setConnectionInitSql("SET search_path TO business");
            return new HikariDataSource(config);
        }

        @Bean(name = "transactionManager")
        @Primary
        public PlatformTransactionManager transactionManager(@Qualifier("dataSource") DataSource dataSource) {
            return new DataSourceTransactionManager(dataSource);
        }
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
        System.out.println("DAY71_JSON:" + json.append("]}"));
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
