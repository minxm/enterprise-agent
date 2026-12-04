package com.example.enterprise.internal.auth;

import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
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
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;

/**
 * One-shot JDBC probe. Not a Spring bean and not used by production clients.
 * Credentials come from the process environment and are never printed.
 */
public final class AuthorizationGrantJdbcProbe {

    private static final UUID TENANT_A = UUID.fromString("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1");
    private static final UUID TENANT_B = UUID.fromString("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2");
    private static final UUID ACTOR_A = UUID.fromString("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11");
    private static final UUID ACTOR_B = UUID.fromString("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbb21");
    private static final UUID MEMORY = UUID.fromString("cccccccc-cccc-4ccc-8ccc-cccccccccc01");

    private final List<Map<String, Object>> cases = new ArrayList<>();

    public static void main(String[] args) {
        int code = new AuthorizationGrantJdbcProbe().run();
        System.exit(code);
    }

    private int run() {
        String host = env("PGHOST", "127.0.0.1");
        String port = env("PGPORT", "5432");
        String database = required("PGDATABASE");
        String authorizerUser = required("DAY67_AUTHORIZER_USER");
        String appUser = required("DAY67_APP_USER");
        String authorizerPassword = required("DAY67_AUTHORIZER_PASSWORD");
        String appPassword = required("DAY67_APP_PASSWORD");
        if (authorizerUser.equals(appUser) || authorizerUser.equals("postgres") || appUser.equals("postgres")) {
            fail("refused-user", "shadow login roles are required");
            emit();
            return 2;
        }
        try (Connection authorizer = connect(host, port, database, authorizerUser, authorizerPassword);
                Connection app = connect(host, port, database, appUser, appPassword)) {
            Map<String, Object> who = identity(authorizer);
            pass("authorizer-identity", who.get("current_user").equals(authorizerUser)
                    && Boolean.FALSE.equals(who.get("rolsuper"))
                    && Boolean.FALSE.equals(who.get("rolbypassrls")), who);
            Map<String, Object> appWho = identity(app);
            pass("app-identity", appWho.get("current_user").equals(appUser)
                    && Boolean.FALSE.equals(appWho.get("rolsuper")), appWho);
            boolean boundary = privilegeBoundary(authorizer, app, authorizerUser);
            if (!boundary) {
                emit();
                return 2;
            }
            issueMemoryAndRun(authorizer, app);
            interruptOwnSession(host, port, database, authorizerUser, authorizerPassword);
            unreachablePort();
        } catch (SQLException exception) {
            fail("jdbc-session", exception.getSQLState() + " " + safe(exception.getMessage()));
            emit();
            return 1;
        }
        emit();
        return cases.stream().allMatch(item -> Boolean.TRUE.equals(item.get("passed"))) ? 0 : 1;
    }

