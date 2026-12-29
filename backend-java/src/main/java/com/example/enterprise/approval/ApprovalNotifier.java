package com.example.enterprise.approval;

import java.util.UUID;

/**
 * Tells the agent runtime to start or resume a review after Java has committed
 * the business record. The payload carries only the approval id.
 */
public interface ApprovalNotifier {

    String start(UUID tenantId, UUID requestedBy, UUID approvalId);

    /** Same request with a longer wait. Python reads the mode from the Java snapshot. */
    default String startMultiAgent(UUID tenantId, UUID requestedBy, UUID approvalId) {
        return start(tenantId, requestedBy, approvalId);
    }

    String resume(UUID tenantId, UUID requestedBy, UUID approvalId);
}
