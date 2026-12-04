package com.example.enterprise.integration.agent;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.example.enterprise.config.AgentServiceProperties;
import com.example.enterprise.integration.agent.KnowledgeIngestionClient.AgentKnowledgeStatus;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpStatus;
import org.springframework.web.client.RestClient;

class KnowledgeIngestionClientTest {

    private HttpServer server;
    private final AtomicReference<Captured> captured = new AtomicReference<>();

    @BeforeEach
    void startServer() throws IOException {
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/internal/v1/knowledge/ingestions", exchange -> {
            byte[] body = exchange.getRequestBody().readAllBytes();
            captured.set(new Captured(
                    exchange.getRequestMethod(),
                    exchange.getRequestURI().getPath(),
                    exchange.getRequestURI().getRawQuery(),
                    exchange.getRequestHeaders().getFirst("X-Agent-Token"),
                    exchange.getRequestHeaders().getFirst("X-Knowledge-Tenant"),
                    exchange.getRequestHeaders().getFirst("X-Knowledge-Contract"),
                    exchange.getRequestHeaders().getFirst("X-Knowledge-File"),
                    new String(body, StandardCharsets.UTF_8)));
            byte[] response = responseBody(exchange.getRequestMethod(), exchange.getRequestURI().getPath());
            int status = responseStatus;
            exchange.getResponseHeaders().add("Content-Type", "application/json");
            exchange.sendResponseHeaders(status, response.length);
            exchange.getResponseBody().write(response);
            exchange.close();
        });
        server.start();
    }

    @AfterEach
    void stopServer() {
        server.stop(0);
    }

    @Test
    void startSendsTheSharedTokenAndDoesNotSendATenant() {
        UUID fileId = UUID.randomUUID();
        UUID contractId = UUID.randomUUID();
        responseStatus = 202;
        responseOverride = null;

        AgentKnowledgeStatus status = client("internal-token").start("ticket-value-0123456789", fileId, contractId);

        Captured request = captured.get();
        assertEquals("POST", request.method());
        assertEquals("/internal/v1/knowledge/ingestions", request.path());
        assertEquals("internal-token", request.token());
        assertTrue(request.body().contains("\"ticket\":\"ticket-value-0123456789\""));
        assertTrue(request.body().contains(fileId.toString()));
        assertTrue(request.body().contains(contractId.toString()));
        assertFalse(request.body().contains("tenant"));
        assertFalse(request.body().contains("objectKey"));
        assertEquals("processing", status.knowledgeStatus());
        assertEquals(fileId, status.fileId());
    }

    @Test
    void statusUsesHeadersChosenByJava() {
        UUID tenantId = UUID.randomUUID();
        UUID fileId = UUID.randomUUID();
        UUID contractId = UUID.randomUUID();
        responseStatus = 200;
        responseOverride = null;

        client("internal-token").status(tenantId, contractId, fileId);

        Captured request = captured.get();
        assertEquals("GET", request.method());
        assertEquals("/internal/v1/knowledge/ingestions/" + fileId, request.path());
        assertTrue(request.query() == null || !request.query().contains("tenant"));
        assertEquals(tenantId.toString(), request.tenant());
        assertEquals(contractId.toString(), request.contract());
        assertEquals(fileId.toString(), request.file());
        assertEquals("internal-token", request.token());
    }

    @Test
    void pythonAuthenticationFailureIsNotPresentedAsAUserLogout() {
        responseStatus = 401;
        responseOverride = "{\"detail\":\"未认证\"}";

        AgentServiceException failure = assertThrows(
                AgentServiceException.class,
                () -> client("internal-token").start("ticket-value-0123456789", UUID.randomUUID(), UUID.randomUUID()));

        assertEquals(HttpStatus.BAD_GATEWAY, failure.getStatus());
        assertEquals("知识服务认证失败", failure.getMessage());
    }

    @Test
    void missingTokenDoesNotCallPython() {
        responseStatus = 202;
        KnowledgeIngestionClient client = client("");

        AgentServiceException failure = assertThrows(
                AgentServiceException.class,
                () -> client.start("ticket-value-0123456789", UUID.randomUUID(), UUID.randomUUID()));

        assertEquals(HttpStatus.SERVICE_UNAVAILABLE, failure.getStatus());
        assertEquals("Agent 服务认证未配置", failure.getMessage());
        assertNull(captured.get());
    }

    private int responseStatus = 202;
    private String responseOverride;

    private byte[] responseBody(String method, String path) {
        if (responseOverride != null) {
            return responseOverride.getBytes(StandardCharsets.UTF_8);
        }
        String fileId = path.substring(path.lastIndexOf('/') + 1);
        if ("POST".equals(method)) {
            fileId = captured.get().body().replaceAll(".*\"fileId\":\"([^\"]+)\".*", "$1");
        }
        String json = """
                {"fileId":"%s","contractId":"%s","knowledgeStatus":"processing","stage":"fetch","error":null,"documentId":null,"attempt":0}
                """.formatted(fileId, UUID.randomUUID());
        return json.getBytes(StandardCharsets.UTF_8);
    }

    private KnowledgeIngestionClient client(String token) {
        AgentServiceProperties properties = new AgentServiceProperties();
        properties.setInternalToken(token);
        properties.setBaseUrl("http://127.0.0.1:" + server.getAddress().getPort());
        properties.setHealthPath("/internal/v1/health");
        RestClient restClient = RestClient.builder().baseUrl(properties.getBaseUrl()).build();
        return new KnowledgeIngestionClient(restClient, properties);
    }

    private record Captured(
            String method,
            String path,
            String query,
            String token,
            String tenant,
            String contract,
            String file,
            String body) {
    }
}