    private boolean privilegeBoundary(Connection authorizer, Connection app, String authorizerUser) throws SQLException {
        boolean ok = true;
        ok &= pass("authorizer-insert", sqlState(authorizer, """
                INSERT INTO auth_shadow.authorization_grant (
                    grant_id, request_id, tenant_id, actor_id, action, resource_type, scope,
                    allow_tenant_read, allow_tenant_write, expires_at
                ) VALUES (
                    gen_random_uuid(), 'day67-jdbc-raw',
                    'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1',
                    'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11',
                    'memory_list_user', 'memory', 'user', false, false,
                    clock_timestamp() + interval '1 minute'
                )
                """) == null, Map.of("expected", "insert allowed"));
        ok &= denied(authorizer, "authorizer-select-grant", "SELECT count(*) FROM auth_shadow.authorization_grant");
        ok &= denied(authorizer, "authorizer-update-grant", "UPDATE auth_shadow.authorization_grant SET action = 'memory_delete'");
        ok &= denied(authorizer, "authorizer-delete-grant", "DELETE FROM auth_shadow.authorization_grant");
        ok &= denied(authorizer, "authorizer-update-context", "UPDATE auth_shadow.transaction_context SET action = 'memory_delete'");
        ok &= denied(authorizer, "authorizer-consume", "SELECT auth_shadow.consume_grant(gen_random_uuid())");
        ok &= denied(authorizer, "authorizer-set-role", "SET ROLE agent_auth_shadow_context_owner");
        ok &= pass("authorizer-not-owner-member", !member(authorizer, authorizerUser, "agent_auth_shadow_context_owner")
                && !member(authorizer, authorizerUser, "agent_migrator"), Map.of());
        ok &= denied(app, "app-issue", """
                SELECT grant_id, outcome FROM auth_shadow.issue_memory_grant(
                    gen_random_uuid(), 'day67-app-issue',
                    'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1',
                    'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11',
                    'memory_list_user', 'memory', NULL, 'user', false, false, NULL, NULL, NULL,
                    clock_timestamp() + interval '1 minute')
                """);
        ok &= denied(app, "app-select-grant", "SELECT count(*) FROM auth_shadow.authorization_grant");
        ok &= denied(app, "app-update-grant", "UPDATE auth_shadow.authorization_grant SET action = 'memory_delete'");
        Map<String, Boolean> functions = functionRights(app);
        ok &= pass("app-function-rights",
                Boolean.TRUE.equals(functions.get("consume_grant"))
                        && Boolean.TRUE.equals(functions.get("consume_run_grant"))
                        && Boolean.TRUE.equals(functions.get("attach_run"))
                        && Boolean.TRUE.equals(functions.get("current_context"))
                        && Boolean.FALSE.equals(functions.get("issue_memory_grant"))
                        && Boolean.FALSE.equals(functions.get("issue_run_grant"))
                        && Boolean.FALSE.equals(functions.get("revoke_run")),
                functions);
        return ok;
    }

    private static final String PROOF = "a".repeat(43);

