package com.example.enterprise.approval;

import com.example.enterprise.auth.AuthenticatedUser;
import com.example.enterprise.config.AgentServiceProperties;
import com.example.enterprise.config.RestClientConfig;
import com.example.enterprise.contract.ContractService;
import com.example.enterprise.contract.ContractViews.ContractVersionView;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.sun.net.httpserver.HttpServer;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpStatus;
import org.springframework.mock.web.MockHttpServletResponse;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.web.client.RestClient;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class MultiAgentReviewTest {

    private final ObjectMapper json = new ObjectMapper();
    private final ContractService contracts = mock(ContractService.class);
    private final ApprovalService approvals = mock(ApprovalService.class);
    private final ApprovalNotifier notifier = mock(ApprovalNotifier.class);
    private final ContractReviewController reviews = new ContractReviewController(contracts, approvals);
    private final AuthenticatedUser user = new AuthenticatedUser(UUID.randomUUID(), UUID.randomUUID(), "user");
    private final UUID contract = UUID.randomUUID();
    private final UUID version = UUID.randomUUID();
    private final UUID file = UUID.randomUUID();
    private final UUID approval = UUID.randomUUID();

    @BeforeEach
    void authenticate() {
        SecurityContextHolder.getContext().setAuthentication(
                new UsernamePasswordAuthenticationToken(user, "n/a", List.of()));
        when(contracts.getVersion(any(), eq(contract), eq(version))).thenReturn(new ContractVersionView(
                version, 1, "v1", file, "a.txt", "text/plain", 1, "txt", "abc", "stored", null, true,
                user.userId(), Instant.now()));
    }

    @AfterEach
    void clear() {
        SecurityContextHolder.clearContext();
    }

    private ObjectNode body() {
        return json.createObjectNode().put("versionId", version.toString());
    }

    @Test
    void createRoutesOnlyTheExplicitMultiAgentMode() {
        reviews.start(contract, body());
        verify(approvals, never()).createBound(any(), any(), any(), any(), any());
        reviews.start(contract, body().put("reviewMode", "single"));
        reviews.start(contract, body().put("reviewMode", "multi_agent"));
        verify(approvals, org.mockito.Mockito.times(2)).createBound(user, contract, file, version);
        verify(approvals).createBound(user, contract, file, version, "multi_agent");
    }

    @Test
    void unknownModeIsRejected() {
        for (ObjectNode bad : List.of(body().put("reviewMode", "swarm"), body().put("reviewMode", 1))) {
            assertEquals(HttpStatus.BAD_REQUEST,
                    assertThrows(ApprovalException.class, () -> reviews.start(contract, bad)).status());
        }
        verifyNoInteractions(approvals);
    }

    @Test
    void runUsesTheLongRunningPathForMultiAgentTasks() {
        var view = new ApprovalViews.ApprovalView(approval, contract, null, "pending", null, null,
                user.userId(), null, 0, Instant.now(), null, file, version, null);
        when(approvals.requireRunnable(any(), eq(approval))).thenReturn(view);
        when(approvals.isMultiAgent(any(), eq(approval))).thenReturn(true);
        String events = "event: approval_required\ndata: {}\n\n";
        when(notifier.startMultiAgent(user.tenantId(), user.userId(), approval)).thenReturn(events);

        new ApprovalController(approvals, notifier).run(approval, new MockHttpServletResponse());

        verify(approvals).recordReviewEvent(user, approval, events);
        verify(notifier, never()).start(any(), any(), any());
    }

    @Test
    void notifierUsesTheDedicatedClientOnlyForMultiAgentStart() throws Exception {
        AtomicInteger legacyCalls = new AtomicInteger();
        AtomicInteger longCalls = new AtomicInteger();
        HttpServer legacy = server(legacyCalls);
        HttpServer longer = server(longCalls);
        try {
            AgentServiceProperties properties = new AgentServiceProperties();
            properties.setBaseUrl("http://127.0.0.1:" + legacy.getAddress().getPort());
            properties.setHealthPath("/api/v1/health");
            properties.setInternalToken("multi-agent-notifier-token");
            RestClient fast = RestClientConfig.create(properties.getBaseUrl(),
                    properties.getConnectTimeout(), properties.getReadTimeout());
            RestClient slow = RestClientConfig.create("http://127.0.0.1:" + longer.getAddress().getPort(),
                    properties.getConnectTimeout(), properties.getReadTimeout());
            var http = new HttpApprovalNotifier(fast, slow, properties, (tenant, actor) -> "multi-agent-ticket-000001");
            http.startMultiAgent(user.tenantId(), user.userId(), approval);
            assertEquals(1, longCalls.get());
            http.start(user.tenantId(), user.userId(), approval);
            http.resume(user.tenantId(), user.userId(), approval);
            assertEquals(2, legacyCalls.get());
        } finally {
            legacy.stop(0);
            longer.stop(0);
        }
    }

    private static HttpServer server(AtomicInteger calls) throws Exception {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/", exchange -> {
            calls.incrementAndGet();
            exchange.getRequestBody().readAllBytes();
            byte[] payload = "event: approval_required\ndata: {}\n\nevent: run_completed\ndata: {}\n\n"
                    .getBytes(StandardCharsets.UTF_8);
            exchange.sendResponseHeaders(200, payload.length);
            try (OutputStream output = exchange.getResponseBody()) {
                output.write(payload);
            }
        });
        server.start();
        return server;
    }
}
