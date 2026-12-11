package com.example.enterprise.internal;

import com.example.enterprise.common.response.ApiResponse;
import com.example.enterprise.integration.agent.AgentServiceException;
import com.example.enterprise.internal.KnowledgeQaTicketStore.Claim;
import jakarta.servlet.http.HttpServletRequest;
import java.time.Instant;
import java.util.UUID;
import com.fasterxml.jackson.annotation.JsonInclude;
import org.springframework.context.annotation.Profile;
import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * Redeems a Knowledge QA ticket. The caller cannot supply tenant, actor, or
 * permission values. Identity comes only from the stored claim.
 */
@RestController
@Profile({"dev", "prod"})
@RequestMapping("/internal/v1/knowledge-qa/tickets")
public class InternalKnowledgeQaTicketController {

    public static final String TOKEN_HEADER = "X-Agent-Token";
    public static final String TICKET_HEADER = "X-Knowledge-Qa-Ticket";

    private final KnowledgeQaTicketStore tickets;
    private final InternalTokenAuthenticator tokens;

    public InternalKnowledgeQaTicketController(KnowledgeQaTicketStore tickets, InternalTokenAuthenticator tokens) {
        this.tickets = tickets;
        this.tokens = tokens;
    }

    @GetMapping("/redeem")
    public ApiResponse<KnowledgeQaTicketView> redeem(
            @RequestHeader(value = TOKEN_HEADER, required = false) String token,
            @RequestHeader(value = TICKET_HEADER, required = false) String ticket,
            HttpServletRequest request) {
        if (!request.getParameterMap().isEmpty()) {
            throw new AgentServiceException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        if (!tokens.accepts(token) || ticket == null || ticket.isBlank()) {
            throw new AgentServiceException(HttpStatus.UNAUTHORIZED, "未认证");
        }
        Claim claim = tickets.consume(ticket)
                .orElseThrow(() -> new AgentServiceException(HttpStatus.UNAUTHORIZED, "未认证"));
        return ApiResponse.success(KnowledgeQaTicketView.from(claim));
    }

    @JsonInclude(JsonInclude.Include.NON_NULL)
    public record KnowledgeQaTicketView(
            UUID tenantId,
            UUID actorId,
            UUID conversationId,
            String action,
            boolean allowTenantRead,
            Instant expiresAt,
            UUID grantId,
            String memoryAction,
            String scope,
            String callerProof,
            String requestId) {

        static KnowledgeQaTicketView from(Claim claim) {
            return new KnowledgeQaTicketView(
                    claim.tenantId(),
                    claim.actorId(),
                    claim.conversationId(),
                    claim.action(),
                    claim.allowTenantRead(),
                    claim.expiresAt(),
                    claim.memoryGrantId(),
                    claim.memoryAction(),
                    claim.memoryScope(),
                    claim.callerProof(),
                    claim.requestId());
        }
    }
}
