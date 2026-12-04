package com.example.enterprise.internal.auth;

import java.sql.Connection;
import javax.sql.DataSource;
import java.sql.DriverManager;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Types;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import java.util.UUID;

/**
 * JDBC probe for the Day69 unified shadow. Not used by production clients.
 */
public final class UnifiedGrantJdbcProbe {

    private static final UUID TENANT_A = UUID.fromString("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1");
    private static final UUID TENANT_B = UUID.fromString("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2");
    private static final UUID ACTOR_A = UUID.fromString("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11");

    private final List<Map<String, Object>> cases = new ArrayList<>();

    public static void main(String[] args) {
        System.exit(new UnifiedGrantJdbcProbe().run());
    }

    private int run() {
        String url = "jdbc:postgresql://" + env("PGHOST", "127.0.0.1") + ":" + env("PGPORT", "5432") + "/" + required("PGDATABASE");
        String user = required("DAY69_AUTHORIZER_USER");
        String password = required("DAY69_AUTHORIZER_PASSWORD");
        if (user.equals("postgres") || user.equals("business_app") || user.equals("agent_app")) {
            fail("refused-user", "shadow authorizer is required");
            emit(password);
            return 2;
        }
        AuthorizationGrantWriter writer = new AuthorizationGrantWriter("auth_unified_shadow");
        try (Connection connection = connect(url, user, password)) {
            Map<String, Object> who = identity(connection);
            pass("authorizer-identity", "agent_auth_shadow_authorizer".equals(who.get("current_user"))
                    && Boolean.FALSE.equals(who.get("rolsuper")), who);
            AuthorizationGrantWriter.GrantCommand command = (sql, values) -> one(connection, sql, values);
            String request = "day69-jdbc-" + UUID.randomUUID();
            Instant expires = Instant.now().plusSeconds(90);
            String proof = "a".repeat(43);
            AuthorizationGrantWriter.IssuedGrant issued = writer.issueMemory(command, new AuthorizationGrantWriter.MemoryGrant(
                    request, TENANT_A, ACTOR_A, "memory_list_user", null, "user", false, false, null, null, null, expires, proof));
            AuthorizationGrantWriter.IssuedGrant reused = writer.issueMemory(command, new AuthorizationGrantWriter.MemoryGrant(
                    request, TENANT_A, ACTOR_A, "memory_list_user", null, "user", false, false, null, null, null, expires, proof));
            pass("jdbc-memory", "issued".equals(issued.outcome()) && "reused".equals(reused.outcome())
                    && issued.grantId().equals(reused.grantId()), Map.of("outcome", reused.outcome()));
            pass("jdbc-memory-conflict", "23505".equals(sqlState(() -> writer.issueMemory(command, new AuthorizationGrantWriter.MemoryGrant(
                    request, TENANT_B, ACTOR_A, "memory_list_user", null, "user", false, false, null, null, null, expires, proof)))),
                    Map.of("sqlstate", "23505"));
            pass("jdbc-cross-kind", "23505".equals(sqlState(() -> writer.issueRun(command, new AuthorizationGrantWriter.RunGrant(
                    request, TENANT_A, ACTOR_A, "knowledge_qa_stream", "thread-day69", true, expires)))),
                    Map.of("sqlstate", "23505"));
            AuthorizationGrantWriter.IssuedGrant run = writer.issueRun(command, new AuthorizationGrantWriter.RunGrant(
                    request + "-run", TENANT_A, ACTOR_A, "knowledge_qa_stream", "thread-day69", true, expires));
            pass("jdbc-run", "issued".equals(run.outcome()), Map.of("outcome", run.outcome()));
            AuthorizationGrantWriter.IssuedGrant expire = writer.issueExpire(command, new AuthorizationGrantWriter.ExpireGrant(
                    request + "-expire", TENANT_A, AuthorizationGrantWriter.MAINTENANCE_ACTOR, 10, expires));
            pass("jdbc-expire", "issued".equals(expire.outcome()), Map.of("outcome", expire.outcome()));
            pass("jdbc-expire-user-rejected", rejectsUserExpire(writer, command, request + "-user", expires), Map.of());
        } catch (SQLException exception) {
            fail("jdbc-session", exception.getSQLState() + " " + safe(exception.getMessage(), password));
        }
        pass("jdbc-connection-failure-is-not-issued", connectionFailureIsNotIssued(), Map.of("sqlstate", "08001"));
        emit(password);
        return cases.stream().allMatch(item -> Boolean.TRUE.equals(item.get("passed"))) ? 0 : 1;
    }

