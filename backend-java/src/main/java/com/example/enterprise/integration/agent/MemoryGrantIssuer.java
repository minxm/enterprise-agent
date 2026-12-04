package com.example.enterprise.integration.agent;

import com.example.enterprise.internal.ActorTicketException;
import com.example.enterprise.internal.MemoryTicketStore;
import com.example.enterprise.internal.MemoryTicketStore.Claim;
import com.example.enterprise.internal.auth.AuthorizationGrantException;
import com.example.enterprise.internal.auth.AuthorizationGrantWriter;
import com.example.enterprise.internal.auth.AuthorizationGrantWriter.IssuedGrant;
import com.example.enterprise.internal.auth.AuthorizationGrantWriter.MemoryGrant;
import java.security.SecureRandom;
import java.time.Instant;
import java.util.Base64;
import java.util.UUID;
import org.springframework.http.HttpStatus;

/**
 * Issues a database grant before any Redis ticket.
 *
 * The claim is the one the caller already took from AuthenticatedUser.
 * A failed grant call does not write a ticket. consumed, revoked, and
 * terminated keep the original request id and do not ask Python to write.
 */
public final class MemoryGrantIssuer {

    private static final SecureRandom RANDOM = new SecureRandom();
    private static final int PROOF_BYTES = 32;

    private MemoryGrantIssuer() {
    }

    public record DatabaseGrant(UUID grantId, String proof) {
    }

    /**
     * Issues a database grant and returns its proof. The caller stores the
     * proof inside a one-time ticket. This method does not write Redis.
     */
    public static DatabaseGrant issueDatabase(
            AuthorizationGrantWriter writer,
            String requestId,
            UUID tenantId,
            UUID actorId,
            String action,
            String scope,
            boolean allowTenantRead,
            boolean allowTenantWrite,
            UUID memoryId,
            Integer expectedVersion) {
        String proof = newProof();
        Instant expiresAt = Instant.now().plus(MemoryTicketStore.TTL);
        IssuedGrant issued;
        try {
            issued = writer.issueMemory(new MemoryGrant(
                    requestId,
                    tenantId,
                    actorId,
                    action,
                    null,
                    scope,
                    allowTenantRead,
                    allowTenantWrite,
                    null,
                    memoryId,
                    expectedVersion,
                    expiresAt,
                    proof));
        } catch (AuthorizationGrantException exception) {
            if ("23505".equals(exception.sqlState())) {
                throw new AgentServiceException(HttpStatus.CONFLICT, "授权声明冲突");
            }
            if ("22023".equals(exception.sqlState())) {
                throw new AgentServiceException(HttpStatus.BAD_REQUEST, "请求参数不合法");
            }
            throw new AgentServiceException(HttpStatus.SERVICE_UNAVAILABLE, "授权结果未知");
        }
        if ("consumed".equals(issued.outcome())) {
            throw new AgentServiceException(HttpStatus.CONFLICT, "请求已完成");
        }
        if ("revoked".equals(issued.outcome()) || "terminated".equals(issued.outcome())) {
            throw new AgentServiceException(HttpStatus.FORBIDDEN, "授权已结束");
        }
        if (!"issued".equals(issued.outcome()) && !"reused".equals(issued.outcome())) {
            throw new AgentServiceException(HttpStatus.SERVICE_UNAVAILABLE, "授权结果未知");
        }
        return new DatabaseGrant(issued.grantId(), proof);
    }

    public static String open(
            AuthorizationGrantWriter writer,
            MemoryTicketStore tickets,
            String requestId,
            UUID tenantId,
            UUID actorId,
            String action,
            String scope,
            boolean allowTenantRead,
            boolean allowTenantWrite,
            UUID memoryId,
            Integer expectedVersion) {
        String proof = tickets.storedProof(requestId).orElseGet(MemoryGrantIssuer::newProof);
        // Day72 allows at most 3 minutes. The ticket uses that same window, so a
        // redeem inside the ticket lifetime can still consume the grant.
        Instant expiresAt = Instant.now().plus(MemoryTicketStore.TTL);
        IssuedGrant issued;
        try {
            issued = writer.issueMemory(new MemoryGrant(
                    requestId,
                    tenantId,
                    actorId,
                    action,
                    null,
                    scope,
                    allowTenantRead,
                    allowTenantWrite,
                    null,
                    memoryId,
                    expectedVersion,
                    expiresAt,
                    proof));
        } catch (AuthorizationGrantException exception) {
            if ("23505".equals(exception.sqlState())) {
                throw new AgentServiceException(HttpStatus.CONFLICT, "授权声明冲突");
            }
            if ("22023".equals(exception.sqlState())) {
                throw new AgentServiceException(HttpStatus.BAD_REQUEST, "请求参数不合法");
            }
            throw new AgentServiceException(HttpStatus.SERVICE_UNAVAILABLE, "授权结果未知");
        }
        if ("consumed".equals(issued.outcome())) {
            forgetQuietly(tickets, requestId);
            throw new AgentServiceException(HttpStatus.CONFLICT, "请求已完成");
        }
        if ("revoked".equals(issued.outcome()) || "terminated".equals(issued.outcome())) {
            forgetQuietly(tickets, requestId);
            throw new AgentServiceException(HttpStatus.FORBIDDEN, "授权已结束");
        }
        if (!"issued".equals(issued.outcome()) && !"reused".equals(issued.outcome())) {
            throw new AgentServiceException(HttpStatus.SERVICE_UNAVAILABLE, "授权结果未知");
        }
        Claim claim = new Claim(
                tenantId, actorId, action, scope, allowTenantRead, allowTenantWrite,
                memoryId, expectedVersion, expiresAt);
        try {
            return tickets.bind(claim, requestId, issued.grantId(), proof);
        } catch (ActorTicketException exception) {
            if ("issued".equals(issued.outcome())) {
                try {
                    writer.revokeUnconsumed(issued.grantId());
                } catch (RuntimeException ignored) {
                    throw new AgentServiceException(HttpStatus.SERVICE_UNAVAILABLE, "授权结果未知");
                }
            }
            throw new AgentServiceException(HttpStatus.SERVICE_UNAVAILABLE, "身份票据暂不可用");
        }
    }

    private static void forgetQuietly(MemoryTicketStore tickets, String requestId) {
        try {
            tickets.forgetIssuer(requestId);
        } catch (RuntimeException ignored) {
            // The ledger outcome is already terminal. The ticket is not issued.
        }
    }

    private static String newProof() {
        byte[] bytes = new byte[PROOF_BYTES];
        RANDOM.nextBytes(bytes);
        return Base64.getUrlEncoder().withoutPadding().encodeToString(bytes);
    }
}
