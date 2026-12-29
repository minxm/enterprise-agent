package com.example.enterprise.integration.agent;

import com.example.enterprise.agentgateway.ConfirmCandidatePayload;
import com.example.enterprise.agentgateway.ExtractMemoryPayload;
import com.example.enterprise.agentgateway.MemoryCandidatePage;
import com.example.enterprise.agentgateway.MemoryCandidateView;
import com.example.enterprise.agentgateway.MemoryPage;
import com.example.enterprise.agentgateway.MemoryView;
import com.example.enterprise.common.request.RequestIds;
import com.example.enterprise.config.AgentServiceProperties;
import com.example.enterprise.internal.InternalTokenAuthenticator;
import com.example.enterprise.config.MemoryAuthorizationMode;
import com.example.enterprise.config.MemoryAuthorizationProperties;
import com.example.enterprise.internal.InternalMemoryTicketController;
import com.example.enterprise.internal.MemoryTicketStore;
import com.example.enterprise.internal.auth.AuthorizationGrantWriter;
import org.springframework.beans.factory.ObjectProvider;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.ConnectException;
import java.net.NoRouteToHostException;
import java.net.SocketTimeoutException;
import java.net.UnknownHostException;
import java.net.http.HttpConnectTimeoutException;
import java.net.http.HttpTimeoutException;
import java.time.Instant;
import java.util.UUID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClientException;
import org.springframework.web.util.UriBuilder;

@Component
public class MemoryAgentClient {

    private static final Logger log = LoggerFactory.getLogger(MemoryAgentClient.class);
    private static final String INTERNAL_TOKEN_HEADER = "X-Agent-Token";

    private final RestClient agentRestClient;
    private final RestClient extractRestClient;
    private final AgentServiceProperties properties;
    private final MemoryTicketStore tickets;
    private final MemoryAuthorizationMode mode;
    private final AuthorizationGrantWriter grants;

    @Autowired
    public MemoryAgentClient(
            @Qualifier("agentRestClient") RestClient agentRestClient,
            @Qualifier("agentStreamRestClient") RestClient agentStreamRestClient,
            AgentServiceProperties properties,
            MemoryAuthorizationProperties authorization,
            MemoryTicketStore tickets,
            ObjectProvider<AuthorizationGrantWriter> grants) {
        this(
                agentRestClient,
                agentStreamRestClient,
                properties,
                tickets,
                authorization.getAuthorizationMode(),
                grants.getIfAvailable());
    }

    public MemoryAgentClient(
            RestClient agentRestClient,
            AgentServiceProperties properties,
            MemoryTicketStore tickets) {
        this(agentRestClient, agentRestClient, properties, tickets, MemoryAuthorizationMode.LEGACY, null);
    }

    public MemoryAgentClient(
            RestClient agentRestClient,
            AgentServiceProperties properties,
            MemoryTicketStore tickets,
            MemoryAuthorizationMode mode,
            AuthorizationGrantWriter grants) {
        this(agentRestClient, agentRestClient, properties, tickets, mode, grants);
    }

    public MemoryAgentClient(
            RestClient agentRestClient,
            RestClient extractRestClient,
            AgentServiceProperties properties,
            MemoryTicketStore tickets,
            MemoryAuthorizationMode mode,
            AuthorizationGrantWriter grants) {
        if (mode == null) {
            throw new IllegalStateException("必须明确配置 memory 授权模式");
        }
        if (mode == MemoryAuthorizationMode.GRANT && grants == null) {
            throw new IllegalStateException("grant 模式缺少 AuthorizationGrantWriter，不能回退旧授权");
        }
        this.agentRestClient = agentRestClient;
        this.extractRestClient = extractRestClient == null ? agentRestClient : extractRestClient;
        this.properties = properties;
        this.tickets = tickets;
        this.mode = mode;
        this.grants = mode == MemoryAuthorizationMode.GRANT ? grants : null;
    }

