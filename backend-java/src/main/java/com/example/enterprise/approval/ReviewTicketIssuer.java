package com.example.enterprise.approval;

import java.util.UUID;

public interface ReviewTicketIssuer {

    String issue(UUID tenantId, UUID actorId);
}
