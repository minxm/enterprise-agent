package com.example.enterprise.knowledge;

import com.example.enterprise.auth.AuthenticatedUser;
import com.example.enterprise.integration.agent.KnowledgeIngestionClient;
import com.example.enterprise.integration.agent.KnowledgeIngestionClient.AgentKnowledgeStatus;
import com.example.enterprise.internal.KnowledgeFileTicketStore;
import com.example.enterprise.knowledge.KnowledgeViews.KnowledgeView;
import com.example.enterprise.knowledge.KnowledgeViews.LinkedFile;
import java.util.UUID;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Service;

@Service
@Profile({"dev", "prod"})
public class ContractKnowledgeService {

    private final ContractKnowledgeLookup lookup;
    private final KnowledgeFileTicketStore tickets;
    private final KnowledgeIngestionClient python;

    public ContractKnowledgeService(
            ContractKnowledgeLookup lookup,
            KnowledgeFileTicketStore tickets,
            KnowledgeIngestionClient python) {
        this.lookup = lookup;
        this.tickets = tickets;
        this.python = python;
    }

    public KnowledgeView start(AuthenticatedUser user, UUID contractId, UUID fileId) {
        LinkedFile linked = lookup.load(user, contractId, fileId);
        String ticket = tickets.issue(
                linked.tenantId(), user.userId(), linked.fileId(), linked.contractId(), linked.checksumSha256());
        boolean accepted = false;
        try {
            AgentKnowledgeStatus status = python.start(ticket, linked.fileId(), linked.contractId());
            accepted = true;
            return toView(linked, status);
        } finally {
            if (!accepted) {
                tickets.revoke(ticket);
            }
        }
    }

    public KnowledgeView status(AuthenticatedUser user, UUID contractId, UUID fileId) {
        LinkedFile linked = lookup.load(user, contractId, fileId);
        return toView(linked, python.status(linked.tenantId(), linked.contractId(), linked.fileId()));
    }

    private static KnowledgeView toView(LinkedFile linked, AgentKnowledgeStatus status) {
        return new KnowledgeView(
                linked.fileId(),
                linked.contractId(),
                linked.storageStatus(),
                status.knowledgeStatus(),
                status.stage(),
                status.error(),
                status.documentId(),
                status.attempt());
    }
}
