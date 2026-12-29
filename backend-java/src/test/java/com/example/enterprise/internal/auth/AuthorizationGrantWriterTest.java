package com.example.enterprise.internal.auth;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.example.enterprise.internal.auth.AuthorizationGrantWriter.IssuedGrant;
import com.example.enterprise.internal.auth.AuthorizationGrantWriter.MemoryGrant;
import com.example.enterprise.internal.auth.AuthorizationGrantWriter.RunGrant;
import java.time.Instant;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.springframework.stereotype.Component;

class AuthorizationGrantWriterTest {

    private static final UUID TENANT = UUID.fromString("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1");
    private static final UUID ACTOR = UUID.fromString("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11");
    private static final UUID MEMORY = UUID.fromString("cccccccc-cccc-4ccc-8ccc-cccccccccc01");
    private static final Instant EXPIRES = Instant.parse("2026-11-26T02:00:00Z");
    private static final String PROOF = "a".repeat(43);

    @Test
    void isNotASpringComponent() {
        assertEquals(0, AuthorizationGrantWriter.class.getAnnotationsByType(Component.class).length);
    }

    @Test
    void memoryIssueCallsTheAuthorizerFunctionAndKeepsTheReturnedGrant() {
        AuthorizationGrantWriter writer = new AuthorizationGrantWriter("auth");
        UUID[] seen = new UUID[1];
        IssuedGrant issued = writer.issueMemory(
                (sql, values) -> {
                    assertTrue(sql.startsWith("select grant_id, outcome from auth.issue_memory_grant("));
                    assertFalse(sql.contains("agent_app"));
                    assertFalse(sql.contains(PROOF));
                    assertEquals(15, values.size());
                    assertEquals(PROOF, values.get(14));
                    seen[0] = (UUID) values.get(0);
                    return new IssuedGrant(seen[0], "issued");
                },
                new MemoryGrant("req-1", TENANT, ACTOR, "memory_create_user", null, "user", false, false, null, null, null, EXPIRES, PROOF));

        assertEquals(seen[0], issued.grantId());
        assertEquals("issued", issued.outcome());
    }

    @Test
    void consumedOutcomeDoesNotAllocateAReplacementInsideTheWriter() {
        AuthorizationGrantWriter writer = new AuthorizationGrantWriter("auth_shadow");
        UUID existing = UUID.fromString("11111111-1111-4111-8111-111111111111");
        IssuedGrant issued = writer.issueRun(
                (sql, values) -> {
                    assertTrue(sql.contains("auth_shadow.issue_run_grant("));
                    assertEquals(8, values.size());
                    return new IssuedGrant(existing, "consumed");
                },
                new RunGrant("req-run", TENANT, ACTOR, "knowledge_qa_stream", "thread-A", true, EXPIRES));

        assertEquals(existing, issued.grantId());
        assertEquals("consumed", issued.outcome());
    }

    @Test
    void rejectsMemoryClaimsThatWouldWidenAccess() {
        assertThrows(IllegalArgumentException.class, () -> AuthorizationGrantWriter.validateMemory(
                new MemoryGrant("req-1", TENANT, ACTOR, "memory_list_user", null, "user", true, true, null, null, null, EXPIRES, PROOF)));
        assertThrows(IllegalArgumentException.class, () -> AuthorizationGrantWriter.validateMemory(
                new MemoryGrant("req-1", TENANT, ACTOR, "memory_create_tenant", null, "tenant", true, false, null, null, null, EXPIRES, PROOF)));
        assertThrows(IllegalArgumentException.class, () -> AuthorizationGrantWriter.validateMemory(
                new MemoryGrant("req-1", TENANT, ACTOR, "memory_create_user", null, "user", false, false, null, null, null, EXPIRES, "short")));
        AuthorizationGrantWriter.validateMemory(
                new MemoryGrant("req-1", TENANT, ACTOR, "memory_candidate_create_user", null, "user", false, false, null, null, null, EXPIRES, PROOF));
        AuthorizationGrantWriter.validateMemory(
                new MemoryGrant("req-1", TENANT, ACTOR, "memory_confirm_user", null, "user", false, false, null, MEMORY, 1, EXPIRES, PROOF));
        assertThrows(IllegalArgumentException.class, () -> AuthorizationGrantWriter.validateMemory(
                new MemoryGrant("req-1", TENANT, ACTOR, "memory_confirm_user", null, "user", false, false, null, null, null, EXPIRES, PROOF)));
        assertThrows(IllegalArgumentException.class, () -> AuthorizationGrantWriter.validateMemory(
                new MemoryGrant("req-1", TENANT, ACTOR, "memory_candidate_create_user", null, "user", false, false, null, MEMORY, 1, EXPIRES, PROOF)));
        assertThrows(IllegalArgumentException.class, () -> AuthorizationGrantWriter.validateRun(
                new RunGrant("req-1", TENANT, ACTOR, "knowledge_qa_stream", "  ", true, EXPIRES)));
    }

    @Test
    void rejectsSchemaNamesThatCouldChangeTheStatement() {
        assertThrows(IllegalArgumentException.class, () -> new AuthorizationGrantWriter("auth;drop"));
    }

    @Test
    void expireGrantRequiresTheMaintenanceActorAndABoundedBatch() {
        AuthorizationGrantWriter.validateExpire(new AuthorizationGrantWriter.ExpireGrant(
                "expire-1", TENANT, AuthorizationGrantWriter.MAINTENANCE_ACTOR, 100, EXPIRES));
        assertThrows(IllegalArgumentException.class, () -> AuthorizationGrantWriter.validateExpire(
                new AuthorizationGrantWriter.ExpireGrant("expire-1", TENANT, ACTOR, 100, EXPIRES)));
        assertThrows(IllegalArgumentException.class, () -> AuthorizationGrantWriter.validateExpire(
                new AuthorizationGrantWriter.ExpireGrant(
                        "expire-1", TENANT, AuthorizationGrantWriter.MAINTENANCE_ACTOR, 101, EXPIRES)));
        assertFalse(java.util.Arrays.stream(RunGrant.class.getRecordComponents())
                .anyMatch(component -> component.getName().toLowerCase().contains("write")));
    }

    @Test
    void datasourcePathDoesNotTurnConnectionFailureIntoIssued() {
        AuthorizationGrantWriter writer = new AuthorizationGrantWriter("auth_shadow", new BrokenDataSource());
        AuthorizationGrantException failure = assertThrows(AuthorizationGrantException.class, () -> writer.issueMemory(
                new MemoryGrant("req-1", TENANT, ACTOR, "memory_list_user", null, "user", false, false, null, null, null, EXPIRES, PROOF)));
        assertEquals("08001", failure.sqlState());
        assertFalse(failure.getMessage().contains("issued"));
    }

    @Test
    void missingDataSourceRefusesToIssue() {
        AuthorizationGrantWriter writer = new AuthorizationGrantWriter("auth_shadow");
        assertThrows(IllegalStateException.class, () -> writer.issueMemory(
                new MemoryGrant("req-1", TENANT, ACTOR, "memory_create_user", null, "user", false, false, null, null, null, EXPIRES, PROOF)));
    }

    private static final class BrokenDataSource implements javax.sql.DataSource {
        @Override
        public java.sql.Connection getConnection() throws java.sql.SQLException {
            throw new java.sql.SQLException("connection refused", "08001");
        }

        @Override
        public java.sql.Connection getConnection(String username, String password) throws java.sql.SQLException {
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
