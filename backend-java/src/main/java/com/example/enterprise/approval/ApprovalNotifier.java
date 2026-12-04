package com.example.enterprise.approval;

import java.util.UUID;

/**
 * Tells the agent runtime to start or resume a review after Java has committed
 * the business record. The payload carries only the approval id.
 */
public interface ApprovalNotifier {

    String start(UUID tenantId, UUID requestedBy, UUID approvalId);

    String resume(UUID tenantId, UUID requestedBy, UUID approvalId);
}
