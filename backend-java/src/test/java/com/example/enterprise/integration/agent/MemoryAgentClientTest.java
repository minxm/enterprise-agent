package com.example.enterprise.integration.agent;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.example.enterprise.config.AgentServiceProperties;
import com.example.enterprise.config.MemoryAuthorizationMode;
import com.example.enterprise.config.RestClientConfig;
import com.example.enterprise.internal.MemoryTicketStore;
import com.example.enterprise.internal.RecordingMemoryTickets;
import java.time.Duration;
import java.time.Instant;
import java.util.UUID;
import okhttp3.mockwebserver.MockResponse;
import okhttp3.mockwebserver.MockWebServer;
import okhttp3.mockwebserver.RecordedRequest;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpStatus;
import org.springframework.web.client.RestClient;

class MemoryAgentClientTest {

    private static final String TOKEN = "memory-internal-token-day39";
    private static final UUID TENANT = UUID.fromString("00000000-0000-4000-8000-00000000e291");
    private static final UUID ACTOR = UUID.fromString("00000000-0000-4000-8000-00000000a291");
    private static final UUID MEMORY = UUID.fromString("00000000-0000-4000-8000-00000000d291");
    private static final String SECRET_BODY = "以后优先使用表格 sk-live postgres://agent_app:secret@db";

    private MockWebServer server;
    private final RecordingMemoryTickets tickets = new RecordingMemoryTickets();

    @BeforeEach
    void setUp() throws Exception {
        server = new MockWebServer();
        server.start();
        tickets.reset();
    }

    @AfterEach
    void tearDown() throws Exception {
        server.shutdown();
    }

    @Test
    void sendsTheTokenOnlyAsAHeaderAndKeepsServerGrants() throws Exception {
        server.enqueue(json(200, view("user", "以后优先使用表格")));

        var created = client().create(
                TENANT, ACTOR, false, true, "user", "preference", "以后优先使用表格", null, null);

        RecordedRequest request = server.takeRequest();
        assertThat(created.content()).isEqualTo("以后优先使用表格");
        assertThat(created.memoryType()).isEqualTo("preference");
        assertThat(request.getPath()).isEqualTo("/internal/v1/memories");
        assertThat(request.getHeader("X-Agent-Token")).isEqualTo(TOKEN);
        String ticket = request.getHeader("X-Memory-Ticket");
        assertThat(ticket).isNotBlank();
        String body = request.getBody().readUtf8();
        assertThat(body)
                .doesNotContain("allow_tenant_read")
                .doesNotContain("allow_tenant_write")
                .doesNotContain(TENANT.toString())
                .doesNotContain(ACTOR.toString())
                .doesNotContain(TOKEN)
                .doesNotContain(ticket)
                .doesNotContain("\"source\"")
                .doesNotContain("\"confidence\"");
        assertThat(tickets.issuedClaim())
                .contains("memory_create_user")
                .contains("|user|false|false|")
                .doesNotContain(ticket);
        assertThat(tickets.size()).isZero();
    }

    @Test
    void refusesTenantCreateAndTenantListBeforeCallingPython() {
        MemoryAgentClient python = client();

        assertThatThrownBy(() -> python.create(TENANT, ACTOR, true, false, "tenant", "preference", "共享", null, null))
                .isInstanceOf(AgentServiceException.class)
                .hasMessage("无权管理租户记忆");
        assertThatThrownBy(() -> python.list(TENANT, ACTOR, false, false, "tenant", null, null, false))
                .isInstanceOf(AgentServiceException.class)
                .hasMessage("无权读取租户记忆");
        assertThat(server.getRequestCount()).isZero();
        assertThat(tickets.size()).isZero();
    }

