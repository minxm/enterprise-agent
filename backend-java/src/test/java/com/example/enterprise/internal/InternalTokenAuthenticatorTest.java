package com.example.enterprise.internal;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import com.example.enterprise.approval.ApprovalExceptionHandler;
import com.example.enterprise.approval.ApprovalService;
import com.example.enterprise.approval.ApprovalViews.InternalApproval;
import com.example.enterprise.approval.HttpApprovalNotifier;
import com.example.enterprise.config.AgentServiceProperties;
import com.example.enterprise.config.RestClientConfig;
import com.example.enterprise.contract.ContractExceptionHandler;
import com.example.enterprise.contract.ContractService;
import com.example.enterprise.file.FileExceptionHandler;
import com.example.enterprise.integration.agent.AgentClient;
import com.example.enterprise.integration.agent.AgentServiceException;
import com.example.enterprise.integration.agent.KnowledgeIngestionClient;
import com.example.enterprise.integration.agent.MemoryAgentClient;
import com.example.enterprise.internal.ActorTicketStore.Grant;
import com.sun.net.httpserver.HttpServer;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicReference;
import okhttp3.mockwebserver.MockResponse;
import okhttp3.mockwebserver.MockWebServer;
import okhttp3.mockwebserver.RecordedRequest;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;
import org.springframework.boot.test.context.runner.ApplicationContextRunner;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;
import org.springframework.web.client.RestClient;

class InternalTokenAuthenticatorTest {

    private static final Instant NOW = Instant.parse("2026-12-08T00:00:00Z");
    private static final String CURRENT = "current-token-value";
    private static final String PREVIOUS = "previous-token-value";
    private static final Clock CLOCK = Clock.fixed(NOW, ZoneOffset.UTC);

    @Test
    void currentAndPreviousTokensFollowTheOverlapWindow() {
        Instant until = NOW.plus(Duration.ofHours(2));
        MovableClock clock = new MovableClock(NOW);
        InternalTokenAuthenticator tokens = InternalTokenAuthenticator.load(CURRENT, PREVIOUS, until(until), clock, false);
        assertTrue(tokens.accepts(CURRENT));
        clock.set(until.minusNanos(1));
        assertTrue(tokens.accepts(PREVIOUS));
        clock.set(until);
        assertFalse(tokens.accepts(PREVIOUS));
        clock.set(until.plusNanos(1));
        assertFalse(tokens.accepts(PREVIOUS));
        assertTrue(tokens.accepts(CURRENT));
        assertFalse(tokens.accepts("other-token-value"));
        assertFalse(tokens.accepts(""));
        assertFalse(tokens.accepts(null));
        assertEquals(CURRENT, tokens.outboundToken());
    }

    @Test
    void emptyCurrentTokenNeverMatches() {
        InternalTokenAuthenticator tokens = InternalTokenAuthenticator.load("", "", "", CLOCK, false);
        assertFalse(tokens.accepts(""));
        assertFalse(tokens.accepts(null));
        assertFalse(tokens.accepts(CURRENT));
    }

    @Test
    void configurationRejectsIllegalValuesWithoutEchoingThem() {
        assertRejected("AGENT_INTERNAL_TOKEN 不能为空", "", "", "", true);
        assertRejected("必须同时配置截止时间", CURRENT, PREVIOUS, "", false);
        assertRejected("必须同时配置截止时间", CURRENT, "", until(NOW.plus(Duration.ofHours(1))), false);
        assertRejected("不能超过当前时间 24 小时", CURRENT, PREVIOUS, until(NOW.plus(Duration.ofHours(24)).plusNanos(1)), false);
        InternalTokenAuthenticator.load(CURRENT, PREVIOUS, until(NOW.plus(Duration.ofHours(24))), CLOCK, false);
        assertRejected("必须晚于当前时间", CURRENT, PREVIOUS, until(NOW), false);
        assertRejected("不能与当前 Token 相同", CURRENT, CURRENT, until(NOW.plus(Duration.ofHours(1))), false);
        assertRejected("格式不合法", CURRENT + "\n", "", "", true);
        assertRejected("格式不合法", " " + CURRENT, "", "", true);
        assertRejected("必须带时区", CURRENT, PREVIOUS, "2026-12-08T01:00:00", false);
        assertRejected("格式不合法", CURRENT, PREVIOUS, "2026-12-08T01:00:00Z\n", false);
        assertRejected("过长", "x".repeat(257), "", "", true);
    }

