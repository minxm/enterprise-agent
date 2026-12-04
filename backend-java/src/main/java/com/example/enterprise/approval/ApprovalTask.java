package com.example.enterprise.approval;

import com.example.enterprise.approval.ApprovalViews.AuditView;
import com.example.enterprise.approval.ApprovalViews.InternalApproval;
import java.time.Instant;
import java.util.UUID;

record ApprovalTask(
        UUID id,
        UUID tenantId,
        UUID contractId,
        UUID conversationId,
        UUID threadId,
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

    ApprovalViews.ApprovalView view() {
        return new ApprovalViews.ApprovalView(
                id, contractId, conversationId, status, decision, reason,
                requestedBy, decidedBy, version, createdAt, decidedAt, fileId, versionId, reviewResult);
    }

    InternalApproval internal() {
        return new InternalApproval(
                id, tenantId, contractId, threadId, status, decision, version, requestedBy, fileId, versionId);
    }
}