    @Test
    void doesNotCallPythonWhenTheTicketStoreIsDown() {
        server.enqueue(json(200, view("user", "以后优先使用表格")));

        assertThatThrownBy(() -> client(server.url("/").toString(), tickets.unavailable()).create(
                TENANT, ACTOR, false, false, "user", "preference", "以后优先使用表格", null, null))
                .isInstanceOf(AgentServiceException.class)
                .hasMessage("Ticket 存储不可用")
                .extracting(error -> ((AgentServiceException) error).getStatus())
                .isEqualTo(HttpStatus.SERVICE_UNAVAILABLE);
        assertThat(server.getRequestCount()).isZero();
    }

    @Test
    void mapsPythonStatusesWithoutReturningTheBodyOrToken() {
        enqueueError(409);
        enqueueError(404);
        enqueueError(403);
        enqueueError(422);
        enqueueError(401);
        enqueueError(503);
        enqueueError(500);
        MemoryAgentClient python = client();

        assertSafe(HttpStatus.CONFLICT, "记忆版本冲突",
                () -> python.update(TENANT, ACTOR, false, false, MEMORY, 1, "新口径", null));
        assertSafe(HttpStatus.NOT_FOUND, "记忆不存在",
                () -> python.get(TENANT, ACTOR, true, false, MEMORY));
        assertSafe(HttpStatus.FORBIDDEN, "无权访问租户记忆",
                () -> python.archive(TENANT, ACTOR, false, false, MEMORY, 1));
        assertSafe(HttpStatus.BAD_REQUEST, "请求参数不合法",
                () -> python.delete(TENANT, ACTOR, false, false, MEMORY, 1));
        assertSafe(HttpStatus.BAD_GATEWAY, "Agent 服务认证失败",
                () -> python.create(TENANT, ACTOR, false, false, "user", "preference", "以后优先使用表格", null, null));
        assertSafe(HttpStatus.SERVICE_UNAVAILABLE, "Agent 服务不可用",
                () -> python.list(TENANT, ACTOR, false, false, "user", null, null, false));
        assertSafe(HttpStatus.BAD_GATEWAY, "Agent 服务返回异常状态",
                () -> python.get(TENANT, ACTOR, false, false, MEMORY));
    }

    @Test
    void internalTicketRejectionIsAGatewayFailureAndAuthorizationDenialStaysForbidden() {
        enqueueError(401);
        enqueueError(403);
        MemoryAgentClient python = client();

        assertSafe(HttpStatus.BAD_GATEWAY, "Agent 服务认证失败",
                () -> python.create(TENANT, ACTOR, false, false, "user", "preference", "以后优先使用表格", null, null));
        assertSafe(HttpStatus.FORBIDDEN, "无权访问租户记忆",
                () -> python.archive(TENANT, ACTOR, false, false, MEMORY, 1));
    }

    @Test
    void reportsUnavailableWhenPythonCannotBeReached() {
        MemoryAgentClient python = client("http://127.0.0.1:1");

        assertThatThrownBy(() -> python.list(TENANT, ACTOR, false, false, null, null, null, false))
                .isInstanceOf(AgentServiceException.class)
                .hasMessage("Agent 服务不可用")
                .extracting(exception -> ((AgentServiceException) exception).getStatus())
                .isEqualTo(HttpStatus.SERVICE_UNAVAILABLE);
    }

    private void assertSafe(HttpStatus status, String message, Runnable action) {
        assertThatThrownBy(action::run)
                .isInstanceOf(AgentServiceException.class)
                .hasMessage(message)
                .satisfies(error -> {
                    assertThat(error.getMessage()).doesNotContain(TOKEN);
                    assertThat(error.getMessage()).doesNotContain("sk-live");
                    assertThat(error.getMessage()).doesNotContain("secret");
                    assertThat(error.getMessage()).doesNotContain("以后优先使用表格");
                    assertThat(((AgentServiceException) error).getStatus()).isEqualTo(status);
                });
    }

    private void enqueueError(int status) {
        server.enqueue(new MockResponse()
                .setResponseCode(status)
                .setHeader("Content-Type", "application/json")
                .setBody("{\"message\":\"" + SECRET_BODY + " " + TOKEN + "\",\"trace\":\"traceback\"}"));
    }