    private static boolean connectionFailureIsNotIssued() {
        AuthorizationGrantWriter writer = new AuthorizationGrantWriter("auth_unified_shadow", new BrokenDataSource());
        try {
            AuthorizationGrantWriter.IssuedGrant issued = writer.issueMemory(new AuthorizationGrantWriter.MemoryGrant(
                    "day69-refused", TENANT_A, ACTOR_A, "memory_list_user", null, "user", false, false, null, null, null,
                    Instant.now().plusSeconds(90), "a".repeat(43)));
            return issued == null;
        } catch (AuthorizationGrantException exception) {
            return "08001".equals(exception.sqlState()) && !exception.getMessage().contains("issued");
        }
    }

    private static boolean rejectsUserExpire(
            AuthorizationGrantWriter writer, AuthorizationGrantWriter.GrantCommand command, String request, Instant expires) {
        try {
            writer.issueExpire(command, new AuthorizationGrantWriter.ExpireGrant(
                    request, TENANT_A, ACTOR_A, 10, expires));
            return false;
        } catch (IllegalArgumentException exception) {
            return true;
        }
    }

    private static AuthorizationGrantWriter.IssuedGrant one(Connection connection, String sql, List<Object> values) {
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            for (int index = 0; index < values.size(); index++) {
                Object value = values.get(index);
                if (value == null) {
                    statement.setNull(index + 1, Types.OTHER);
                } else if (value instanceof Instant instant) {
                    statement.setObject(index + 1, OffsetDateTime.ofInstant(instant, ZoneOffset.UTC));
                } else {
                    statement.setObject(index + 1, value);
                }
            }
            try (ResultSet rows = statement.executeQuery()) {
                if (!rows.next()) {
                    throw new SQLException("no grant row", "02000");
                }
                return new AuthorizationGrantWriter.IssuedGrant(rows.getObject(1, UUID.class), rows.getString(2));
            }
        } catch (SQLException exception) {
            throw new AuthorizationGrantException(exception.getSQLState(), exception);
        }
    }

    private static String sqlState(SqlCall call) {
        try {
            call.run();
            return null;
        } catch (AuthorizationGrantException exception) {
            return exception.sqlState();
        }
    }

    private static Map<String, Object> identity(Connection connection) throws SQLException {
        try (var statement = connection.createStatement();
                var rows = statement.executeQuery("select current_user, rolsuper from pg_roles where rolname = current_user")) {
            rows.next();
            Map<String, Object> values = new LinkedHashMap<>();
            values.put("current_user", rows.getString(1));
            values.put("rolsuper", rows.getBoolean(2));
            return values;
        }
    }

    private static Connection connect(String url, String user, String password) throws SQLException {
        Properties properties = new Properties();
        properties.setProperty("user", user);
        properties.setProperty("password", password);
        properties.setProperty("connectTimeout", "5");
        return DriverManager.getConnection(url, properties);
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
        return "\"" + safe(String.valueOf(value), password).replace("\\", "\\\\").replace("\"", "\\\"") + "\"";
    }

    private static String safe(String text, String password) {
        String cleaned = text == null ? "" : text;
        if (password != null && !password.isBlank()) {
            cleaned = cleaned.replace(password, "***");
        }
        return cleaned;
    }

    private static String required(String name) {
        String value = System.getenv(name);
        if (value == null || value.isBlank()) {
            throw new IllegalStateException("missing environment");
        }
        return value;
    }

    private static String env(String name, String fallback) {
        String value = System.getenv(name);
        return value == null || value.isBlank() ? fallback : value;
    }

    @FunctionalInterface
    private interface SqlCall {
        void run();
    }

    private static final class BrokenDataSource implements DataSource {
        @Override
        public Connection getConnection() throws java.sql.SQLException {
            throw new java.sql.SQLException("connection refused", "08001");
        }

        @Override
        public Connection getConnection(String username, String password) throws java.sql.SQLException {
            return getConnection();
        }

        @Override
        public java.io.PrintWriter getLogWriter() {
            return null;
        }

        @Override
        public void setLogWriter(java.io.PrintWriter out) {
        }

        @Override
        public void setLoginTimeout(int seconds) {
        }

        @Override
        public int getLoginTimeout() {
            return 0;
        }

        @Override
        public java.util.logging.Logger getParentLogger() throws java.sql.SQLFeatureNotSupportedException {
            throw new java.sql.SQLFeatureNotSupportedException();
        }

        @Override
        public <T> T unwrap(Class<T> iface) {
            throw new UnsupportedOperationException();
        }

        @Override
        public boolean isWrapperFor(Class<?> iface) {
            return false;
        }
    }
}
