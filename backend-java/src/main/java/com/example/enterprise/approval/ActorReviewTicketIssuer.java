package com.example.enterprise.approval;

import com.example.enterprise.internal.ActorTicketStore;
import java.util.UUID;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Component;

@Component
@Profile({"dev", "prod"})
public class ActorReviewTicketIssuer implements ReviewTicketIssuer {

    private final ActorTicketStore tickets;

    public ActorReviewTicketIssuer(ActorTicketStore tickets) {
        this.tickets = tickets;
    }

    @Override
    public String issue(UUID tenantId, UUID actorId) {
        return tickets.issue(tenantId, actorId);
    }
}