    private static MockResponse json(int status, String body) {
        return new MockResponse()
                .setResponseCode(status)
                .setHeader("Content-Type", "application/json")
                .setBody(body);
    }

    private static String view(String scope, String content) {
        return """
                {"id":"%s","scope":"%s","memory_type":"preference","content":"%s","source":"user_explicit","source_conversation_id":null,"status":"active","created_at":"%s","updated_at":"%s","expires_at":null,"deleted_at":null,"version":1,"tenant_id":"%s","confidence":"1.00"}
                """.formatted(MEMORY, scope, content, Instant.parse("2026-01-02T00:00:00Z"), Instant.parse("2026-01-02T00:00:00Z"), TENANT);
    }

    private MemoryAgentClient client() {
        return client(server.url("/").toString());
    }

    private MemoryAgentClient client(String baseUrl) {
        return client(baseUrl, tickets.store());
    }

    private MemoryAgentClient client(String baseUrl, MemoryTicketStore store) {
        AgentServiceProperties properties = new AgentServiceProperties();
        properties.setBaseUrl(baseUrl);
        properties.setHealthPath("/api/v1/health");
        properties.setConnectTimeout(Duration.ofMillis(300));
        properties.setReadTimeout(Duration.ofSeconds(1));
        properties.setInternalToken(TOKEN);
        RestClient restClient = RestClientConfig.create(baseUrl, Duration.ofMillis(300), Duration.ofSeconds(1));
        return new MemoryAgentClient(restClient, properties, store);
    }

    @Test
    void extractAndConfirmIssueSeparateBoundClaims() throws Exception {
        server.enqueue(json(200, """
                {"items":[{"id":"%s","scope":"user","memory_type":"preference","content":"以后优先使用表格","source":"model_extract","source_conversation_id":null,"status":"pending","created_at":"%s","updated_at":"%s","version":1}]}
                """.formatted(MEMORY, Instant.parse("2026-01-02T00:00:00Z"), Instant.parse("2026-01-02T00:00:00Z"))));
        var extracted = client().extract(
                TENANT,
                ACTOR,
                false,
                false,
                "user",
                new com.example.enterprise.agentgateway.ExtractMemoryPayload(
                        "user",
                        MEMORY,
                        java.util.List.of(new com.example.enterprise.agentgateway.ExtractTurn("user", "以后优先使用表格"))));
        assertThat(extracted.items()).hasSize(1);
        assertThat(tickets.issuedClaim()).contains("memory_candidate_create_user").doesNotContain(MEMORY.toString());

        tickets.reset();
        server.enqueue(json(200, view("user", "以后优先使用表格")));
        var candidate = extracted.items().get(0);
        client().confirmCandidate(TENANT, ACTOR, false, false, candidate, 1, "以后优先使用表格");
        assertThat(tickets.issuedClaim())
                .contains("memory_confirm_user")
                .contains(MEMORY.toString())
                .contains("|1|");
    }

    @Test
    void grantModeRefusesToStartWithoutAWriter() {
        AgentServiceProperties properties = new AgentServiceProperties();
        properties.setBaseUrl("http://127.0.0.1");
        properties.setHealthPath("/api/v1/health");
        properties.setConnectTimeout(Duration.ofMillis(300));
        properties.setReadTimeout(Duration.ofSeconds(1));
        properties.setInternalToken(TOKEN);
        RestClient restClient = RestClientConfig.create("http://127.0.0.1", Duration.ofMillis(300), Duration.ofSeconds(1));
        assertThatThrownBy(() -> new MemoryAgentClient(
                restClient, properties, tickets.store(), MemoryAuthorizationMode.GRANT, null))
                .isInstanceOf(IllegalStateException.class)
                .hasMessageContaining("不能回退旧授权");
    }
}
