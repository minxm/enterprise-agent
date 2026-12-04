package com.example.enterprise.internal;

import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import com.example.enterprise.approval.ApprovalExceptionHandler;
import com.example.enterprise.approval.ApprovalService;
import com.example.enterprise.approval.ApprovalViews.InternalApproval;
import com.example.enterprise.config.RestClientConfig;
import com.example.enterprise.config.SecurityConfig;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.WebMvcTest;
import org.springframework.boot.test.context.TestConfiguration;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Import;
import org.springframework.http.MediaType;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.TestPropertySource;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.web.servlet.MockMvc;

@WebMvcTest(InternalApprovalController.class)
@ActiveProfiles("dev")
@Import({
        ApprovalExceptionHandler.class,
        SecurityConfig.class,
        RestClientConfig.class,
        InternalApprovalControllerTest.MemoryTickets.class
})
@TestPropertySource(properties = {
        "agent.service.base-url=http://127.0.0.1:9",
        "agent.service.health-path=/api/v1/health",
        "agent.service.internal-token=test-internal-token",
        "JWT_SECRET=test-jwt-secret-at-least-32-characters",
        "POSTGRES_HOST=127.0.0.1",
        "POSTGRES_PORT=1",
        "POSTGRES_DB=it_day108_unused",
        "BUSINESS_APP_PASSWORD=unused",
        "BUSINESS_MIGRATOR_PASSWORD=unused",
        "REDIS_HOST=127.0.0.1",
        "REDIS_PORT=1",
        "REDIS_PASSWORD=unused"
})
class InternalApprovalControllerTest {

    private static final UUID TENANT = UUID.fromString("00000000-0000-4000-8000-00000000e108");
    private static final UUID ACTOR = UUID.fromString("00000000-0000-4000-8000-00000000a108");
    private static final UUID APPROVAL = UUID.fromString("00000000-0000-4000-8000-00000000b108");

    @Autowired
    private MockMvc mockMvc;

    @Autowired
    private ActorTicketStore tickets;

    @MockitoBean
    private ApprovalService approvals;

    @Test
    void missingTokenDoesNotReadTheTask() throws Exception {
        mockMvc.perform(get("/internal/v1/approval-tasks/" + APPROVAL))
                .andExpect(status().isUnauthorized());
        verifyNoInteractions(approvals);
    }

    @Test
    void queryTenantIsRejected() throws Exception {
        String ticket = tickets.issue(TENANT, ACTOR);
        mockMvc.perform(get("/internal/v1/approval-tasks/" + APPROVAL)
                        .param("tenantId", TENANT.toString())
                        .header("X-Agent-Token", "test-internal-token")
                        .header("X-Actor-Ticket", ticket))
                .andExpect(status().isBadRequest());
        verifyNoInteractions(approvals);
    }

    @Test
    void ticketSelectsTheTenant() throws Exception {
        when(approvals.internal(TENANT, APPROVAL)).thenReturn(new InternalApproval(
                APPROVAL, TENANT, UUID.randomUUID(), UUID.randomUUID(), "pending", null, 0, ACTOR, null, null));
        mockMvc.perform(get("/internal/v1/approval-tasks/" + APPROVAL)
                        .header("X-Agent-Token", "test-internal-token")
                        .header("X-Actor-Ticket", tickets.issue(TENANT, ACTOR))
                        .header("X-Tenant-Id", "00000000-0000-4000-8000-00000000ffff"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.approvalId").value(APPROVAL.toString()))
                .andExpect(jsonPath("$.data.tenantId").value(TENANT.toString()))
                .andExpect(jsonPath("$.data.status").value("pending"));
    }

    @Test
    void writesAreNotExposed() throws Exception {
        mockMvc.perform(post("/internal/v1/approval-tasks/" + APPROVAL)
                        .contentType(MediaType.APPLICATION_JSON)
                        .header("X-Agent-Token", "test-internal-token")
                        .content("{\"decision\":\"approved\"}"))
                .andExpect(status().isInternalServerError());
        verifyNoInteractions(approvals);
    }

    @TestConfiguration
    static class MemoryTickets {
        @Bean
        ActorTicketStore actorTicketStore() {
            return ActorTicketStores.memory();
        }
    }
}