    @Test
    void productionContextRejectsAMissingCurrentToken() {
        ApplicationContextRunner runner = new ApplicationContextRunner()
                .withInitializer(context -> context.getEnvironment().setActiveProfiles("prod"))
                .withUserConfiguration(RestClientConfig.class)
                .withPropertyValues(
                        "agent.service.base-url=http://127.0.0.1:9",
                        "agent.service.health-path=/api/v1/health",
                        "agent.service.internal-token=");
        runner.run(context -> {
            assertTrue(context.getStartupFailure() != null);
            assertTrue(causeContains(context.getStartupFailure(), "AGENT_INTERNAL_TOKEN"));
            assertFalse(causeContains(context.getStartupFailure(), "current-token-value"));
        });
    }

    @Test
    void devContextAllowsAnEmptyCurrentToken() {
        new ApplicationContextRunner()
                .withInitializer(context -> context.getEnvironment().setActiveProfiles("dev"))
                .withUserConfiguration(RestClientConfig.class)
                .withPropertyValues(
                        "agent.service.base-url=http://127.0.0.1:9",
                        "agent.service.health-path=/api/v1/health",
                        "agent.service.internal-token=")
                .run(context -> assertFalse(context.getStartupFailure() != null));
    }

    @Test
    void fiveEntrancesUseTheSharedAuthenticator() throws Exception {
        InternalTokenAuthenticator tokens = authenticator(CURRENT, PREVIOUS, until(NOW.plus(Duration.ofHours(1))));
        assertUnauthorized(fileMvc(tokens), "/internal/v1/files/" + UUID.randomUUID() + "/content", null);
        assertUnauthorized(fileMvc(tokens), "/internal/v1/files/" + UUID.randomUUID() + "/content", "");
        assertUnauthorized(fileMvc(tokens), "/internal/v1/files/" + UUID.randomUUID() + "/content", "other-token-value");
        assertUnauthorized(approvalMvc(tokens, null, null), "/internal/v1/approval-tasks/" + UUID.randomUUID(), "other-token-value");
        assertUnauthorized(contractMvc(tokens), "/internal/v1/contracts", "other-token-value");
        assertUnauthorized(knowledgeMvc(tokens), "/internal/v1/knowledge-qa/tickets/redeem", "other-token-value");
        assertUnauthorized(memoryMvc(tokens), "/internal/v1/memory/tickets/redeem", "other-token-value");

        ActorTicketStore tickets = mock(ActorTicketStore.class);
        ApprovalService approvals = mock(ApprovalService.class);
        UUID approvalId = UUID.randomUUID();
        when(tickets.consume(any())).thenReturn(java.util.Optional.of(new Grant(
                UUID.fromString("00000000-0000-4000-8000-000000000001"),
                UUID.fromString("00000000-0000-4000-8000-000000000002"))));
        when(approvals.internal(any(), any())).thenReturn(new InternalApproval(
                approvalId,
                UUID.fromString("00000000-0000-4000-8000-000000000001"),
                UUID.randomUUID(),
                UUID.randomUUID(),
                "pending",
                null,
                0,
                UUID.fromString("00000000-0000-4000-8000-000000000002"),
                null,
                null));
        Instant until = NOW.plus(Duration.ofHours(1));
        MovableClock clock = new MovableClock(NOW);
        InternalTokenAuthenticator moving = InternalTokenAuthenticator.load(CURRENT, PREVIOUS, until(until), clock, false);
        MockMvc accepted = approvalMvc(moving, approvals, tickets);
        accepted.perform(get("/internal/v1/approval-tasks/" + approvalId)
                        .header("X-Agent-Token", CURRENT)
                        .header("X-Actor-Ticket", "ticket"))
                .andExpect(status().isOk());
        accepted.perform(get("/internal/v1/approval-tasks/" + approvalId)
                        .header("X-Agent-Token", PREVIOUS)
                        .header("X-Actor-Ticket", "ticket"))
                .andExpect(status().isOk());
        clock.set(until);
        assertUnauthorized(approvalMvc(moving, approvals, tickets),
                "/internal/v1/approval-tasks/" + approvalId, PREVIOUS);
    }