    private void issueMemoryAndRun(Connection authorizer, Connection app) throws SQLException {
        AuthorizationGrantWriter writer = new AuthorizationGrantWriter("auth_shadow");
        JdbcGrantCommand command = new JdbcGrantCommand(authorizer);
        Instant expires = Instant.now().plusSeconds(90);
        AuthorizationGrantWriter.IssuedGrant created = writer.issueMemory(command, new AuthorizationGrantWriter.MemoryGrant(
                "day67-create", TENANT_A, ACTOR_A, "memory_create_user", null, "user",
                false, false, null, null, null, expires, PROOF));
        pass("issue-create-user", "issued".equals(created.outcome()), Map.of(
                "grant_id", created.grantId().toString(), "outcome", created.outcome()));
        AuthorizationGrantWriter.IssuedGrant reused = writer.issueMemory(command, new AuthorizationGrantWriter.MemoryGrant(
                "day67-create", TENANT_A, ACTOR_A, "memory_create_user", null, "user",
                false, false, null, null, null, expires, PROOF));
        pass("issue-same-request", "reused".equals(reused.outcome()) && created.grantId().equals(reused.grantId()), Map.of(
                "grant_id", reused.grantId().toString(), "outcome", reused.outcome()));
        pass("issue-different-tenant", sqlStateOf(() -> writer.issueMemory(command, new AuthorizationGrantWriter.MemoryGrant(
                "day67-create", TENANT_B, ACTOR_A, "memory_create_user", null, "user",
                false, false, null, null, null, expires, PROOF))).equals("23505"), Map.of("sqlstate", "23505"));
        pass("issue-different-actor", sqlStateOf(() -> writer.issueMemory(command, new AuthorizationGrantWriter.MemoryGrant(
                "day67-create", TENANT_A, ACTOR_B, "memory_create_user", null, "user",
                false, false, null, null, null, expires, PROOF))).equals("23505"), Map.of("sqlstate", "23505"));
        pass("issue-different-action", sqlStateOf(() -> writer.issueMemory(command, new AuthorizationGrantWriter.MemoryGrant(
                "day67-create", TENANT_A, ACTOR_A, "memory_list_user", null, "user",
                false, false, null, null, null, expires, PROOF))).equals("23505"), Map.of("sqlstate", "23505"));

        AuthorizationGrantWriter.IssuedGrant update = writer.issueMemory(command, new AuthorizationGrantWriter.MemoryGrant(
                "day67-update", TENANT_A, ACTOR_A, "memory_update", null, null,
                false, false, null, MEMORY, 1, expires, PROOF));
        AuthorizationGrantWriter.IssuedGrant delete = writer.issueMemory(command, new AuthorizationGrantWriter.MemoryGrant(
                "day67-delete", TENANT_A, ACTOR_A, "memory_delete", null, null,
                false, false, null, MEMORY, 1, expires, PROOF));
        AuthorizationGrantWriter.IssuedGrant list = writer.issueMemory(command, new AuthorizationGrantWriter.MemoryGrant(
                "day67-list", TENANT_A, ACTOR_A, "memory_list_user", null, "user",
                false, false, null, null, null, expires, PROOF));
        pass("issue-update-delete-list", "issued".equals(update.outcome()) && "issued".equals(delete.outcome())
                && "issued".equals(list.outcome()), Map.of(
                "update", update.grantId().toString(),
                "delete", delete.grantId().toString(),
                "list", list.grantId().toString()));

        app.setAutoCommit(false);
        try (PreparedStatement statement = app.prepareStatement("SELECT auth_shadow.consume_grant(?)")) {
            statement.setObject(1, created.grantId());
            statement.execute();
            app.rollback();
        }
        AuthorizationGrantWriter.IssuedGrant afterRollback = writer.issueMemory(command, new AuthorizationGrantWriter.MemoryGrant(
                "day67-create", TENANT_A, ACTOR_A, "memory_create_user", null, "user",
                false, false, null, null, null, expires, PROOF));
        pass("retry-after-rollback", "reused".equals(afterRollback.outcome())
                && created.grantId().equals(afterRollback.grantId()), Map.of("outcome", afterRollback.outcome()));

        try (PreparedStatement statement = app.prepareStatement("SELECT auth_shadow.consume_grant(?)")) {
            statement.setObject(1, created.grantId());
            statement.execute();
            app.commit();
        }
        AuthorizationGrantWriter.IssuedGrant consumed = writer.issueMemory(command, new AuthorizationGrantWriter.MemoryGrant(
                "day67-create", TENANT_A, ACTOR_A, "memory_create_user", null, "user",
                false, false, null, null, null, expires, PROOF));
        pass("reissue-after-consume", "consumed".equals(consumed.outcome())
                && created.grantId().equals(consumed.grantId()), Map.of(
                "grant_id", consumed.grantId().toString(), "outcome", consumed.outcome()));

        AuthorizationGrantWriter.IssuedGrant run = writer.issueRun(command, new AuthorizationGrantWriter.RunGrant(
                "day67-run", TENANT_A, ACTOR_A, "knowledge_qa_stream", "thread-A", true, expires));
        pass("issue-run", "issued".equals(run.outcome()), Map.of(
                "grant_id", run.grantId().toString(), "outcome", run.outcome(), "write_argument", false));
        AuthorizationGrantWriter.IssuedGrant runAgain = writer.issueRun(command, new AuthorizationGrantWriter.RunGrant(
                "day67-run", TENANT_A, ACTOR_A, "knowledge_qa_stream", "thread-A", true, expires));
        pass("issue-run-reused", "reused".equals(runAgain.outcome()) && run.grantId().equals(runAgain.grantId()),
                Map.of("outcome", runAgain.outcome()));
        pass("issue-run-different-thread", sqlStateOf(() -> writer.issueRun(command, new AuthorizationGrantWriter.RunGrant(
                "day67-run", TENANT_A, ACTOR_A, "knowledge_qa_stream", "thread-B", true, expires))).equals("23505"),
                Map.of("sqlstate", "23505"));
        pass("issue-run-different-tenant", sqlStateOf(() -> writer.issueRun(command, new AuthorizationGrantWriter.RunGrant(
                "day67-run", TENANT_B, ACTOR_A, "knowledge_qa_stream", "thread-A", true, expires))).equals("23505"),
                Map.of("sqlstate", "23505"));
        String writeTrue = sqlState(authorizer, """
                INSERT INTO auth_shadow.run_grant (
                    grant_id, request_id, tenant_id, actor_id, action, thread_id,
                    allow_tenant_read, allow_tenant_write, expires_at
                ) VALUES (
                    gen_random_uuid(), 'day67-write-true',
                    'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1',
                    'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11',
                    'knowledge_qa_stream', 'thread-A', true, true,
                    clock_timestamp() + interval '1 minute'
                )
                """);
        pass("run-write-true-rejected", "428C9".equals(writeTrue), Map.of("sqlstate", String.valueOf(writeTrue)));

        UUID rolledRun;
        try (PreparedStatement statement = app.prepareStatement(
                "SELECT run_id FROM auth_shadow.consume_run_grant(?)")) {
            statement.setObject(1, run.grantId());
            try (ResultSet rows = statement.executeQuery()) {
                rows.next();
                rolledRun = rows.getObject(1, UUID.class);
            }
            app.rollback();
        }
        AuthorizationGrantWriter.IssuedGrant runRestored = writer.issueRun(command, new AuthorizationGrantWriter.RunGrant(
                "day67-run", TENANT_A, ACTOR_A, "knowledge_qa_stream", "thread-A", true, expires));
        pass("run-rollback-restores-grant", "reused".equals(runRestored.outcome())
                && run.grantId().equals(runRestored.grantId()), Map.of(
                "outcome", runRestored.outcome(), "rolled_back_run_id", rolledRun.toString()));

        UUID committedRun;
        try (PreparedStatement statement = app.prepareStatement(
                "SELECT run_id FROM auth_shadow.consume_run_grant(?)")) {
            statement.setObject(1, run.grantId());
            try (ResultSet rows = statement.executeQuery()) {
                rows.next();
                committedRun = rows.getObject(1, UUID.class);
            }
            app.commit();
        }
        try (PreparedStatement statement = app.prepareStatement("SELECT thread_id FROM auth_shadow.attach_run(?)")) {
            statement.setObject(1, committedRun);
            try (ResultSet rows = statement.executeQuery()) {
                rows.next();
                pass("run-reattach", "thread-A".equals(rows.getString(1)), Map.of(
                        "run_id", committedRun.toString(), "thread_id", rows.getString(1)));
            }
            app.commit();
        }
        AuthorizationGrantWriter.IssuedGrant runConsumed = writer.issueRun(command, new AuthorizationGrantWriter.RunGrant(
                "day67-run", TENANT_A, ACTOR_A, "knowledge_qa_stream", "thread-A", true, expires));
        pass("run-reissue-consumed", "consumed".equals(runConsumed.outcome())
                && run.grantId().equals(runConsumed.grantId()), Map.of(
                "outcome", runConsumed.outcome(), "run_id", committedRun.toString()));

        app.setAutoCommit(false);
        CountDownLatch started = new CountDownLatch(1);
        AtomicReference<String> concurrentState = new AtomicReference<>("not-started");
        Thread racer = new Thread(() -> {
            try (Connection second = connect(requiredHost(), requiredPort(), required("PGDATABASE"),
                    required("DAY67_APP_USER"), required("DAY67_APP_PASSWORD"))) {
                second.setAutoCommit(false);
                try (PreparedStatement statement = second.prepareStatement("SELECT auth_shadow.consume_grant(?)")) {
                    statement.setObject(1, list.grantId());
                    started.countDown();
                    statement.execute();
                    second.commit();
                    concurrentState.set("consumed");
                } catch (SQLException exception) {
                    second.rollback();
                    concurrentState.set(exception.getSQLState());
                }
            } catch (SQLException exception) {
                started.countDown();
                concurrentState.set(exception.getSQLState());
            }
        });
        try (PreparedStatement statement = app.prepareStatement("SELECT auth_shadow.consume_grant(?)")) {
            statement.setObject(1, list.grantId());
            statement.execute();
        }
        racer.start();
        boolean began = false;
        boolean blocked = false;
        try {
            began = started.await(5, TimeUnit.SECONDS);
            Thread.sleep(400);
            blocked = racer.isAlive();
            app.commit();
            racer.join(15000);
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            app.rollback();
        }
        pass("concurrent-consume", began && blocked && "28000".equals(concurrentState.get()), Map.of(
                "began", began, "blocked", blocked, "second", String.valueOf(concurrentState.get())));
    }

