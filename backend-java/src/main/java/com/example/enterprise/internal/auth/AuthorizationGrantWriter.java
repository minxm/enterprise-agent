package com.example.enterprise.internal.auth;

import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.sql.Types;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.Arrays;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import javax.sql.DataSource;

/**
 * Issues one database authorization grant through the authorizer function.
 *
 * Spring registers this type only from AuthorizationDataSourceConfig, and only
 * when the authorization pool is configured. It is not a component scanned into
 * the business context. MemoryAgentClient calls it only in grant mode.
 * The DataSource
 * path never accepts caller SQL, never reads the grant tables, and never calls
 * consume or attach. Python never receives the authorizer password.
 */
public final class AuthorizationGrantWriter {

    static final Set<String> MEMORY_ACTIONS = Set.of(
            "memory_create_user",
            "memory_create_tenant",
            "memory_candidate_create_user",
            "memory_candidate_create_tenant",
            "memory_confirm_user",
            "memory_confirm_tenant",
            "memory_list_user",
            "memory_list_tenant",
            "memory_list_visible",
            "memory_get",
            "memory_update",
            "memory_archive",
            "memory_delete");
    static final Set<String> RUN_ACTIONS = Set.of("knowledge_qa_stream", "knowledge_qa_history");
    public static final UUID MAINTENANCE_ACTOR = UUID.fromString("ffffffff-ffff-4fff-8fff-ffffffffff01");
    public static final int EXPIRE_BATCH_LIMIT = 100;

    private final String schema;
    private final DataSource dataSource;

    public AuthorizationGrantWriter(String schema) {
        this(schema, null);
    }

    public AuthorizationGrantWriter(String schema, DataSource dataSource) {
        if (schema == null || !schema.matches("[a-z][a-z0-9_]{0,62}")) {
            throw new IllegalArgumentException("authorization schema name is invalid");
        }
        this.schema = schema;
        this.dataSource = dataSource;
    }

    public IssuedGrant issueMemory(MemoryGrant grant) {
        requireDataSource();
        return execute(connection -> issueMemory(statementCommand(connection), grant));
    }

    public IssuedGrant issueRun(RunGrant grant) {
        requireDataSource();
        return execute(connection -> issueRun(statementCommand(connection), grant));
    }

    public boolean revokeUnconsumed(UUID grantId) {
        requireDataSource();
        if (grantId == null) {
            throw new IllegalArgumentException("grant id is required");
        }
        try (Connection connection = dataSource.getConnection()) {
            connection.setAutoCommit(true);
            assertAuthorizer(connection);
            try (PreparedStatement statement = connection.prepareStatement(
                    "select " + schema + ".revoke_unconsumed_grant(?)")) {
                statement.setQueryTimeout(5);
                statement.setObject(1, grantId);
                try (ResultSet rows = statement.executeQuery()) {
                    if (!rows.next()) {
                        throw new SQLException("authorization function returned no row", "02000");
                    }
                    return rows.getBoolean(1);
                }
            }
        } catch (AuthorizationGrantException exception) {
            throw exception;
        } catch (SQLException exception) {
            throw new AuthorizationGrantException(exception.getSQLState(), exception);
        }
    }

    public IssuedGrant issueExpire(ExpireGrant grant) {
        requireDataSource();
        return execute(connection -> issueExpire(statementCommand(connection), grant));
    }

    public IssuedGrant issueMemory(GrantCommand command, MemoryGrant grant) {
        validateMemory(grant);
        UUID grantId = UUID.randomUUID();
        String sql = "select grant_id, outcome from " + schema + ".issue_memory_grant("
                + "?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)";
        return command.one(sql, Arrays.asList(
                grantId,
                grant.requestId(),
                grant.tenantId(),
                grant.actorId(),
                grant.action(),
                "memory",
                grant.resourceId(),
                grant.scope(),
                grant.allowTenantRead(),
                grant.allowTenantWrite(),
                grant.threadId(),
                grant.memoryId(),
                grant.expectedVersion(),
                grant.expiresAt(),
                grant.callerProof()));
    }

