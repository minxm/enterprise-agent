package com.example.enterprise.internal.auth;

import java.sql.Connection;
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
import javax.sql.DataSource;

/** JDBC checks against the Day71 shadow cluster. */
public final class Day71JdbcProbe {
    private static final UUID TENANT = UUID.fromString("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1");
    private static final UUID OTHER = UUID.fromString("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2");
    private static final UUID ACTOR = UUID.fromString("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11");
    private final List<Map<String, Object>> cases = new ArrayList<>();

    public static void main(String[] args) {
        System.exit(new Day71JdbcProbe().run());
    }

    private int run() {
        String database = required("DAY71_DB");
        if (!"day71_auth_shadow".equals(database)) {
            fail("jdbc-database", "shadow database name is required");
            emit();
            return 2;
        }
        int port = Integer.parseInt(required("DAY71_PORT"));
        if (port == 5432) {
            fail("jdbc-port", "production port is refused");
            emit();
            return 2;
        }
        String user = required("DAY71_AUTHORIZER_USER");
        String password = required("DAY71_AUTHORIZER_PASSWORD");
        if (user.equals("postgres") || user.equals("business_app") || user.equals("agent_app")) {
            fail("jdbc-user", "authorizer login is required");
            emit();
            return 2;
        }
        String url = "jdbc:postgresql://127.0.0.1:" + port + "/" + database;
        AuthorizationGrantWriter writer = new AuthorizationGrantWriter("auth");
        try (Connection connection = connect(url, user, password)) {
            String who = oneString(connection, "select current_user");
            boolean superuser = oneBoolean(connection, "select rolsuper from pg_roles where rolname = current_user");
            String level = oneString(connection, "show transaction_isolation");
            pass("jdbc-identity", "agent_authorizer".equals(who) && !superuser && "read committed".equals(level),
                    Map.of("user", who, "isolation", level));
            AuthorizationGrantWriter.GrantCommand command = (sql, values) -> query(connection, sql, values);
            String request = "day71-jdbc-" + UUID.randomUUID();
            Instant expires = Instant.now().plusSeconds(90);
            AuthorizationGrantWriter.IssuedGrant issued = writer.issueMemory(command, memory(request, TENANT, false, false));
            AuthorizationGrantWriter.IssuedGrant retried = writer.issueMemory(command, memory(request, TENANT, false, false));
            pass("jdbc-retry-same-request",
                    "issued".equals(issued.outcome()) && "reused".equals(retried.outcome()) && issued.grantId().equals(retried.grantId()),
                    Map.of("grant", retried.grantId().toString()));
            pass("jdbc-claim-conflict", "23505".equals(state(() -> writer.issueMemory(command, memory(request, OTHER, false, false)))),
                    Map.of());
            AuthorizationGrantWriter.IssuedGrant run = writer.issueRun(command, new AuthorizationGrantWriter.RunGrant(
                    request + "-run", TENANT, ACTOR, "knowledge_qa_stream", "thread-day71", true, expires));
            AuthorizationGrantWriter.IssuedGrant expire = writer.issueExpire(command, new AuthorizationGrantWriter.ExpireGrant(
                    request + "-expire", TENANT, AuthorizationGrantWriter.MAINTENANCE_ACTOR, 10, expires));
            pass("jdbc-run-and-expire", "issued".equals(run.outcome()) && "issued".equals(expire.outcome()), Map.of());
            pass("jdbc-expire-user-rejected-before-sql", rejectsUser(writer, command, request + "-user", expires), Map.of());
        } catch (SQLException exception) {
            fail("jdbc-session", exception.getSQLState());
        }
        pass("jdbc-connect-failure-not-issued", failureIsNotIssued(), Map.of());
        emit();
        return cases.stream().allMatch(item -> Boolean.TRUE.equals(item.get("passed"))) ? 0 : 1;
    }

    private static AuthorizationGrantWriter.MemoryGrant memory(String request, UUID tenant, boolean read, boolean write) {
        return new AuthorizationGrantWriter.MemoryGrant(
                request, tenant, ACTOR, "memory_list_user", null, "user", read, write, null, null, null, Instant.now().plusSeconds(90));
    }

    private static boolean rejectsUser(
            AuthorizationGrantWriter writer, AuthorizationGrantWriter.GrantCommand command, String request, Instant expires) {
        try {
            writer.issueExpire(command, new AuthorizationGrantWriter.ExpireGrant(request, TENANT, ACTOR, 10, expires));
            return false;
        } catch (IllegalArgumentException exception) {
            return true;
        }
    }

    private static boolean failureIsNotIssued() {
        AuthorizationGrantWriter writer = new AuthorizationGrantWriter("auth", new BrokenDataSource());
        try {
            writer.issueMemory(memory("day71-refused", TENANT, false, false));
            return false;
        } catch (AuthorizationGrantException exception) {
            return "08001".equals(exception.sqlState()) && !exception.getMessage().contains("issued");
        }
    }

    private static AuthorizationGrantWriter.IssuedGrant query(Connection connection, String sql, List<Object> values) {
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
                    throw new SQLException("no row", "02000");
                }
                return new AuthorizationGrantWriter.IssuedGrant(rows.getObject(1, UUID.class), rows.getString(2));
            }
        } catch (SQLException exception) {
            throw new AuthorizationGrantException(exception.getSQLState(), exception);
        }
    }

    private static String state(SqlCall call) {
        try {
            call.run();
            return null;
        } catch (AuthorizationGrantException exception) {
            return exception.sqlState();
        }
    }

    private static Connection connect(String url, String user, String password) throws SQLException {
        Properties properties = new Properties();
        properties.setProperty("user", user);
        properties.setProperty("password", password);
        properties.setProperty("connectTimeout", "5");
        return DriverManager.getConnection(url, properties);
    }

    private static String oneString(Connection connection, String sql) throws SQLException {
        try (var statement = connection.createStatement(); var rows = statement.executeQuery(sql)) {
            rows.next();
            return rows.getString(1);
        }
    }

    private static boolean oneBoolean(Connection connection, String sql) throws SQLException {
        try (var statement = connection.createStatement(); var rows = statement.executeQuery(sql)) {
            rows.next();
            return rows.getBoolean(1);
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

    private void emit() {
        StringBuilder json = new StringBuilder("{\"cases\":[");
        for (int index = 0; index < cases.size(); index++) {
            if (index > 0) {
                json.append(',');
            }
            json.append(toJson(cases.get(index)));
        }
        System.out.println("DAY71_JSON:" + json.append("]}"));
    }

    private static String toJson(Object value) {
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
                json.append(toJson(String.valueOf(entry.getKey()))).append(':').append(toJson(entry.getValue()));
            }
            return json.append('}').toString();
        }
        return "\"" + String.valueOf(value).replace("\\", "\\\\").replace("\"", "\\\"") + "\"";
    }

    private static String required(String name) {
        String value = System.getenv(name);
        if (value == null || value.isBlank()) {
            throw new IllegalStateException("missing environment");
        }
        return value;
    }

    @FunctionalInterface
    private interface SqlCall {
        void run();
    }

    private static final class BrokenDataSource implements DataSource {
        @Override
        public Connection getConnection() throws SQLException {
            throw new SQLException("connection refused", "08001");
        }

        @Override
        public Connection getConnection(String username, String password) throws SQLException {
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
