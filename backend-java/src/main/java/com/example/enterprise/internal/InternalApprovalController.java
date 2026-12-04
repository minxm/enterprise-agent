package com.example.enterprise.internal;

import com.example.enterprise.approval.ApprovalException;
import com.example.enterprise.approval.ApprovalService;
import com.example.enterprise.approval.ApprovalViews.InternalApproval;
import com.example.enterprise.common.response.ApiResponse;
import com.example.enterprise.config.AgentServiceProperties;
import com.example.enterprise.identity.TenantContext;
import com.example.enterprise.internal.ActorTicketStore.Grant;
import jakarta.servlet.http.HttpServletRequest;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.UUID;
import org.springframework.context.annotation.Profile;
import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * Read-only approval lookup for the agent runtime. The ticket supplies the
 * tenant. Query values and request headers cannot choose a tenant or a thread.
 */
@RestController
@Profile({"dev", "prod"})
@RequestMapping("/internal/v1/approval-tasks")
public class InternalApprovalController {

    static final String TOKEN_HEADER = "X-Agent-Token";
    static final String TICKET_HEADER = "X-Actor-Ticket";

    private final ApprovalService approvals;
    private final ActorTicketStore tickets;
    private final AgentServiceProperties properties;

    public InternalApprovalController(
            ApprovalService approvals, ActorTicketStore tickets, AgentServiceProperties properties) {
        this.approvals = approvals;
        this.tickets = tickets;
        this.properties = properties;
    }

    @GetMapping("/{approvalId}")
    public ApiResponse<InternalApproval> get(
            @PathVariable UUID approvalId,
            @RequestHeader(value = TOKEN_HEADER, required = false) String token,
            @RequestHeader(value = TICKET_HEADER, required = false) String ticket,
            HttpServletRequest request) {
        if (request.getParameterMap().size() > 0) {
            throw new ApprovalException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        if (!tokenMatches(token)) {
            throw new ApprovalException(HttpStatus.UNAUTHORIZED, "未认证");
        }
        Grant grant = tickets.consume(ticket)
                .orElseThrow(() -> new ApprovalException(HttpStatus.UNAUTHORIZED, "未认证"));
        TenantContext.set(grant.tenantId());
        try {
            return ApiResponse.success(approvals.internal(grant.tenantId(), approvalId));
        } finally {
            TenantContext.clear();
        }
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
}
