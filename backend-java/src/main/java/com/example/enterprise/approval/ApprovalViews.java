package com.example.enterprise.approval;

import com.fasterxml.jackson.annotation.JsonInclude;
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

    public record ApprovalCenterView(
            UUID approvalId,
            UUID contractId,
            String contractNo,
            String contractTitle,
            String status,
            Instant createdAt,
            Instant decidedAt,
            boolean reportAvailable,
            String reviewMethod,
            String modelReviewStatus,
            Integer riskCount,
            String reviewConclusion,
            String executionState,
            String latestExecutionEvent,
            Instant executionUpdatedAt) {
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
            UUID versionId,
            // Absent for the default single-agent review so legacy payloads stay unchanged.
            @JsonInclude(JsonInclude.Include.NON_NULL) String reviewMode) {

        public InternalApproval(
                UUID approvalId, UUID tenantId, UUID contractId, UUID threadId, String status,
                String decision, int version, UUID requestedBy, UUID fileId, UUID versionId) {
            this(approvalId, tenantId, contractId, threadId, status, decision, version,
                    requestedBy, fileId, versionId, null);
        }

        InternalApproval withReviewMode(String mode) {
            return new InternalApproval(approvalId, tenantId, contractId, threadId, status, decision, version,
                    requestedBy, fileId, versionId, mode);
        }
    }

    public record AuditView(UUID auditId, UUID actorUserId, String action, String detail, Instant createdAt) {
    }
}
