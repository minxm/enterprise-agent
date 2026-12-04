package com.example.enterprise.integration.agent;

import com.example.enterprise.config.MemoryAuthorizationMode;
import com.example.enterprise.internal.KnowledgeQaTicketStore;
import com.example.enterprise.internal.auth.AuthorizationGrantWriter;
import java.util.UUID;

/**
 * Attaches the smallest existing memory read grant to one QA stream ticket.
 *
 * A caller without tenant-memory permission gets memory_list_user. A caller
 * who already has memory:read_tenant gets memory_list_visible. Neither grant
 * can create or change memory. History reads do not use this class.
 */
public final class KnowledgeQaRecallGrant {

    private KnowledgeQaRecallGrant() {
    }

    public static String memoryAction(boolean allowTenantRead) {
        return allowTenantRead ? "memory_list_visible" : "memory_list_user";
    }

    public static String memoryScope(boolean allowTenantRead) {
        return allowTenantRead ? null : "user";
    }

    public static String issueTicket(
            KnowledgeQaTicketStore tickets,
            AuthorizationGrantWriter writer,
            MemoryAuthorizationMode mode,
            UUID tenantId,
            UUID actorId,
            UUID conversationId,
            boolean allowTenantRead,
            String requestId) {
        if (mode != MemoryAuthorizationMode.GRANT) {
            return tickets.issue(
                    tenantId,
                    actorId,
                    conversationId,
                    KnowledgeQaTicketStore.ACTION_STREAM,
                    allowTenantRead);
        }
        if (writer == null || requestId == null || requestId.isBlank()) {
            throw new IllegalStateException("grant 模式缺少授权签发器，不能回退旧授权");
        }
        String action = memoryAction(allowTenantRead);
        String scope = memoryScope(allowTenantRead);
        MemoryGrantIssuer.DatabaseGrant grant = MemoryGrantIssuer.issueDatabase(
                writer,
                requestId,
                tenantId,
                actorId,
                action,
                scope,
                allowTenantRead,
                false,
                null,
                null);
        try {
            return tickets.issueRecall(
                    tenantId,
                    actorId,
                    conversationId,
                    allowTenantRead,
                    grant.grantId(),
                    action,
                    scope,
                    grant.proof(),
                    requestId);
        } catch (RuntimeException exception) {
            try {
                writer.revokeUnconsumed(grant.grantId());
            } catch (RuntimeException ignored) {
                throw new AgentServiceException(
                        org.springframework.http.HttpStatus.SERVICE_UNAVAILABLE, "授权结果未知");
            }
            throw exception;
        }
    }
}
