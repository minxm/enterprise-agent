package com.example.enterprise.integration.agent;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import com.example.enterprise.internal.MemoryTicketStore;
import com.example.enterprise.internal.MemoryTicketStore.BoundRedeem;
import com.example.enterprise.internal.auth.AuthorizationGrantWriter;
import com.example.enterprise.internal.auth.AuthorizationGrantWriter.IssuedGrant;
import com.example.enterprise.internal.auth.AuthorizationGrantWriter.MemoryGrant;
import java.time.Instant;
import java.util.Optional;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.http.HttpStatus;

class MemoryGrantIssuerTest {

    private static final UUID TENANT = UUID.fromString("00000000-0000-4000-8000-0000000000e1");
    private static final UUID ACTOR = UUID.fromString("00000000-0000-4000-8000-0000000000a1");

    @Test
    void grantLifetimeMatchesTheTicketAndTerminalOutcomesDoNotBind() {
        for (String outcome : new String[] {"consumed", "revoked", "terminated"}) {
            AuthorizationGrantWriter writer = mock(AuthorizationGrantWriter.class);
            MemoryTicketStore tickets = mock(MemoryTicketStore.class);
            when(tickets.storedProof(any())).thenReturn(Optional.empty());
            when(writer.issueMemory(any())).thenReturn(new IssuedGrant(UUID.randomUUID(), outcome));
            HttpStatus expected = "consumed".equals(outcome) ? HttpStatus.CONFLICT : HttpStatus.FORBIDDEN;
            String message = "consumed".equals(outcome) ? "请求已完成" : "授权已结束";
            assertThatThrownBy(() -> open(writer, tickets))
                    .isInstanceOf(AgentServiceException.class)
                    .hasMessage(message)
                    .extracting(error -> ((AgentServiceException) error).getStatus())
                    .isEqualTo(expected);
            ArgumentCaptor<MemoryGrant> grant = ArgumentCaptor.forClass(MemoryGrant.class);
            verify(writer).issueMemory(grant.capture());
            Instant expiresAt = grant.getValue().expiresAt();
            assertThat(expiresAt).isAfter(Instant.now().plusSeconds(179));
            assertThat(expiresAt).isBefore(Instant.now().plusSeconds(181));
            verify(tickets, never()).bind(any(), any(), any(), any());
        }
    }

    @Test
    void issueFailureDoesNotBindATicket() {
        AuthorizationGrantWriter writer = mock(AuthorizationGrantWriter.class);
        MemoryTicketStore tickets = mock(MemoryTicketStore.class);
        when(tickets.storedProof(any())).thenReturn(Optional.empty());
        when(writer.issueMemory(any())).thenThrow(new com.example.enterprise.internal.auth.AuthorizationGrantException("28000", null));
        assertThatThrownBy(() -> open(writer, tickets)).isInstanceOf(AgentServiceException.class);
        verify(tickets, never()).bind(any(), any(), any(), any());
    }

    @Test
    void sameRequestCanBindAReplacementAfterTheFirstTicketIsRedeemed() {
        MemoryTicketStore tickets = com.example.enterprise.internal.MemoryTicketStores.memory();
        UUID grantId = UUID.fromString("00000000-0000-4000-8000-0000000000c5");
        AuthorizationGrantWriter writer = mock(AuthorizationGrantWriter.class);
        when(writer.issueMemory(any())).thenReturn(new IssuedGrant(grantId, "issued"));
        String first = open(writer, tickets);
        BoundRedeem redeemed = tickets.redeemBound(first);
        assertThat(redeemed.kind()).isEqualTo(BoundRedeem.Kind.READY);
        when(writer.issueMemory(any())).thenReturn(new IssuedGrant(grantId, "reused"));
        String second = open(writer, tickets);
        BoundRedeem again = tickets.redeemBound(second);
        assertThat(second).isNotEqualTo(first);
        assertThat(tickets.redeemBound(first).kind()).isEqualTo(BoundRedeem.Kind.MISSING);
        assertThat(again.kind()).isEqualTo(BoundRedeem.Kind.READY);
        assertThat(again.value().grantId()).isEqualTo(grantId);
        assertThat(again.value().callerProof()).isEqualTo(redeemed.value().callerProof());
    }

    private static String open(AuthorizationGrantWriter writer, MemoryTicketStore tickets) {
        return MemoryGrantIssuer.open(
                writer, tickets, "day84-request", TENANT, ACTOR, MemoryTicketStore.ACTION_CREATE_USER,
                "user", false, false, null, null);
    }
}
