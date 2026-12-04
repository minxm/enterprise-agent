package com.example.enterprise.internal;

import com.example.enterprise.common.response.ApiResponse;
import com.example.enterprise.config.AgentServiceProperties;
import com.example.enterprise.integration.agent.AgentServiceException;
import com.example.enterprise.internal.MemoryTicketStore.BoundClaim;
import com.example.enterprise.internal.MemoryTicketStore.BoundRedeem;
import com.example.enterprise.internal.MemoryTicketStore.Claim;
import jakarta.servlet.http.HttpServletRequest;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Instant;
import java.util.UUID;
import org.springframework.context.annotation.Profile;
import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * Redeems a memory ticket. The caller cannot supply tenant, actor, or
 * permission values. Identity comes only from the stored claim.
 */
@RestController
@Profile({"dev", "prod"})
@RequestMapping("/internal/v1/memory/tickets")
public class InternalMemoryTicketController {

    public static final String TOKEN_HEADER = "X-Agent-Token";
    public static final String TICKET_HEADER = "X-Memory-Ticket";

    private final MemoryTicketStore tickets;
    private final AgentServiceProperties properties;

    public InternalMemoryTicketController(MemoryTicketStore tickets, AgentServiceProperties properties) {
        this.tickets = tickets;
        this.properties = properties;
    }

    @GetMapping("/redeem")
    public ApiResponse<MemoryTicketView> redeem(
            @RequestHeader(value = TOKEN_HEADER, required = false) String token,
            @RequestHeader(value = TICKET_HEADER, required = false) String ticket,
            HttpServletRequest request) {
        if (!request.getParameterMap().isEmpty()) {
            throw new AgentServiceException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        if (!tokenMatches(token) || ticket == null || ticket.isBlank()) {
            throw new AgentServiceException(HttpStatus.UNAUTHORIZED, "未认证");
        }
        BoundRedeem bound = tickets.redeemBound(ticket);
        if (bound.kind() == BoundRedeem.Kind.REJECTED) {
            throw new AgentServiceException(HttpStatus.UNAUTHORIZED, "未认证");
        }
        if (bound.kind() == BoundRedeem.Kind.READY) {
            return ApiResponse.success(MemoryTicketView.from(bound.value()));
        }
        Claim claim = tickets.consume(ticket)
                .orElseThrow(() -> new AgentServiceException(HttpStatus.UNAUTHORIZED, "未认证"));
        return ApiResponse.success(MemoryTicketView.from(claim));
    }

    private boolean tokenMatches(String provided) {
        String expected = properties.getInternalToken() == null ? "" : properties.getInternalToken();
        byte[] expectedBytes = expected.getBytes(StandardCharsets.UTF_8);
        byte[] providedBytes = (provided == null ? "" : provided).getBytes(StandardCharsets.UTF_8);
        if (expectedBytes.length == 0 || expectedBytes.length != providedBytes.length) {
            return false;
        }
        return MessageDigest.isEqual(expectedBytes, providedBytes);
    }

    public record MemoryTicketView(
            UUID tenantId,
            UUID actorId,
            String action,
            String scope,
            boolean allowTenantRead,
            boolean allowTenantWrite,
            UUID memoryId,
            Integer expectedVersion,
            Instant expiresAt,
            UUID grantId,
            String callerProof,
            String requestId) {

        static MemoryTicketView from(Claim claim) {
            return from(claim, null, null, null);
        }

        static MemoryTicketView from(BoundClaim bound) {
            return from(bound.claim(), bound.grantId(), bound.callerProof(), bound.requestId());
        }

        private static MemoryTicketView from(Claim claim, UUID grantId, String callerProof, String requestId) {
            return new MemoryTicketView(
                    claim.tenantId(),
                    claim.actorId(),
                    claim.action(),
                    claim.scope(),
                    claim.allowTenantRead(),
                    claim.allowTenantWrite(),
                    claim.memoryId(),
                    claim.expectedVersion(),
                    claim.expiresAt(),
                    grantId,
                    callerProof,
                    requestId);
        }
    }
}