    private void interruptOwnSession(String host, String port, String database, String user, String password) {
        String pidFile = System.getenv("DAY67_PID_FILE");
        if (pidFile == null || pidFile.isBlank()) {
            fail("jdbc-session-interrupt", "pid file was not configured");
            return;
        }
        try (Connection connection = connect(host, port, database, user, password);
                Statement statement = connection.createStatement()) {
            long pid;
            try (ResultSet rows = statement.executeQuery("SELECT pg_backend_pid()")) {
                rows.next();
                pid = rows.getLong(1);
            }
            Files.writeString(Path.of(pidFile), Long.toString(pid));
            statement.execute("SELECT pg_catalog.pg_sleep(30)");
            fail("jdbc-session-interrupt", "sleep completed");
        } catch (Exception exception) {
            String state = exception instanceof SQLException sql ? sql.getSQLState() : exception.getClass().getSimpleName();
            pass("jdbc-session-interrupt", "57P01".equals(state), Map.of("sqlstate", state));
        }
    }

    private void unreachablePort() {
        try (Connection ignored = connect("127.0.0.1", "1", "enterprise", "agent_auth_shadow_authorizer", "unused")) {
            fail("jdbc-unreachable-port", "connection succeeded");
        } catch (SQLException exception) {
            pass("jdbc-unreachable-port", exception.getSQLState() != null, Map.of(
                    "sqlstate", String.valueOf(exception.getSQLState()),
                    "note", "closed local port, not a PostgreSQL outage"));
        }
    }

