package com.example.enterprise.approval;

import com.example.enterprise.config.AgentServiceProperties;
import com.example.enterprise.config.RestClientConfig;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.Test;
import org.springframework.web.client.RestClient;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class HttpApprovalNotifierTest {

    @Test
    void resumePostsOnlyTheApprovalIdAndRequiresTheCompletedEvent() throws Exception {
        AtomicReference<String> body = new AtomicReference<>();
        AtomicReference<String> token = new AtomicReference<>();
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/internal/v1/contract-reviews/resume", exchange -> {
            token.set(exchange.getRequestHeaders().getFirst("X-Agent-Token"));
            body.set(new String(exchange.getRequestBody().readAllBytes(), StandardCharsets.UTF_8));
            byte[] payload = "event: run_completed\ndata: {\"outcome\":\"approval_approved\",\"applied\":1}\n\n".getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().add("Content-Type", "text/event-stream");
            exchange.sendResponseHeaders(200, payload.length);
            try (OutputStream output = exchange.getResponseBody()) {
                output.write(payload);
            }
        });
        server.start();
        try {
            int port = server.getAddress().getPort();
            RestClient client = RestClientConfig.create(
                    "http://127.0.0.1:" + port, Duration.ofSeconds(2), Duration.ofSeconds(2));
            AgentServiceProperties properties = new AgentServiceProperties();
            properties.setBaseUrl("http://127.0.0.1:" + port);
            properties.setHealthPath("/api/v1/health");
            properties.setInternalToken("day108-notifier-token");
            HttpApprovalNotifier notifier = new HttpApprovalNotifier(
                    client, properties, (tenant, actor) -> "day108-notifier-ticket-0001");
            UUID approvalId = UUID.randomUUID();
            String seen = notifier.resume(UUID.randomUUID(), UUID.randomUUID(), approvalId);
            assertTrue(seen.contains("event: run_completed"));
            assertEquals("day108-notifier-token", token.get());
            assertTrue(body.get().contains(approvalId.toString()));
            assertTrue(body.get().contains("day108-notifier-ticket-0001"));
            assertFalse(body.get().contains("thread"));
            assertFalse(body.get().contains("approved"));
        } finally {
            server.stop(0);
        }
    }

    @Test
    void failedEventIsRejected() throws Exception {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/internal/v1/contract-reviews/start", exchange -> write(exchange, "event: run_failed\ndata: {}\n\n"));
        server.start();
        try {
            HttpApprovalNotifier notifier = notifier(server.getAddress().getPort());
            AgentResumeException exception = assertThrows(AgentResumeException.class,
                    () -> notifier.start(UUID.randomUUID(), UUID.randomUUID(), UUID.randomUUID()));
            assertEquals("工作流未完成", exception.detail());
        } finally {
            server.stop(0);
        }
    }

    @Test
    void failedEventKeepsThePublicPythonMessage() {
        AgentResumeException exception = assertThrows(AgentResumeException.class, () -> HttpApprovalNotifier.requireEvent(
                "event: run_failed\ndata: {\"error_code\":\"review_rejected\",\"message\":\"审批流程不存在\"}\n\n",
                "run_completed"));
        assertEquals("审批流程不存在", exception.detail());
    }

    @Test
    void garbageBodyIsAParseFailure() {
        AgentResumeException exception = assertThrows(AgentResumeException.class,
                () -> HttpApprovalNotifier.requireEvent("not-an-event", "run_completed"));
        assertEquals("Agent 服务响应无法解析", exception.detail());
    }

    @Test
    void connectionFailureIsUnavailable() throws Exception {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.start();
        int port = server.getAddress().getPort();
        server.stop(0);
        HttpApprovalNotifier notifier = notifier(port);
        AgentResumeException exception = assertThrows(AgentResumeException.class,
                () -> notifier.resume(UUID.randomUUID(), UUID.randomUUID(), UUID.randomUUID()));
        assertEquals("Agent 服务不可用", exception.detail());
        assertFalse(exception.detail().contains("无法解析"));
    }

    private static HttpApprovalNotifier notifier(int port) {
        AgentServiceProperties properties = new AgentServiceProperties();
        properties.setBaseUrl("http://127.0.0.1:" + port);
        properties.setHealthPath("/api/v1/health");
        properties.setInternalToken("day108-notifier-token");
        return new HttpApprovalNotifier(
                RestClientConfig.create("http://127.0.0.1:" + port, Duration.ofSeconds(2), Duration.ofSeconds(2)),
                properties,
                (tenant, actor) -> "day108-notifier-ticket-0001");
    }

    private static void write(com.sun.net.httpserver.HttpExchange exchange, String payload) throws IOException {
        byte[] bytes = payload.getBytes(StandardCharsets.UTF_8);
        exchange.sendResponseHeaders(200, bytes.length);
        try (OutputStream output = exchange.getResponseBody()) {
            output.write(bytes);
        }
    }
}