    public IssuedGrant issueRun(GrantCommand command, RunGrant grant) {
        validateRun(grant);
        UUID grantId = UUID.randomUUID();
        String sql = "select grant_id, outcome from " + schema + ".issue_run_grant(?, ?, ?, ?, ?, ?, ?, ?)";
        return command.one(sql, Arrays.asList(
                grantId,
                grant.requestId(),
                grant.tenantId(),
                grant.actorId(),
                grant.action(),
                grant.threadId(),
                grant.allowTenantRead(),
                grant.expiresAt()));
    }

    public IssuedGrant issueExpire(GrantCommand command, ExpireGrant grant) {
        validateExpire(grant);
        UUID grantId = UUID.randomUUID();
        String sql = "select grant_id, outcome from " + schema + ".issue_expire_grant(?, ?, ?, ?, ?, ?)";
        return command.one(sql, Arrays.asList(
                grantId,
                grant.requestId(),
                grant.tenantId(),
                grant.actorId(),
                grant.batchLimit(),
                grant.expiresAt()));
    }

    public static void validateMemory(MemoryGrant grant) {
        if (grant == null || !validRequest(grant.requestId()) || grant.tenantId() == null || grant.actorId() == null
                || !MEMORY_ACTIONS.contains(grant.action()) || grant.expiresAt() == null
                || !validProof(grant.callerProof())) {
            throw new IllegalArgumentException("memory grant is incomplete");
        }
        boolean userScope = "user".equals(grant.scope());
        boolean tenantScope = "tenant".equals(grant.scope());
        boolean noScope = grant.scope() == null;
        boolean noMemory = grant.memoryId() == null;
        boolean noVersion = grant.expectedVersion() == null;
        boolean versionOk = grant.expectedVersion() != null && grant.expectedVersion() >= 1;
        boolean valid = switch (grant.action()) {
            case "memory_create_user", "memory_candidate_create_user", "memory_list_user" ->
                    userScope && !grant.allowTenantRead() && !grant.allowTenantWrite() && noMemory && noVersion;
            case "memory_create_tenant", "memory_candidate_create_tenant" ->
                    tenantScope && grant.allowTenantWrite() && noMemory && noVersion;
            case "memory_confirm_user" ->
                    userScope && !grant.allowTenantRead() && !grant.allowTenantWrite()
                            && grant.memoryId() != null && versionOk;
            case "memory_confirm_tenant" ->
                    tenantScope && grant.allowTenantWrite() && grant.memoryId() != null && versionOk;
            case "memory_list_tenant" ->
                    tenantScope && grant.allowTenantRead() && !grant.allowTenantWrite() && noMemory && noVersion;
            case "memory_list_visible" ->
                    noScope && grant.allowTenantRead() && !grant.allowTenantWrite() && noMemory && noVersion;
            case "memory_get" -> noScope && grant.memoryId() != null && !grant.allowTenantWrite() && noVersion;
            case "memory_update", "memory_archive", "memory_delete" -> noScope && grant.memoryId() != null && versionOk;
            default -> false;
        };
        if (!valid || (grant.scope() != null && !userScope && !tenantScope)) {
            throw new IllegalArgumentException("memory grant is incomplete");
        }
    }

    public static void validateExpire(ExpireGrant grant) {
        if (grant == null || !validRequest(grant.requestId()) || grant.tenantId() == null
                || !MAINTENANCE_ACTOR.equals(grant.actorId())
                || grant.batchLimit() < 1 || grant.batchLimit() > EXPIRE_BATCH_LIMIT
                || grant.expiresAt() == null) {
            throw new IllegalArgumentException("expire grant is incomplete");
        }
    }

