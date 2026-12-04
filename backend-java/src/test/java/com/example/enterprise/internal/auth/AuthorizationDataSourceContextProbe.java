package com.example.enterprise.internal.auth;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import com.zaxxer.hikari.HikariDataSource;
import java.sql.Connection;
import java.sql.SQLException;
import java.time.Instant;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import javax.sql.DataSource;
import org.slf4j.LoggerFactory;
import org.springframework.boot.test.context.runner.ApplicationContextRunner;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.transaction.support.TransactionSynchronizationManager;

/**
 * Starts Spring's ApplicationContextRunner against AuthorizationDataSourceConfig.
 * This is not a JDBC-only main and it is not wired into production.
 */
public final class AuthorizationDataSourceContextProbe {

    private static final UUID TENANT_A = UUID.fromString("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1");
    private static final UUID TENANT_B = UUID.fromString("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2");
    private static final UUID ACTOR_A = UUID.fromString("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11");

    private final List<Map<String, Object>> cases = new ArrayList<>();

    public static void main(String[] args) {
        int code = new AuthorizationDataSourceContextProbe().run(
                System.getenv("ENTERPRISE_AUTH_DB_URL"),
                System.getenv("ENTERPRISE_AUTH_DB_PASSWORD"));
        System.exit(code);
    }

    int run(String url, String password) {
        Logger root = (Logger) LoggerFactory.getLogger(org.slf4j.Logger.ROOT_LOGGER_NAME);
        ListAppender<ILoggingEvent> logs = new ListAppender<>();
        logs.start();
        root.addAppender(logs);
        try {
            absentConfig();
            partialConfig();
            rejectedUser("business_app", "business-user-rejected");
            rejectedUser("postgres", "superuser-rejected");
            unreachableAuthorizer();
            if (url == null || url.isBlank() || password == null || password.isBlank()) {
                fail("spring-authorizer", "authorization database settings were not provided");
            } else {
                liveAuthorizer(url, password);
            }
            boolean passwordHidden = password == null || password.isBlank() || !logText(logs).contains(password);
            pass("logs-omit-password", passwordHidden, Map.of());
        } finally {
            root.detachAppender(logs);
        }
        emit(password);
        return cases.stream().allMatch(item -> Boolean.TRUE.equals(item.get("passed"))) ? 0 : 1;
    }

    private void absentConfig() {
        new ApplicationContextRunner()
                .withUserConfiguration(AuthorizationDataSourceConfig.class)
                .run(context -> pass("absent-config",
                        context.getStartupFailure() == null
                                && !context.containsBean(AuthorizationDataSourceConfig.DATA_SOURCE)
                                && !context.containsBean("authorizationGrantWriter"),
                        Map.of("failed", context.getStartupFailure() != null)));
    }

    private void partialConfig() {
        captureFailure("partial-config", new ApplicationContextRunner()
                .withUserConfiguration(AuthorizationDataSourceConfig.class)
                .withPropertyValues("enterprise.authorization.datasource.url=jdbc:postgresql://127.0.0.1:1/enterprise"),
                "授权数据库配置不完整");
    }

    private void rejectedUser(String username, String id) {
        captureFailure(id, runner(username, "unused", "jdbc:postgresql://127.0.0.1:1/enterprise", 1, 1000),
                "授权连接不能使用业务账号或超级用户");
    }

    private void unreachableAuthorizer() {
        captureFailure("authorizer-unreachable",
                runner("agent_auth_shadow_authorizer", "unused", "jdbc:postgresql://127.0.0.1:1/enterprise", 1, 1000),
                "Connection");
    }