    public MemoryView create(
            UUID tenantId,
            UUID actorId,
            boolean allowTenantRead,
            boolean allowTenantWrite,
            String scope,
            String memoryType,
            String content,
            Instant expiresAt,
            UUID sourceConversationId) {
        String action;
        boolean read;
        boolean write;
        if ("user".equals(scope)) {
            action = MemoryTicketStore.ACTION_CREATE_USER;
            read = false;
            write = false;
        } else if ("tenant".equals(scope)) {
            if (!allowTenantWrite) {
                throw new AgentServiceException(HttpStatus.FORBIDDEN, "无权管理租户记忆");
            }
            action = MemoryTicketStore.ACTION_CREATE_TENANT;
            read = allowTenantRead;
            write = true;
        } else {
            throw new AgentServiceException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        String ticket = openTicket(tenantId, actorId, action, scope, read, write, null, null);
        try {
            MemoryCreatePayload body = new MemoryCreatePayload(
                    scope, memoryType, content, expiresAt, sourceConversationId);
            return exchange("POST", properties.getMemoryPath(), body, null, ticket, MemoryView.class);
        } finally {
            revokeQuietly(ticket);
        }
    }

    public MemoryPage list(
            UUID tenantId,
            UUID actorId,
            boolean allowTenantRead,
            boolean allowTenantWrite,
            String scope,
            String memoryType,
            String status,
            boolean includeExpired) {
        String action;
        String boundScope;
        boolean read;
        boolean write;
        if ("tenant".equals(scope)) {
            if (!allowTenantRead) {
                throw new AgentServiceException(HttpStatus.FORBIDDEN, "无权读取租户记忆");
            }
            action = MemoryTicketStore.ACTION_LIST_TENANT;
            boundScope = "tenant";
            read = true;
            write = false;
        } else if ("user".equals(scope)) {
            action = MemoryTicketStore.ACTION_LIST_USER;
            boundScope = "user";
            read = false;
            write = false;
        } else if (scope == null && allowTenantRead) {
            action = MemoryTicketStore.ACTION_LIST_VISIBLE;
            boundScope = null;
            read = true;
            write = false;
        } else if (scope == null) {
            action = MemoryTicketStore.ACTION_LIST_USER;
            boundScope = "user";
            read = false;
            write = false;
        } else {
            throw new AgentServiceException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        String ticket = openTicket(tenantId, actorId, action, boundScope, read, write, null, null);
        try {
            String queryScope = boundScope;
            return exchange(
                    "GET",
                    properties.getMemoryPath(),
                    null,
                    builder -> builder
                            .queryParamIfPresent("scope", optional(queryScope))
                            .queryParamIfPresent("memory_type", optional(memoryType))
                            .queryParamIfPresent("status", optional(status))
                            .queryParam("include_expired", includeExpired),
                    ticket,
                    MemoryPage.class);
        } finally {
            revokeQuietly(ticket);
        }
    }

    public MemoryView get(
            UUID tenantId,
            UUID actorId,
            boolean allowTenantRead,
            boolean allowTenantWrite,
            UUID memoryId) {
        String ticket = openTicket(
                tenantId,
                actorId,
                MemoryTicketStore.ACTION_GET,
                null,
                allowTenantRead,
                allowTenantWrite,
                memoryId,
                null);
        try {
            return exchange(
                    "GET",
                    properties.getMemoryPath() + "/" + memoryId,
                    null,
                    null,
                    ticket,
                    MemoryView.class);
        } finally {
            revokeQuietly(ticket);
        }
    }

    public MemoryView update(
            UUID tenantId,
            UUID actorId,
            boolean allowTenantRead,
            boolean allowTenantWrite,
            UUID memoryId,
            int expectedVersion,
            String content,
            Instant expiresAt) {
        String ticket = mutationTicket(
                tenantId, actorId, MemoryTicketStore.ACTION_UPDATE,
                allowTenantRead, allowTenantWrite, memoryId, expectedVersion);
        try {
            return exchange(
                    "PUT",
                    properties.getMemoryPath() + "/" + memoryId,
                    new MemoryUpdatePayload(expectedVersion, content, expiresAt),
                    null,
                    ticket,
                    MemoryView.class);
        } finally {
            revokeQuietly(ticket);
        }
    }

    public MemoryView archive(
            UUID tenantId,
            UUID actorId,
            boolean allowTenantRead,
            boolean allowTenantWrite,
            UUID memoryId,
            int expectedVersion) {
        String ticket = mutationTicket(
                tenantId, actorId, MemoryTicketStore.ACTION_ARCHIVE,
                allowTenantRead, allowTenantWrite, memoryId, expectedVersion);
        try {
            return exchange(
                    "POST",
                    properties.getMemoryPath() + "/" + memoryId + "/archive",
                    new MemoryVersionPayload(expectedVersion),
                    null,
                    ticket,
                    MemoryView.class);
        } finally {
            revokeQuietly(ticket);
        }
    }

    public MemoryView delete(
            UUID tenantId,
            UUID actorId,
            boolean allowTenantRead,
            boolean allowTenantWrite,
            UUID memoryId,
            int expectedVersion) {
        String ticket = mutationTicket(
                tenantId, actorId, MemoryTicketStore.ACTION_DELETE,
                allowTenantRead, allowTenantWrite, memoryId, expectedVersion);
        try {
            return exchange(
                    "DELETE",
                    properties.getMemoryPath() + "/" + memoryId,
                    new MemoryVersionPayload(expectedVersion),
                    null,
                    ticket,
                    MemoryView.class);
        } finally {
            revokeQuietly(ticket);
        }
    }

    public MemoryCandidatePage listCandidates(
            UUID tenantId,
            UUID actorId,
            boolean allowTenantRead,
            boolean allowTenantWrite,
            String scope) {
        String action;
        String boundScope;
        boolean read;
        if ("tenant".equals(scope)) {
            if (!allowTenantRead) {
                throw new AgentServiceException(HttpStatus.FORBIDDEN, "无权读取租户记忆");
            }
            action = MemoryTicketStore.ACTION_LIST_TENANT;
            boundScope = "tenant";
            read = true;
        } else if ("user".equals(scope)) {
            action = MemoryTicketStore.ACTION_LIST_USER;
            boundScope = "user";
            read = false;
        } else if (scope == null && allowTenantRead) {
            action = MemoryTicketStore.ACTION_LIST_VISIBLE;
            boundScope = null;
            read = true;
        } else if (scope == null) {
            action = MemoryTicketStore.ACTION_LIST_USER;
            boundScope = "user";
            read = false;
        } else {
            throw new AgentServiceException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        String ticket = openTicket(tenantId, actorId, action, boundScope, read, false, null, null);
        try {
            String queryScope = boundScope;
            return exchange(
                    "GET",
                    "/internal/v1/memory-candidates",
                    null,
                    builder -> builder.queryParamIfPresent("scope", optional(queryScope)),
                    ticket,
                    MemoryCandidatePage.class);
        } finally {
            revokeQuietly(ticket);
        }
    }

    public MemoryCandidateView getCandidate(
            UUID tenantId,
            UUID actorId,
            boolean allowTenantRead,
            boolean allowTenantWrite,
            UUID candidateId) {
        String ticket = openTicket(
                tenantId,
                actorId,
                MemoryTicketStore.ACTION_GET,
                null,
                allowTenantRead,
                allowTenantWrite,
                candidateId,
                null);
        try {
            return exchange(
                    "GET",
                    "/internal/v1/memory-candidates/" + candidateId,
                    null,
                    null,
                    ticket,
                    MemoryCandidateView.class);
        } finally {
            revokeQuietly(ticket);
        }
    }

    public MemoryCandidatePage extract(
            UUID tenantId,
            UUID actorId,
            boolean allowTenantRead,
            boolean allowTenantWrite,
            String scope,
            ExtractMemoryPayload payload) {
        String action;
        boolean read;
        boolean write;
        if ("user".equals(scope)) {
            action = MemoryTicketStore.ACTION_CANDIDATE_CREATE_USER;
            read = false;
            write = false;
        } else if ("tenant".equals(scope)) {
            if (!allowTenantWrite) {
                throw new AgentServiceException(HttpStatus.FORBIDDEN, "无权管理租户记忆");
            }
            action = MemoryTicketStore.ACTION_CANDIDATE_CREATE_TENANT;
            read = allowTenantRead;
            write = true;
        } else {
            throw new AgentServiceException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        String ticket = openTicket(tenantId, actorId, action, scope, read, write, null, null);
        try {
            return exchange(
                    extractRestClient,
                    "POST",
                    "/internal/v1/memory-candidates/extract",
                    payload,
                    null,
                    ticket,
                    MemoryCandidatePage.class);
        } finally {
            revokeQuietly(ticket);
        }
    }

    public MemoryView confirmCandidate(
            UUID tenantId,
            UUID actorId,
            boolean allowTenantRead,
            boolean allowTenantWrite,
            MemoryCandidateView candidate,
            int expectedVersion,
            String content) {
        String action;
        boolean read;
        boolean write;
        if ("user".equals(candidate.scope())) {
            action = MemoryTicketStore.ACTION_CONFIRM_USER;
            read = false;
            write = false;
        } else if ("tenant".equals(candidate.scope())) {
            if (!allowTenantWrite) {
                throw new AgentServiceException(HttpStatus.FORBIDDEN, "无权管理租户记忆");
            }
            action = MemoryTicketStore.ACTION_CONFIRM_TENANT;
            read = allowTenantRead;
            write = true;
        } else {
            throw new AgentServiceException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        String ticket = openTicket(
                tenantId, actorId, action, candidate.scope(), read, write, candidate.id(), expectedVersion);
        try {
            return exchange(
                    "POST",
                    "/internal/v1/memory-candidates/" + candidate.id() + "/confirm",
                    new ConfirmCandidatePayload(expectedVersion, content),
                    null,
                    ticket,
                    MemoryView.class);
        } finally {
            revokeQuietly(ticket);
        }
    }

    public MemoryCandidateView rejectCandidate(
            UUID tenantId,
            UUID actorId,
            boolean allowTenantRead,
            boolean allowTenantWrite,
            UUID candidateId,
            int expectedVersion) {
        String ticket = mutationTicket(
                tenantId,
                actorId,
                MemoryTicketStore.ACTION_UPDATE,
                allowTenantRead,
                allowTenantWrite,
                candidateId,
                expectedVersion);
        try {
            return exchange(
                    "POST",
                    "/internal/v1/memory-candidates/" + candidateId + "/reject",
                    new MemoryVersionPayload(expectedVersion),
                    null,
                    ticket,
                    MemoryCandidateView.class);
        } finally {
            revokeQuietly(ticket);
        }
    }

    private String mutationTicket(
            UUID tenantId,
            UUID actorId,
            String action,
            boolean allowTenantRead,
            boolean allowTenantWrite,
            UUID memoryId,
            int expectedVersion) {
        return openTicket(
                tenantId,
                actorId,
                action,
                null,
                allowTenantRead,
                allowTenantWrite,
                memoryId,
                expectedVersion);
    }

    private String openTicket(
            UUID tenantId,
            UUID actorId,
            String action,
            String scope,
            boolean allowTenantRead,
            boolean allowTenantWrite,
            UUID memoryId,
            Integer expectedVersion) {
        if (mode == MemoryAuthorizationMode.LEGACY) {
            return tickets.issue(
                    tenantId, actorId, action, scope, allowTenantRead, allowTenantWrite, memoryId, expectedVersion);
        }
        boolean write = MemoryTicketStore.ACTION_GET.equals(action) ? false : allowTenantWrite;
        return MemoryGrantIssuer.open(
                grants,
                tickets,
                RequestIds.current().orElseGet(RequestIds::newId),
                tenantId,
                actorId,
                action,
                scope,
                allowTenantRead,
                write,
                memoryId,
                expectedVersion);
    }

    private <T> T exchange(
            String method,
            String path,
            Object body,
            java.util.function.Function<UriBuilder, UriBuilder> query,
            String memoryTicket,
            Class<T> type) {
        return exchange(agentRestClient, method, path, body, query, memoryTicket, type);
    }

    private <T> T exchange(
            RestClient client,
            String method,
            String path,
            Object body,
            java.util.function.Function<UriBuilder, UriBuilder> query,
            String memoryTicket,
            Class<T> type) {
        String token = InternalTokenAuthenticator.outboundCurrent(properties);
        try {
            var spec = client.method(org.springframework.http.HttpMethod.valueOf(method))
                    .uri(builder -> {
                        builder.path(path);
                        if (query != null) {
                            query.apply(builder);
                        }
                        return builder.build();
                    })
                    .header(RequestIds.HEADER, RequestIds.current().orElseGet(RequestIds::newId))
                    .header(INTERNAL_TOKEN_HEADER, token)
                    .header(InternalMemoryTicketController.TICKET_HEADER, memoryTicket);
            if (body != null) {
                spec = spec.body(body);
            }
            return spec.exchange((request, response) -> {
                        int status = response.getStatusCode().value();
                        if (!response.getStatusCode().is2xxSuccessful()) {
                            discard(response.getBody());
                            throw mapped(status);
                        }
                        T parsed = response.bodyTo(type);
                        if (parsed == null) {
                            throw new AgentServiceException(HttpStatus.BAD_GATEWAY, "Agent 服务响应无法解析");
                        }
                        return parsed;
                    });
        } catch (AgentServiceException exception) {
            throw exception;
        } catch (RestClientException exception) {
            if (exception.getCause() instanceof AgentServiceException agentFailure) {
                throw agentFailure;
            }
            throw mapTransportFailure(exception);
        }
    }

    private void revokeQuietly(String ticket) {
        try {
            tickets.revoke(ticket);
        } catch (RuntimeException exception) {
            log.warn("memory ticket revoke failed error={}", exception.getClass().getSimpleName());
        }
    }

    private static java.util.Optional<String> optional(String value) {
        if (value == null || value.isBlank()) {
            return java.util.Optional.empty();
        }
        return java.util.Optional.of(value);
    }

    private static AgentServiceException mapped(int status) {
        // Python's 401 is the internal hop: the shared service token or the
        // one-time memory ticket was rejected. The browser user is already
        // authenticated before this call, so this must not become a user 401.
        if (status == 401) {
            return new AgentServiceException(HttpStatus.BAD_GATEWAY, "Agent 服务认证失败");
        }
        if (status == 403) {
            return new AgentServiceException(HttpStatus.FORBIDDEN, "无权访问租户记忆");
        }
        if (status == 404) {
            return new AgentServiceException(HttpStatus.NOT_FOUND, "记忆不存在");
        }
        if (status == 409) {
            return new AgentServiceException(HttpStatus.CONFLICT, "记忆版本冲突");
        }
        if (status == 400 || status == 422) {
            return new AgentServiceException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        if (status == 503) {
            return new AgentServiceException(HttpStatus.SERVICE_UNAVAILABLE, "Agent 服务不可用");
        }
        return new AgentServiceException(HttpStatus.BAD_GATEWAY, "Agent 服务返回异常状态");
    }

    private static void discard(InputStream body) {
        if (body == null) {
            return;
        }
        try (InputStream source = body) {
            source.transferTo(OutputStream.nullOutputStream());
        } catch (IOException ignored) {
            // The error body is never logged or returned.
        }
    }

    private static AgentServiceException mapTransportFailure(RestClientException exception) {
        if (isConnectivityFailure(exception)) {
            return new AgentServiceException(HttpStatus.SERVICE_UNAVAILABLE, "Agent 服务不可用", exception);
        }
        Throwable current = exception;
        while (current != null) {
            if (current instanceof SocketTimeoutException || current instanceof HttpTimeoutException) {
                return new AgentServiceException(HttpStatus.GATEWAY_TIMEOUT, "Agent 服务响应超时", exception);
            }
            current = current.getCause();
        }
        return new AgentServiceException(HttpStatus.BAD_GATEWAY, "Agent 服务响应无法解析", exception);
    }

    private static boolean isConnectivityFailure(Throwable exception) {
        Throwable current = exception;
        while (current != null) {
            if (current instanceof ConnectException
                    || current instanceof UnknownHostException
                    || current instanceof NoRouteToHostException
                    || current instanceof HttpConnectTimeoutException) {
                return true;
            }
            if (current instanceof SocketTimeoutException timeout
                    && timeout.getMessage() != null
                    && timeout.getMessage().toLowerCase().contains("connect")) {
                return true;
            }
            current = current.getCause();
        }
        return false;
    }
}
