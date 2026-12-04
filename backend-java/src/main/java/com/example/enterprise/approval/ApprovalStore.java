package com.example.enterprise.approval;

import com.example.enterprise.approval.ApprovalViews.AuditView;
import java.util.List;
import java.util.Optional;
import java.util.UUID;

interface ApprovalStore {

    void applyTenant(UUID tenantId);

    boolean hasPermission(UUID userId, String code);

    Optional<String> contractStatus(UUID contractId);

    boolean transitionContract(UUID contractId, String from, String to, UUID actor);

    boolean conversationOwned(UUID conversationId, UUID userId);

    void insertPending(ApprovalTask task);

    boolean recordReview(UUID approvalId, String reviewJson);

    Optional<ApprovalTask> find(UUID approvalId);

    List<ApprovalTask> listPending();

    boolean decide(UUID approvalId, int version, String status, String decision, UUID actor, String reason);

    void audit(UUID auditId, UUID approvalId, UUID actor, String action, String detail);

    List<AuditView> audits(UUID approvalId);
}