    private static Connection connect(String host, String port, String database, String user, String password)
            throws SQLException {
        Properties properties = new Properties();
        properties.setProperty("user", user);
        properties.setProperty("password", password);
        properties.setProperty("connectTimeout", "5");
        return DriverManager.getConnection("jdbc:postgresql://" + host + ":" + port + "/" + database, properties);
    }

    private static final class JdbcGrantCommand implements AuthorizationGrantWriter.GrantCommand {
        private final Connection connection;

        private JdbcGrantCommand(Connection connection) {
            this.connection = connection;
        }

        @Override
        public AuthorizationGrantWriter.IssuedGrant one(String sql, List<Object> values) {
            try (PreparedStatement statement = connection.prepareStatement(sql)) {
                for (int index = 0; index < values.size(); index++) {
                    bind(statement, index + 1, values.get(index));
                }
                try (ResultSet rows = statement.executeQuery()) {
                    if (!rows.next()) {
                        throw new SQLException("authorization function returned no row", "02000");
                    }
                    return new AuthorizationGrantWriter.IssuedGrant(
                            rows.getObject(1, UUID.class), rows.getString(2));
                }
            } catch (SQLException exception) {
                throw new IllegalStateException(exception.getSQLState(), exception);
            }
        }

        private static void bind(PreparedStatement statement, int index, Object value) throws SQLException {
            if (value == null) {
                statement.setNull(index, Types.OTHER);
            } else if (value instanceof Instant instant) {
                statement.setObject(index, OffsetDateTime.ofInstant(instant, ZoneOffset.UTC));
            } else {
                statement.setObject(index, value);
            }
        }
    }

