package com.example.enterprise.internal;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import com.example.enterprise.config.RestClientConfig;
import com.example.enterprise.config.SecurityConfig;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.WebMvcTest;
import org.springframework.boot.test.context.TestConfiguration;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Import;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.TestPropertySource;
import org.springframework.test.web.servlet.MockMvc;

@WebMvcTest(InternalMemoryTicketController.class)
@ActiveProfiles("dev")
@Import({
        SecurityConfig.class,
        RestClientConfig.class,
        InternalMemoryTicketControllerTest.MemoryTickets.class
})
@TestPropertySource(properties = {
        "agent.service.base-url=http://127.0.0.1:9",
        "agent.service.health-path=/api/v1/health",
        "agent.service.internal-token=test-internal-token",
        "JWT_SECRET=test-jwt-secret-at-least-32-characters",
        "POSTGRES_HOST=127.0.0.1",
        "POSTGRES_PORT=5432",
        "POSTGRES_DB=enterprise",
        "BUSINESS_APP_PASSWORD=unused",
        "BUSINESS_MIGRATOR_PASSWORD=unused",
        "REDIS_HOST=127.0.0.1",
        "REDIS_PORT=6379",
        "REDIS_PASSWORD=unused"
})
class InternalMemoryTicketControllerTest {

    private static final UUID TENANT = UUID.fromString("00000000-0000-4000-8000-00000000e363");
    private static final UUID ACTOR = UUID.fromString("00000000-0000-4000-8000-00000000a363");
    private static final UUID MEMORY = UUID.fromString("00000000-0000-4000-8000-00000000d363");

    @Autowired
    private MockMvc mockMvc;

    @Autowired
    private MemoryTicketStore tickets;

    @Test
    void missingOrWrongTokenDoesNotConsumeTheTicket() throws Exception {
        String ticket = tickets.issue(
                TENANT, ACTOR, MemoryTicketStore.ACTION_CREATE_USER, "user", false, false, null, null);
        mockMvc.perform(get("/internal/v1/memory/tickets/redeem")
                        .header("X-Memory-Ticket", ticket))
                .andExpect(status().isUnauthorized())
                .andExpect(jsonPath("$.message").value("未认证"));
        mockMvc.perform(get("/internal/v1/memory/tickets/redeem")
                        .header("X-Agent-Token", "wrong-token")
                        .header("X-Memory-Ticket", ticket))
                .andExpect(status().isUnauthorized());
        assertTrue(tickets.consume(ticket).isPresent());
    }

    @Test
    void queryParametersAreRejectedBeforeConsumption() throws Exception {
        String ticket = tickets.issue(
                TENANT, ACTOR, MemoryTicketStore.ACTION_GET, null, false, false, MEMORY, null);
        mockMvc.perform(get("/internal/v1/memory/tickets/redeem")
                        .param("tenant_id", TENANT.toString())
                        .param("allow_tenant_write", "true")
                        .header("X-Agent-Token", "test-internal-token")
                        .header("X-Memory-Ticket", ticket))
                .andExpect(status().isBadRequest());
        assertEquals(ACTOR, tickets.consume(ticket).orElseThrow().actorId());
    }

    @Test
    void redeemReturnsTheBoundClaimAndASecondCallFails() throws Exception {
        String ticket = tickets.issue(
                TENANT, ACTOR, MemoryTicketStore.ACTION_UPDATE, null, true, false, MEMORY, 3);
        String body = mockMvc.perform(get("/internal/v1/memory/tickets/redeem")
                        .header("X-Agent-Token", "test-internal-token")
                        .header("X-Memory-Ticket", ticket))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.tenantId").value(TENANT.toString()))
                .andExpect(jsonPath("$.data.actorId").value(ACTOR.toString()))
                .andExpect(jsonPath("$.data.action").value(MemoryTicketStore.ACTION_UPDATE))
                .andExpect(jsonPath("$.data.memoryId").value(MEMORY.toString()))
                .andExpect(jsonPath("$.data.expectedVersion").value(3))
                .andExpect(jsonPath("$.data.allowTenantRead").value(true))
                .andExpect(jsonPath("$.data.allowTenantWrite").value(false))
                .andReturn()
                .getResponse()
                .getContentAsString();
        assertFalse(body.contains(ticket));
        mockMvc.perform(get("/internal/v1/memory/tickets/redeem")
                        .header("X-Agent-Token", "test-internal-token")
                        .header("X-Memory-Ticket", ticket))
                .andExpect(status().isUnauthorized())
                .andExpect(jsonPath("$.message").value("未认证"));
    }

    @TestConfiguration
    static class MemoryTickets {
        @Bean
        MemoryTicketStore memoryTicketStore() {
            return MemoryTicketStores.memory();
        }
    }
}
