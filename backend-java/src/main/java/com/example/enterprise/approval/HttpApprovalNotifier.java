package com.example.enterprise.approval;

import com.example.enterprise.config.AgentServiceProperties;
import java.util.Map;
import java.util.UUID;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.context.annotation.Profile;
import org.springframework.http.MediaType;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClientException;

@Component
@Profile({"dev", "prod"})
public class HttpApprovalNotifier implements ApprovalNotifier {

    static final String START_PATH = "/internal/v1/contract-reviews/start";
    static final String RESUME_PATH = "/internal/v1/contract-reviews/resume";
    static final String TOKEN_HEADER = "X-Agent-Token";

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

    private String post(String path, UUID tenantId, UUID requestedBy, UUID approvalId) {
        String token = properties.getInternalToken() == null ? "" : properties.getInternalToken().trim();
        if (token.isEmpty()) {
            throw new ApprovalException(org.springframework.http.HttpStatus.BAD_GATEWAY, "Agent 未配置");
        }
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
            if (body == null || body.contains("event: run_failed") || !body.contains("event: " + required)) {
                throw new ApprovalException(org.springframework.http.HttpStatus.BAD_GATEWAY, "Agent 服务响应无法解析");
            }
            return body;
        } catch (ApprovalException exception) {
            throw exception;
        } catch (RestClientException exception) {
            throw new ApprovalException(org.springframework.http.HttpStatus.BAD_GATEWAY, "Agent 服务不可用");
        }
    }
}
