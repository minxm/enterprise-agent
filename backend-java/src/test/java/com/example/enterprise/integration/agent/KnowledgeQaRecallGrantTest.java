package com.example.enterprise.integration.agent;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyBoolean;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import com.example.enterprise.config.MemoryAuthorizationMode;
import com.example.enterprise.internal.KnowledgeQaTicketStore;
import com.example.enterprise.internal.KnowledgeQaTicketStore.Claim;
import com.example.enterprise.internal.KnowledgeQaTicketStores;
import com.example.enterprise.internal.MemoryTicketCommands;
import com.example.enterprise.internal.auth.AuthorizationGrantException;
import com.example.enterprise.internal.auth.AuthorizationGrantWriter;
import com.example.enterprise.internal.auth.AuthorizationGrantWriter.IssuedGrant;
import com.example.enterprise.internal.auth.AuthorizationGrantWriter.MemoryGrant;
import java.time.Clock;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;

class KnowledgeQaRecallGrantTest {

    private static final UUID TENANT = UUID.fromString("00000000-0000-4000-8000-0000000000e1");
    private static final UUID OTHER_TENANT = UUID.fromString("00000000-0000-4000-8000-0000000000e2");
    private static final UUID ACTOR = UUID.fromString("00000000-0000-4000-8000-0000000000a1");
    private static final UUID OTHER_ACTOR = UUID.fromString("00000000-0000-4000-8000-0000000000a2");
    private static final UUID CONVERSATION = UUID.fromString("00000000-0000-4000-8000-0000000000c1");

    @Test
    void legacyStreamDoesNotIssueADatabaseGrant() {
        AuthorizationGrantWriter writer = mock(AuthorizationGrantWriter.class);
        MemoryTicketCommands commands = new MemoryTicketCommands(Clock.systemUTC());
        KnowledgeQaTicketStore tickets = KnowledgeQaTicketStores.memory(commands, Clock.systemUTC());
        String ticket = KnowledgeQaRecallGrant.issueTicket(
                tickets, writer, MemoryAuthorizationMode.LEGACY,
                TENANT, ACTOR, CONVERSATION, false, "day92-legacy");
        Claim claim = tickets.consume(ticket).orElseThrow();
        assertThat(claim.memoryGrantId()).isNull();
        assertThat(claim.action()).isEqualTo(KnowledgeQaTicketStore.ACTION_STREAM);
        assertThat(commands.size()).isZero();
        verify(writer, never()).issueMemory(any());
    }

    @Test
    void userAndTenantReadUseTheExistingReadActions() {
        assertIssued(false, "memory_list_user", "user", false);
        assertIssued(true, "memory_list_visible", null, true);
    }

    @Test
    void grantUsesTheCallerIdentityAndCannotBorrowAnotherActor() {
        Issued captured = issue(TENANT, ACTOR, false);
        Issued other = issue(OTHER_TENANT, OTHER_ACTOR, true);
        assertThat(captured.grant.tenantId()).isEqualTo(TENANT);
        assertThat(captured.grant.actorId()).isEqualTo(ACTOR);
        assertThat(other.grant.tenantId()).isEqualTo(OTHER_TENANT);
        assertThat(other.grant.actorId()).isEqualTo(OTHER_ACTOR);
        assertThat(captured.claim.tenantId()).isEqualTo(TENANT);
        assertThat(captured.claim.actorId()).isEqualTo(ACTOR);
        assertThat(captured.claim.conversationId()).isEqualTo(CONVERSATION);
        assertThat(captured.claim.callerProof()).isNotEqualTo(other.claim.callerProof());
        assertThat(captured.grant.allowTenantWrite()).isFalse();
        assertThat(captured.grant.memoryId()).isNull();
        assertThat(captured.grant.expectedVersion()).isNull();
    }

    @Test
    void issueFailureDoesNotWriteATicket() {
        AuthorizationGrantWriter writer = mock(AuthorizationGrantWriter.class);
        when(writer.issueMemory(any())).thenThrow(new AuthorizationGrantException("28000", null));
        MemoryTicketCommands commands = new MemoryTicketCommands(Clock.systemUTC());
        KnowledgeQaTicketStore tickets = KnowledgeQaTicketStores.memory(commands, Clock.systemUTC());
        assertThatThrownBy(() -> KnowledgeQaRecallGrant.issueTicket(
                tickets, writer, MemoryAuthorizationMode.GRANT,
                TENANT, ACTOR, CONVERSATION, false, "day92-denied"))
                .isInstanceOf(AgentServiceException.class);
        assertThat(commands.size()).isZero();
    }

