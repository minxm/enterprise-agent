package com.example.enterprise.integration.agent;

import com.example.enterprise.common.request.RequestIds;
import com.example.enterprise.config.AgentServiceProperties;
import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import java.util.UUID;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClientException;

@Component
public class KnowledgeIngestionClient {

    static final String TOKEN_HEADER = "X-Agent-Token";
    static final String TENANT_HEADER = "X-Knowledge-Tenant";
    static final String CONTRACT_HEADER = "X-Knowledge-Contract";
    static final String FILE_HEADER = "X-Knowledge-File";

    private final RestClient agentRestClient;
    private final AgentServiceProperties properties;

    public KnowledgeIngestionClient(
            @Qualifier("agentRestClient") RestClient agentRestClient,
            AgentServiceProperties properties) {
        this.agentRestClient = agentRestClient;
        this.properties = properties;
    }

    public AgentKnowledgeStatus start(String ticket, UUID fileId, UUID contractId) {
        String token = requiredToken();
        try {
            return agentRestClient.post()
                    .uri(properties.getKnowledgeIngestionPath())
                    .header(RequestIds.HEADER, RequestIds.current().orElseGet(RequestIds::newId))
                    .header(TOKEN_HEADER, token)
                    .contentType(MediaType.APPLICATION_JSON)
                    .body(new StartRequest(ticket, fileId, contractId))
                    .exchange((request, response) -> readStatus(response.getStatusCode().value(), response.bodyTo(AgentKnowledgeStatus.class), fileId));
        } catch (AgentServiceException exception) {
            throw exception;
        } catch (RestClientException exception) {
            throw new AgentServiceException(HttpStatus.BAD_GATEWAY, "知识入库暂时不可用");
        }
    }

    public AgentKnowledgeStatus status(UUID tenantId, UUID contractId, UUID fileId) {
        String token = requiredToken();
        try {
            return agentRestClient.get()
                    .uri(properties.getKnowledgeIngestionStatusPath(), fileId)
                    .header(RequestIds.HEADER, RequestIds.current().orElseGet(RequestIds::newId))
                    .header(TOKEN_HEADER, token)
                    .header(TENANT_HEADER, tenantId.toString())
                    .header(CONTRACT_HEADER, contractId.toString())
                    .header(FILE_HEADER, fileId.toString())
                    .exchange((request, response) -> readStatus(response.getStatusCode().value(), response.bodyTo(AgentKnowledgeStatus.class), fileId));
        } catch (AgentServiceException exception) {
            throw exception;
        } catch (RestClientException exception) {
            throw new AgentServiceException(HttpStatus.BAD_GATEWAY, "知识入库暂时不可用");
        }
    }

    private String requiredToken() {
        String token = properties.getInternalToken();
        if (token == null || token.isBlank()) {
            throw new AgentServiceException(HttpStatus.SERVICE_UNAVAILABLE, "Agent 服务认证未配置");
        }
        return token;
    }

    private static AgentKnowledgeStatus readStatus(int status, AgentKnowledgeStatus body, UUID fileId) {
        if (status == 503) {
            throw new AgentServiceException(HttpStatus.SERVICE_UNAVAILABLE, "知识入库尚未装配");
        }
        if (status == 401) {
            throw new AgentServiceException(HttpStatus.BAD_GATEWAY, "知识服务认证失败");
        }
        if (status < 200 || status >= 300) {
            throw new AgentServiceException(HttpStatus.BAD_GATEWAY, "知识入库暂时不可用");
        }
        if (body == null || body.fileId() == null || !fileId.equals(body.fileId()) || body.knowledgeStatus() == null) {
            throw new AgentServiceException(HttpStatus.BAD_GATEWAY, "知识入库响应无法解析");
        }
        return body;
    }

    public record StartRequest(String ticket, UUID fileId, UUID contractId) {
    }

    @JsonIgnoreProperties(ignoreUnknown = true)
    public record AgentKnowledgeStatus(
            UUID fileId,
            UUID contractId,
            String knowledgeStatus,
            String stage,
            String error,
            UUID documentId,
            int attempt) {
    }
}