    @Test
    void rejectionLogsAndResponsesDoNotContainTheToken() throws Exception {
        InternalTokenAuthenticator tokens = authenticator(CURRENT, PREVIOUS, until(NOW.plus(Duration.ofHours(1))));
        Logger logger = (Logger) LoggerFactory.getLogger(ApprovalExceptionHandler.class);
        ListAppender<ILoggingEvent> appender = new ListAppender<>();
        appender.start();
        logger.addAppender(appender);
        try {
            String body = approvalMvc(tokens, null, null)
                    .perform(get("/internal/v1/approval-tasks/" + UUID.randomUUID()).header("X-Agent-Token", "wrong-token-value"))
                    .andExpect(status().isUnauthorized())
                    .andReturn()
                    .getResponse()
                    .getContentAsString();
            assertFalse(body.contains(CURRENT));
            assertFalse(body.contains(PREVIOUS));
            assertFalse(body.contains("wrong-token-value"));
            String logs = appender.list.stream().map(ILoggingEvent::getFormattedMessage).reduce("", String::concat);
            assertFalse(logs.contains(CURRENT));
            assertFalse(logs.contains(PREVIOUS));
            assertFalse(logs.contains("wrong-token-value"));
        } finally {
            logger.detachAppender(appender);
        }
    }