    private static Map<String, Object> identity(Connection connection) throws SQLException {
        try (Statement statement = connection.createStatement();
                ResultSet rows = statement.executeQuery("""
                        SELECT current_user, rolsuper, rolbypassrls
                        FROM pg_roles WHERE rolname = current_user
                        """)) {
            rows.next();
            Map<String, Object> values = new LinkedHashMap<>();
            values.put("current_user", rows.getString(1));
            values.put("rolsuper", rows.getBoolean(2));
            values.put("rolbypassrls", rows.getBoolean(3));
            return values;
        }
    }

    private static boolean member(Connection connection, String role, String other) throws SQLException {
        try (PreparedStatement statement = connection.prepareStatement("SELECT pg_has_role(?, ?, 'member')")) {
            statement.setString(1, role);
            statement.setString(2, other);
            try (ResultSet rows = statement.executeQuery()) {
                rows.next();
                return rows.getBoolean(1);
            }
        }
    }

    private static Map<String, Boolean> functionRights(Connection connection) throws SQLException {
        Map<String, Boolean> rights = new LinkedHashMap<>();
        try (Statement statement = connection.createStatement();
                ResultSet rows = statement.executeQuery("""
                        SELECT proname, has_function_privilege(current_user, pg_proc.oid, 'EXECUTE')
                        FROM pg_proc
                        JOIN pg_namespace ON pg_namespace.oid = pg_proc.pronamespace
                        WHERE nspname = 'auth_shadow'
                        """)) {
            while (rows.next()) {
                rights.put(rows.getString(1), rows.getBoolean(2));
            }
        }
        return rights;
    }

    private static String sqlState(Connection connection, String sql) {
        try (Statement statement = connection.createStatement()) {
            statement.execute(sql);
            return null;
        } catch (SQLException exception) {
            return exception.getSQLState();
        }
    }

    private boolean denied(Connection connection, String id, String sql) {
        String state = sqlState(connection, sql);
        return pass(id, "42501".equals(state), Map.of("sqlstate", String.valueOf(state)));
    }

    private static String sqlStateOf(SqlCall call) {
        try {
            call.run();
            return null;
        } catch (IllegalStateException exception) {
            return exception.getMessage();
        } catch (RuntimeException exception) {
            Throwable cause = exception.getCause();
            if (cause instanceof SQLException sql) {
                return sql.getSQLState();
            }
            return exception.getClass().getSimpleName();
        }
    }

    private boolean pass(String id, boolean passed, Map<String, ?> detail) {
        Map<String, Object> item = new LinkedHashMap<>();
        item.put("id", id);
        item.put("passed", passed);
        item.put("detail", detail);
        cases.add(item);
        return passed;
    }

    private void fail(String id, String message) {
        pass(id, false, Map.of("message", message));
    }

    private void emit() {
        StringBuilder json = new StringBuilder();
        json.append("{\"cases\":[");
        for (int index = 0; index < cases.size(); index++) {
            if (index > 0) {
                json.append(',');
            }
            json.append(toJson(cases.get(index)));
        }
        json.append("]}");
        System.out.println(json);
    }

    private static String toJson(Object value) {
        if (value == null) {
            return "null";
        }
        if (value instanceof Number || value instanceof Boolean) {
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
        String text = String.valueOf(value);
        return "\"" + text.replace("\\", "\\\\").replace("\"", "\\\"") + "\"";
    }

    private static String required(String name) {
        String value = System.getenv(name);
        if (value == null || value.isBlank()) {
            throw new IllegalStateException("missing environment");
        }
        return value;
    }

    private static String requiredHost() {
        return env("PGHOST", "127.0.0.1");
    }

    private static String requiredPort() {
        return env("PGPORT", "5432");
    }

    private static String env(String name, String fallback) {
        String value = System.getenv(name);
        return value == null || value.isBlank() ? fallback : value;
    }

    private static String safe(String message) {
        return message == null ? "" : message.replaceAll("(?i)password\\S*", "password");
    }

    @FunctionalInterface
    private interface SqlCall {
        void run();
    }
}