    public static void validateRun(RunGrant grant) {
        if (grant == null || !validRequest(grant.requestId()) || grant.tenantId() == null || grant.actorId() == null
                || !RUN_ACTIONS.contains(grant.action()) || grant.threadId() == null || grant.threadId().isBlank()
                || grant.expiresAt() == null) {
            throw new IllegalArgumentException("run grant is incomplete");
        }
    }

    private static boolean validRequest(String requestId) {
        return requestId != null && requestId.matches("[A-Za-z0-9_.:-]{1,128}");
    }

    static boolean validProof(String proof) {
        return proof != null && proof.matches("[A-Za-z0-9_-]{43,128}");
    }

    @FunctionalInterface
    public interface GrantCommand {
        IssuedGrant one(String sql, List<Object> values);
    }

    public record MemoryGrant(
            String requestId,
            UUID tenantId,
            UUID actorId,
            String action,
            UUID resourceId,
            String scope,
            boolean allowTenantRead,
            boolean allowTenantWrite,
            String threadId,
            UUID memoryId,
            Integer expectedVersion,
            Instant expiresAt,
            String callerProof) {
    }

    public record RunGrant(
            String requestId,
            UUID tenantId,
            UUID actorId,
            String action,
            String threadId,
            boolean allowTenantRead,
            Instant expiresAt) {
    }

    public record IssuedGrant(UUID grantId, String outcome) {
    }

    public record ExpireGrant(
            String requestId,
            UUID tenantId,
            UUID actorId,
            int batchLimit,
            Instant expiresAt) {
    }

    private void requireDataSource() {
        if (dataSource == null) {
            throw new IllegalStateException("authorization datasource is not configured");
        }
    }

    private IssuedGrant execute(ConnectionWork work) {
        try (Connection connection = dataSource.getConnection()) {
            connection.setAutoCommit(true);
            assertAuthorizer(connection);
            return work.run(connection);
        } catch (AuthorizationGrantException exception) {
            throw exception;
        } catch (SQLException exception) {
            throw new AuthorizationGrantException(exception.getSQLState(), exception);
        }
    }

    private static void assertAuthorizer(Connection connection) throws SQLException {
        try (Statement statement = connection.createStatement();
                ResultSet rows = statement.executeQuery("""
                        select current_user, rolsuper
                        from pg_roles
                        where rolname = current_user
                        """)) {
            if (!rows.next()) {
                throw new SQLException("authorizer identity missing", "28000");
            }
            String user = rows.getString(1);
            if (rows.getBoolean(2) || "postgres".equals(user) || "business_app".equals(user) || "agent_app".equals(user)) {
                throw new SQLException("authorization connection identity is not allowed", "28000");
            }
        }
    }

    private static GrantCommand statementCommand(Connection connection) {
        return (sql, values) -> {
            try (PreparedStatement statement = connection.prepareStatement(sql)) {
                statement.setQueryTimeout(5);
                for (int index = 0; index < values.size(); index++) {
                    bind(statement, index + 1, values.get(index));
                }
                try (ResultSet rows = statement.executeQuery()) {
                    if (!rows.next()) {
                        throw new SQLException("authorization function returned no row", "02000");
                    }
                    String outcome = rows.getString(2);
                    if (!"issued".equals(outcome) && !"reused".equals(outcome) && !"consumed".equals(outcome)
                            && !"revoked".equals(outcome) && !"terminated".equals(outcome)) {
                        throw new SQLException("authorization outcome is unknown", "02000");
                    }
                    return new IssuedGrant(rows.getObject(1, UUID.class), outcome);
                }
            } catch (AuthorizationGrantException exception) {
                throw exception;
            } catch (SQLException exception) {
                throw new AuthorizationGrantException(exception.getSQLState(), exception);
            }
        };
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

    @FunctionalInterface
    private interface ConnectionWork {
        IssuedGrant run(Connection connection) throws SQLException;
    }
}
