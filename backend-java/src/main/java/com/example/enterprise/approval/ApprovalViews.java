package com.example.enterprise.approval;

import java.time.Instant;
import java.util.UUID;

/**
 * Browser-facing approval records. thread_id is intentionally absent.
 */
public final class ApprovalViews {

    private ApprovalViews() {
    }

    public record ApprovalView(
            UUID approvalId,
            UUID contractId,
            UUID conversationId,
            String status,
            String decision,
            String reason,
            UUID requestedBy,
            UUID decidedBy,
            int version,
            Instant createdAt,
            Instant decidedAt,
            UUID fileId,
            UUID versionId,
            String reviewResult) {
    }

    public record InternalApproval(
            UUID approvalId,
            UUID tenantId,
            UUID contractId,
            UUID threadId,
            String status,
            String decision,
            int version,
            UUID requestedBy,
            UUID fileId,
            UUID versionId) {
    }

    public record AuditView(UUID auditId, UUID actorUserId, String action, String detail, Instant createdAt) {
    }
}
