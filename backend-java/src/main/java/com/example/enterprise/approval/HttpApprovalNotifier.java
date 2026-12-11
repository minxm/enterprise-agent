package com.example.enterprise.approval;

import com.example.enterprise.config.AgentServiceProperties;
import com.example.enterprise.integration.agent.AgentServiceException;
import com.example.enterprise.internal.InternalTokenAuthenticator;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.net.SocketTimeoutException;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.context.annotation.Profile;
import org.springframework.http.MediaType;
import org.springframework.stereotype.Component;
import org.springframework.web.client.ResourceAccessException;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClientException;
import org.springframework.web.client.RestClientResponseException;

@Component
@Profile({"dev", "prod"})
public class HttpApprovalNotifier implements ApprovalNotifier {

    static final String START_PATH = "/internal/v1/contract-reviews/start";
    static final String RESUME_PATH = "/internal/v1/contract-reviews/resume";
    static final String TOKEN_HEADER = "X-Agent-Token";

    private static final ObjectMapper JSON = new ObjectMapper();

    private final RestClient client;
    private final AgentServiceProperties properties;
    private final ReviewTicketIssuer tickets;

    public HttpApprovalNotifier(
            @Qualifier("agentStreamRestClient") RestClient client,
            AgentServiceProperties properties,
            ReviewTicketIssuer tickets) {
        this.client = client;
        this.properties = properties;
        this.tickets = tickets;
    }

    @Override
    public String start(UUID tenantId, UUID requestedBy, UUID approvalId) {
        return post(START_PATH, tenantId, requestedBy, approvalId);
    }

    @Override
    public String resume(UUID tenantId, UUID requestedBy, UUID approvalId) {
        return post(RESUME_PATH, tenantId, requestedBy, approvalId);
    }

    private String currentToken() {
        try {
            return InternalTokenAuthenticator.outboundCurrent(properties);
        } catch (AgentServiceException exception) {
            throw new ApprovalException(org.springframework.http.HttpStatus.BAD_GATEWAY, "Agent 未配置");
        }
    }

    private String post(String path, UUID tenantId, UUID requestedBy, UUID approvalId) {
        String token = currentToken();
        String ticket = tickets.issue(tenantId, requestedBy);
        String required = START_PATH.equals(path) ? "approval_required" : "run_completed";
        try {
            String body = client.post()
                    .uri(path)
                    .header(TOKEN_HEADER, token)
                    .contentType(MediaType.APPLICATION_JSON)
                    .accept(MediaType.TEXT_EVENT_STREAM)
                    .body(Map.of("approvalId", approvalId, "actorTicket", ticket))
                    .retrieve()
                    .body(String.class);
            return requireEvent(body, required);
        } catch (AgentResumeException exception) {
            throw exception;
        } catch (ResourceAccessException exception) {
            throw new AgentResumeException(timedOut(exception) ? "Agent 服务超时" : "Agent 服务不可用");
        } catch (RestClientResponseException exception) {
            throw new AgentResumeException("Agent 服务返回 " + exception.getStatusCode().value());
        } catch (RestClientException exception) {
            throw new AgentResumeException("Agent 服务不可用");
        }
    }

    static String requireEvent(String body, String required) {
        List<SseEvent> events = parseEvents(body);
        if (events.isEmpty()) {
            throw new AgentResumeException("Agent 服务响应无法解析");
        }
        for (SseEvent event : events) {
            if ("run_failed".equals(event.name())) {
                throw new AgentResumeException(failedDetail(event.data()));
            }
        }
        for (SseEvent event : events) {
            if (required.equals(event.name())) {
                return body;
            }
        }
        throw new AgentResumeException("Agent 服务响应无法解析");
    }

    private static List<SseEvent> parseEvents(String body) {
        List<SseEvent> events = new ArrayList<>();
        if (body == null || body.isBlank()) {
            return events;
        }
        String name = null;
        String data = null;
        for (String raw : body.split("\\R", -1)) {
            String line = raw.stripTrailing();
            if (line.isEmpty()) {
                if (name != null) {
                    events.add(new SseEvent(name, data == null ? "" : data));
                }
                name = null;
                data = null;
                continue;
            }
            if (line.startsWith(":")) {
                continue;
            }
            if (line.startsWith("event:")) {
                name = line.substring("event:".length()).strip();
            } else if (line.startsWith("data:")) {
                data = line.substring("data:".length()).strip();
            }
        }
        if (name != null) {
            events.add(new SseEvent(name, data == null ? "" : data));
        }
        return events;
    }

    private static String failedDetail(String data) {
        if (data == null || data.isBlank()) {
            return "工作流未完成";
        }
        try {
            JsonNode node = JSON.readTree(data);
            String message = node.path("message").asText("");
            if (isPublicDetail(message)) {
                return message;
            }
        } catch (IOException exception) {
            return "工作流未完成";
        }
        return "工作流未完成";
    }

    private static boolean isPublicDetail(String message) {
        if (message == null) {
            return false;
        }
        String text = message.strip();
        if (text.isEmpty() || text.length() > 80) {
            return false;
        }
        String lower = text.toLowerCase();
        if (lower.contains("password") || lower.contains("token") || lower.contains("secret") || lower.contains("sk-")) {
            return false;
        }
        for (int index = 0; index < text.length(); index++) {
            if (text.charAt(index) < 0x20) {
                return false;
            }
        }
        return true;
    }

    private static boolean timedOut(ResourceAccessException exception) {
        Throwable cause = exception.getCause();
        if (cause instanceof SocketTimeoutException) {
            return true;
        }
        String message = exception.getMessage();
        return message != null && message.toLowerCase().contains("timed out");
    }

    private record SseEvent(String name, String data) {
    }
}