    @Test
    void ticketWriteFailureRevokesTheUnconsumedGrant() {
        UUID grantId = UUID.fromString("00000000-0000-4000-8000-0000000000d1");
        AuthorizationGrantWriter writer = mock(AuthorizationGrantWriter.class);
        when(writer.issueMemory(any())).thenReturn(new IssuedGrant(grantId, "issued"));
        KnowledgeQaTicketStore tickets = mock(KnowledgeQaTicketStore.class);
        when(tickets.issueRecall(any(), any(), any(), anyBoolean(), any(), any(), any(), any(), any()))
                .thenThrow(new IllegalStateException("ticket store unavailable"));
        assertThatThrownBy(() -> KnowledgeQaRecallGrant.issueTicket(
                tickets, writer, MemoryAuthorizationMode.GRANT,
                TENANT, ACTOR, CONVERSATION, false, "day92-revoke"))
                .isInstanceOf(IllegalStateException.class);
        verify(writer).revokeUnconsumed(grantId);
    }

    @Test
    void missingWriterDoesNotFallBack() {
        KnowledgeQaTicketStore tickets = KnowledgeQaTicketStores.memory();
        assertThatThrownBy(() -> KnowledgeQaRecallGrant.issueTicket(
                tickets, null, MemoryAuthorizationMode.GRANT,
                TENANT, ACTOR, CONVERSATION, false, "day92-missing"))
                .isInstanceOf(IllegalStateException.class)
                .hasMessageContaining("不能回退旧授权");
    }

    @Test
    void writeActionAndMismatchedReadFlagAreRejected() {
        KnowledgeQaTicketStore tickets = KnowledgeQaTicketStores.memory();
        String proof = "c".repeat(43);
        assertThatThrownBy(() -> tickets.issueRecall(
                TENANT, ACTOR, CONVERSATION, false, UUID.randomUUID(),
                "memory_update", "user", proof, "day92-write"))
                .isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> tickets.issueRecall(
                TENANT, ACTOR, CONVERSATION, false, UUID.randomUUID(),
                "memory_list_visible", null, proof, "day92-mismatch"))
                .isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> tickets.issueRecall(
                TENANT, ACTOR, CONVERSATION, true, UUID.randomUUID(),
                "memory_list_user", "user", proof, "day92-user-mismatch"))
                .isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void v1HistoryTicketStaysFreeOfMemoryMaterial() {
        KnowledgeQaTicketStore tickets = KnowledgeQaTicketStores.memory();
        String ticket = tickets.issue(
                TENANT, ACTOR, CONVERSATION, KnowledgeQaTicketStore.ACTION_HISTORY, false);
        Claim claim = tickets.consume(ticket).orElseThrow();
        assertThat(claim.memoryGrantId()).isNull();
        assertThat(claim.callerProof()).isNull();
        assertThat(tickets.consume(ticket)).isEmpty();
    }

    private static void assertIssued(boolean allowTenantRead, String action, String scope, boolean read) {
        Issued issued = issue(TENANT, ACTOR, allowTenantRead);
        assertThat(issued.grant.action()).isEqualTo(action);
        assertThat(issued.grant.scope()).isEqualTo(scope);
        assertThat(issued.grant.allowTenantRead()).isEqualTo(read);
        assertThat(issued.grant.allowTenantWrite()).isFalse();
        assertThat(issued.claim.memoryAction()).isEqualTo(action);
        assertThat(issued.claim.memoryScope()).isEqualTo(scope);
        assertThat(issued.claim.allowTenantRead()).isEqualTo(allowTenantRead);
        assertThat(issued.claim.requestId()).isEqualTo("day92-" + allowTenantRead);
    }

    private static Issued issue(UUID tenantId, UUID actorId, boolean allowTenantRead) {
        UUID grantId = UUID.randomUUID();
        AuthorizationGrantWriter writer = mock(AuthorizationGrantWriter.class);
        when(writer.issueMemory(any())).thenReturn(new IssuedGrant(grantId, "issued"));
        KnowledgeQaTicketStore tickets = KnowledgeQaTicketStores.memory();
        String ticket = KnowledgeQaRecallGrant.issueTicket(
                tickets, writer, MemoryAuthorizationMode.GRANT,
                tenantId, actorId, CONVERSATION, allowTenantRead, "day92-" + allowTenantRead);
        ArgumentCaptor<MemoryGrant> grant = ArgumentCaptor.forClass(MemoryGrant.class);
        verify(writer).issueMemory(grant.capture());
        verify(writer, never()).revokeUnconsumed(any());
        return new Issued(grant.getValue(), tickets.consume(ticket).orElseThrow());
    }

    private record Issued(MemoryGrant grant, Claim claim) {
    }
}
