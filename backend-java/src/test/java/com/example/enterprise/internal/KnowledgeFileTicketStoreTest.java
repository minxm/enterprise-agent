package com.example.enterprise.internal;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.example.enterprise.auth.AuthenticatedUser;
import com.example.enterprise.integration.agent.AgentServiceException;
import com.example.enterprise.integration.agent.KnowledgeIngestionClient;
import com.example.enterprise.integration.agent.KnowledgeIngestionClient.AgentKnowledgeStatus;
import com.example.enterprise.knowledge.ContractKnowledgeLookup;
import com.example.enterprise.knowledge.ContractKnowledgeService;
import com.example.enterprise.knowledge.KnowledgeViews.LinkedFile;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneId;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpStatus;
import org.springframework.web.client.RestClient;

class KnowledgeFileTicketStoreTest {

    @Test
    void ticketBindsOneFileAndCannotBeReplayed() {
        MutableClock clock = new MutableClock(Instant.parse("2026-12-04T00:00:00Z"));
        MemoryTicketCommands commands = new MemoryTicketCommands(clock);
        KnowledgeFileTicketStore store = new KnowledgeFileTicketStore(commands, Duration.ofMinutes(3), clock);
        UUID tenant = UUID.randomUUID();
        UUID actor = UUID.randomUUID();
        UUID file = UUID.randomUUID();
        UUID contract = UUID.randomUUID();
        String checksum = "ab".repeat(32);

        String ticket = store.issue(tenant, actor, file, contract, checksum);

        assertTrue(commands.lastKey().startsWith("knowledge-file-ticket:v1:"));
        assertFalse(commands.lastKey().contains(ticket));
        assertEquals(Duration.ofMinutes(3), commands.lastTtl());
        KnowledgeFileTicketStore.FileGrant grant = store.consume(ticket).orElseThrow();
        assertEquals(tenant, grant.tenantId());
        assertEquals(file, grant.fileId());
        assertEquals(contract, grant.contractId());
        assertEquals(checksum, grant.checksum());
        assertTrue(store.consume(ticket).isEmpty());
    }

    @Test
    void expiredOrForeignTicketDoesNotGrantTheFile() {
        MutableClock clock = new MutableClock(Instant.parse("2026-12-04T00:00:00Z"));
        MemoryTicketCommands commands = new MemoryTicketCommands(clock);
        KnowledgeFileTicketStore store = new KnowledgeFileTicketStore(commands, Duration.ofMinutes(3), clock);
        UUID file = UUID.randomUUID();
        String ticket = store.issue(UUID.randomUUID(), UUID.randomUUID(), file, UUID.randomUUID(), "cd".repeat(32));

        clock.advance(Duration.ofMinutes(3));

        assertTrue(store.consume(ticket).isEmpty());
        assertTrue(store.consume("other-ticket").isEmpty());
        assertThrows(IllegalArgumentException.class, () -> store.issue(
                UUID.randomUUID(), UUID.randomUUID(), file, UUID.randomUUID(), "not-a-checksum"));
    }

    @Test
    void failedPythonStartRevokesTheFileTicket() {
        MutableClock clock = new MutableClock(Instant.parse("2026-12-04T00:00:00Z"));
        MemoryTicketCommands commands = new MemoryTicketCommands(clock);
        KnowledgeFileTicketStore tickets = new KnowledgeFileTicketStore(commands, Duration.ofMinutes(3), clock);
        UUID tenant = UUID.randomUUID();
        UUID actor = UUID.randomUUID();
        UUID file = UUID.randomUUID();
        UUID contract = UUID.randomUUID();
        ContractKnowledgeService service = new ContractKnowledgeService(
                new FixedLookup(tenant, file, contract),
                tickets,
                new RejectingClient());

        AgentServiceException failure = assertThrows(AgentServiceException.class, () -> service.start(
                new AuthenticatedUser(actor, tenant, "owner"), contract, file));

        assertEquals(HttpStatus.BAD_GATEWAY, failure.getStatus());
        assertEquals(0, commands.size());
    }

    @Test
    void acceptedPythonStartKeepsTheTicketForTheFileRead() {
        MutableClock clock = new MutableClock(Instant.parse("2026-12-04T00:00:00Z"));
        MemoryTicketCommands commands = new MemoryTicketCommands(clock);
        KnowledgeFileTicketStore tickets = new KnowledgeFileTicketStore(commands, Duration.ofMinutes(3), clock);
        UUID tenant = UUID.randomUUID();
        UUID file = UUID.randomUUID();
        UUID contract = UUID.randomUUID();
        ContractKnowledgeService service = new ContractKnowledgeService(
                new FixedLookup(tenant, file, contract),
                tickets,
                new AcceptingClient(file, contract));

        var view = service.start(new AuthenticatedUser(UUID.randomUUID(), tenant, "owner"), contract, file);

        assertEquals("processing", view.knowledgeStatus());
        assertEquals("ready", view.storageStatus());
        assertEquals(1, commands.size());
    }

    private static final class FixedLookup extends ContractKnowledgeLookup {
        private final LinkedFile linked;

        private FixedLookup(UUID tenant, UUID file, UUID contract) {
            super(null, null, null);
            this.linked = new LinkedFile(tenant, contract, file, "合同.pdf", "pdf", "ab".repeat(32), "ready");
        }

        @Override
        public LinkedFile load(AuthenticatedUser user, UUID contractId, UUID fileId) {
            return linked;
        }
    }

    private static final class RejectingClient extends KnowledgeIngestionClient {
        private RejectingClient() {
            super(RestClient.builder().baseUrl("http://127.0.0.1:9").build(), new com.example.enterprise.config.AgentServiceProperties());
        }

        @Override
        public AgentKnowledgeStatus start(String ticket, UUID fileId, UUID contractId) {
            throw new AgentServiceException(HttpStatus.BAD_GATEWAY, "知识入库暂时不可用");
        }
    }

    private static final class AcceptingClient extends KnowledgeIngestionClient {
        private final UUID fileId;
        private final UUID contractId;

        private AcceptingClient(UUID fileId, UUID contractId) {
            super(RestClient.builder().baseUrl("http://127.0.0.1:9").build(), new com.example.enterprise.config.AgentServiceProperties());
            this.fileId = fileId;
            this.contractId = contractId;
        }

        @Override
        public AgentKnowledgeStatus start(String ticket, UUID fileId, UUID contractId) {
            return new AgentKnowledgeStatus(this.fileId, this.contractId, "processing", "fetch", null, null, 0);
        }
    }

    private static final class MutableClock extends Clock {
        private Instant current;

        private MutableClock(Instant current) {
            this.current = current;
        }

        private void advance(Duration duration) {
            current = current.plus(duration);
        }

        @Override
        public ZoneId getZone() {
            return ZoneId.of("UTC");
        }

        @Override
        public Clock withZone(ZoneId zone) {
            return this;
        }

        @Override
        public Instant instant() {
            return current;
        }
    }
}