    private void liveAuthorizer(String url, String password) {
        HikariDataSource[] pool = new HikariDataSource[1];
        String requestId = "day68-spring-" + UUID.randomUUID();
        try {
            runner("agent_auth_shadow_authorizer", password, url, 1, 1000).run(context -> {
                if (context.getStartupFailure() != null) {
                    fail("spring-authorizer", safe(failureText(context), password));
                    return;
                }
                DataSource dataSource = context.getBean(AuthorizationDataSourceConfig.DATA_SOURCE, DataSource.class);
                pool[0] = (HikariDataSource) dataSource;
                DataSourceTransactionManager transactions = context.getBean(
                        AuthorizationDataSourceConfig.TRANSACTION_MANAGER, DataSourceTransactionManager.class);
                pass("transaction-manager-is-authorization-pool",
                        transactions.getDataSource() == dataSource
                                && !context.containsBean("dataSource")
                                && !context.containsBean("transactionManager"),
                        Map.of("pool", pool[0].getPoolName()));
                AuthorizationGrantWriter writer = context.getBean(AuthorizationGrantWriter.class);
                Instant expires = Instant.now().plusSeconds(90);
                String proof = "a".repeat(43);
                AuthorizationGrantWriter.MemoryGrant grant = new AuthorizationGrantWriter.MemoryGrant(
                        requestId, TENANT_A, ACTOR_A, "memory_list_user", null, "user",
                        false, false, null, null, null, expires, proof);
                AuthorizationGrantWriter.IssuedGrant issued = writer.issueMemory(grant);
                pass("issue-memory", "issued".equals(issued.outcome()), Map.of(
                        "grant_id", issued.grantId().toString(), "outcome", issued.outcome()));
                TransactionSynchronizationManager.initSynchronization();
                try {
                    AuthorizationGrantWriter.IssuedGrant reused = writer.issueMemory(grant);
                    pass("reuse-memory",
                            "reused".equals(reused.outcome()) && issued.grantId().equals(reused.grantId())
                                    && TransactionSynchronizationManager.getResource(dataSource) == null,
                            Map.of("outcome", reused.outcome()));
                } finally {
                    TransactionSynchronizationManager.clearSynchronization();
                }
                String conflict = sqlState(() -> writer.issueMemory(new AuthorizationGrantWriter.MemoryGrant(
                        requestId, TENANT_B, ACTOR_A, "memory_list_user", null, "user",
                        false, false, null, null, null, expires, proof)));
                pass("conflict-memory", "23505".equals(conflict), Map.of("sqlstate", String.valueOf(conflict)));
                AuthorizationGrantWriter.IssuedGrant run = writer.issueRun(new AuthorizationGrantWriter.RunGrant(
                        requestId + "-run", TENANT_A, ACTOR_A, "knowledge_qa_stream", "thread-day68", true, expires));
                pass("issue-run", "issued".equals(run.outcome()), Map.of(
                        "grant_id", run.grantId().toString(), "outcome", run.outcome()));
                pass("run-grant-has-no-write-input", java.util.Arrays.stream(
                        AuthorizationGrantWriter.RunGrant.class.getRecordComponents())
                        .noneMatch(component -> component.getName().toLowerCase().contains("write")), Map.of());
                Map<String, Object> identity;
                boolean saturated;
                try {
                    identity = identity(dataSource);
                    saturated = poolTimesOut(pool[0]);
                } catch (SQLException exception) {
                    fail("spring-authorizer", safe(exception.toString(), password));
                    return;
                }
                pass("authorizer-identity",
                        "agent_auth_shadow_authorizer".equals(identity.get("current_user"))
                                && Boolean.FALSE.equals(identity.get("rolsuper")),
                        identity);
                pass("pool-does-not-grow", saturated, Map.of("maximum", pool[0].getMaximumPoolSize()));
            });
            pass("pool-closed", pool[0] != null && pool[0].isClosed(), Map.of());
        } catch (RuntimeException exception) {
            fail("spring-authorizer", safe(exception.toString(), password));
        }
    }

    private static boolean poolTimesOut(HikariDataSource pool) throws SQLException {
        try (Connection held = pool.getConnection()) {
            long started = System.nanoTime();
            try (Connection ignored = pool.getConnection()) {
                return false;
            } catch (SQLException exception) {
                return System.nanoTime() - started < 5_000_000_000L;
            }
        }
    }

    private void captureFailure(String id, ApplicationContextRunner runner, String expected) {
        try {
            runner.run(context -> {
                String text = failureText(context);
                pass(id, context.getStartupFailure() != null && text.contains(expected) && !text.contains("business_app connected"),
                        Map.of("failed", context.getStartupFailure() != null));
            });
        } catch (RuntimeException exception) {
            pass(id, String.valueOf(exception.getMessage()).contains(expected), Map.of("failed", true));
        }
    }

    private static ApplicationContextRunner runner(
            String username, String password, String url, int poolSize, int timeoutMs) {
        return new ApplicationContextRunner()
                .withUserConfiguration(AuthorizationDataSourceConfig.class)
                .withPropertyValues(
                        "enterprise.authorization.datasource.url=" + url,
                        "enterprise.authorization.datasource.username=" + username,
                        "enterprise.authorization.datasource.password=" + password,
                        "enterprise.authorization.schema=auth_shadow",
                        "enterprise.authorization.datasource.maximum-pool-size=" + poolSize,
                        "enterprise.authorization.datasource.connection-timeout-ms=" + timeoutMs);
    }

    private static Map<String, Object> identity(DataSource dataSource) throws SQLException {
        try (Connection connection = dataSource.getConnection();
                var statement = connection.createStatement();
                var rows = statement.executeQuery("""
                        select current_user, rolsuper from pg_roles where rolname = current_user
                        """)) {
            rows.next();
            Map<String, Object> values = new LinkedHashMap<>();
            values.put("current_user", rows.getString(1));
            values.put("rolsuper", rows.getBoolean(2));
            return values;
        }
    }

    private static String failureText(org.springframework.boot.test.context.assertj.AssertableApplicationContext context) {
        StringBuilder text = new StringBuilder();
        Throwable failure = context.getStartupFailure();
        while (failure != null) {
            if (failure.getMessage() != null) {
                text.append(failure.getMessage()).append('\n');
            }
            failure = failure.getCause();
        }
        return text.toString();
    }

    private static String sqlState(SqlCall call) {
        try {
            call.run();
            return null;
        } catch (AuthorizationGrantException exception) {
            return exception.sqlState();
        }
    }

    private static String logText(ListAppender<ILoggingEvent> logs) {
        StringBuilder text = new StringBuilder();
        for (ILoggingEvent event : logs.list) {
            text.append(event.getFormattedMessage()).append('\n');
        }
        return text.toString();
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
        json.append("]}");
        System.out.println(json);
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
                json.append(toJson(String.valueOf(entry.getKey()), password))
                        .append(':')
                        .append(toJson(entry.getValue(), password));
            }
            return json.append('}').toString();
        }
        return "\"" + safe(String.valueOf(value), password).replace("\\", "\\\\").replace("\"", "\\\"") + "\"";
    }

    private static String safe(String text, String password) {
        if (text == null) {
            return "";
        }
        String cleaned = password == null || password.isBlank() ? text : text.replace(password, "***");
        return cleaned.replaceAll("(?i)password\\S*", "password");
    }

    @FunctionalInterface
    private interface SqlCall {
        void run();
    }
}