    @Test
    void outboundClientsSendOnlyTheCurrentToken() throws Exception {
        AtomicReference<String> header = new AtomicReference<>();
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/", exchange -> {
            exchange.getRequestBody().readAllBytes();
            header.set(exchange.getRequestHeaders().getFirst("X-Agent-Token"));
            byte[] body = "{}".getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().add("Content-Type", "application/json");
            exchange.sendResponseHeaders(401, body.length);
            exchange.getResponseBody().write(body);
            exchange.close();
        });
        server.start();
        try {
            String base = "http://127.0.0.1:" + server.getAddress().getPort();
            AgentServiceProperties properties = properties(base);
            RestClient restClient = RestClient.builder().baseUrl(base).build();
            assertThrows(AgentServiceException.class, () -> new KnowledgeIngestionClient(restClient, properties)
                    .status(UUID.randomUUID(), UUID.randomUUID(), UUID.randomUUID()));
            assertEquals(CURRENT, header.get());
            header.set(null);
            assertThrows(Exception.class, () -> new HttpApprovalNotifier(
                    RestClientConfig.create(base, Duration.ofSeconds(2), Duration.ofSeconds(2)),
                    properties,
                    (tenant, actor) -> "ticket-value-0123456789abcdef").resume(UUID.randomUUID(), UUID.randomUUID(), UUID.randomUUID()));
            assertEquals(CURRENT, header.get());
        } finally {
            server.stop(0);
        }

        try (MockWebServer web = new MockWebServer()) {
            web.start();
            AgentServiceProperties properties = properties(web.url("/").toString());
            RestClient restClient = RestClientConfig.create(web.url("/").toString(), Duration.ofSeconds(1), Duration.ofSeconds(1));
            web.enqueue(new MockResponse().setResponseCode(404).setBody("{\"message\":\"会话不存在\"}").addHeader("Content-Type", "application/json"));
            assertThrows(AgentServiceException.class, () -> new AgentClient(
                    restClient, restClient, properties, ActorTicketStores.memory(), KnowledgeQaTicketStores.memory())
                    .readKnowledgeQaHistory(UUID.randomUUID(), UUID.randomUUID(), UUID.randomUUID(), false));
            assertEquals(CURRENT, web.takeRequest().getHeader("X-Agent-Token"));

            web.enqueue(new MockResponse().setResponseCode(401).setBody("{}").addHeader("Content-Type", "application/json"));
            RecordingMemoryTickets tickets = new RecordingMemoryTickets();
            assertThrows(AgentServiceException.class, () -> new MemoryAgentClient(restClient, properties, tickets.store())
                    .create(UUID.randomUUID(), UUID.randomUUID(), false, false, "user", "preference", "内容", null, null));
            RecordedRequest memory = web.takeRequest();
            assertEquals(CURRENT, memory.getHeader("X-Agent-Token"));
            assertFalse(memory.getHeader("X-Agent-Token").equals(PREVIOUS));
        }
    }

    private static void assertUnauthorized(MockMvc mvc, String path, String token) throws Exception {
        var request = get(path);
        if (token != null) {
            request.header("X-Agent-Token", token);
        }
        String body = mvc.perform(request.accept(MediaType.APPLICATION_JSON))
                .andExpect(status().isUnauthorized())
                .andReturn()
                .getResponse()
                .getContentAsString();
        assertFalse(body.contains(CURRENT));
        assertFalse(body.contains(PREVIOUS));
        if (token != null && !token.isEmpty()) {
            assertFalse(body.contains(token));
        }
    }

    private static MockMvc fileMvc(InternalTokenAuthenticator tokens) {
        return MockMvcBuilders.standaloneSetup(new InternalFileController(null, null, tokens))
                .setControllerAdvice(new FileExceptionHandler())
                .build();
    }

    private static MockMvc approvalMvc(InternalTokenAuthenticator tokens, ApprovalService approvals, ActorTicketStore tickets) {
        return MockMvcBuilders.standaloneSetup(new InternalApprovalController(approvals, tickets, tokens))
                .setControllerAdvice(new ApprovalExceptionHandler())
                .build();
    }

    private static MockMvc contractMvc(InternalTokenAuthenticator tokens) {
        return MockMvcBuilders.standaloneSetup(new InternalContractController(mock(ContractService.class), null, tokens))
                .setControllerAdvice(new ContractExceptionHandler())
                .build();
    }

    private static MockMvc knowledgeMvc(InternalTokenAuthenticator tokens) {
        return MockMvcBuilders.standaloneSetup(new InternalKnowledgeQaTicketController(null, tokens))
                .setControllerAdvice(new com.example.enterprise.common.response.GlobalExceptionHandler())
                .build();
    }

    private static MockMvc memoryMvc(InternalTokenAuthenticator tokens) {
        return MockMvcBuilders.standaloneSetup(new InternalMemoryTicketController(null, tokens))
                .setControllerAdvice(new com.example.enterprise.common.response.GlobalExceptionHandler())
                .build();
    }

    private static InternalTokenAuthenticator authenticator(String current, String previous, String until) {
        return InternalTokenAuthenticator.load(current, previous, until, CLOCK, false);
    }

    private static void assertRejected(String message, String current, String previous, String until, boolean production) {
        IllegalStateException failure = assertThrows(
                IllegalStateException.class,
                () -> InternalTokenAuthenticator.load(current, previous, until, CLOCK, production));
        assertTrue(failure.getMessage().contains(message));
        assertFalse(failure.getMessage().contains(CURRENT));
        assertFalse(failure.getMessage().contains(PREVIOUS));
        assertFalse(failure.getMessage().contains("\n"));
    }

    private static AgentServiceProperties properties(String base) {
        AgentServiceProperties properties = new AgentServiceProperties();
        properties.setBaseUrl(base);
        properties.setHealthPath("/api/v1/health");
        properties.setInternalToken(CURRENT);
        properties.setInternalTokenPrevious(PREVIOUS);
        properties.setInternalTokenPreviousUntil(until(Instant.now().plus(Duration.ofHours(1))));
        return properties;
    }

    private static String until(Instant instant) {
        return instant.toString();
    }

    private static final class MovableClock extends Clock {
        private Instant current;

        private MovableClock(Instant current) {
            this.current = current;
        }

        private void set(Instant current) {
            this.current = current;
        }

        @Override
        public ZoneId getZone() {
            return ZoneOffset.UTC;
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

    private static boolean causeContains(Throwable failure, String text) {
        Throwable current = failure;
        while (current != null) {
            if (current.getMessage() != null && current.getMessage().contains(text)) {
                return true;
            }
            current = current.getCause();
        }
        return false;
    }
}
