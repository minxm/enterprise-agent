package com.example.enterprise.approval;

import com.example.enterprise.auth.AuthenticatedUser;
import com.example.enterprise.common.request.RequestIds;
import com.example.enterprise.common.response.ApiResponse;
import com.example.enterprise.approval.ApprovalViews.ApprovalView;
import com.example.enterprise.approval.ApprovalViews.ApprovalCenterView;
import com.example.enterprise.approval.ApprovalViews.AuditView;
import com.example.enterprise.contract.ContractException;
import com.example.enterprise.integration.agent.AgentServiceException;
import com.fasterxml.jackson.databind.JsonNode;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.context.annotation.Profile;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

@RestController
@Profile({"dev", "prod"})
@RequestMapping("/api/v1/approval-tasks")
public class ApprovalController {

    private static final Logger log = LoggerFactory.getLogger(ApprovalController.class);

    private static final List<String> REJECTED_FIELDS = List.of(
            "tenantId", "tenant_id", "threadId", "thread_id", "status", "decision",
            "requestedBy", "decidedBy", "approved");

    private final ApprovalService approvals;
    private final ApprovalNotifier notifier;

    public ApprovalController(ApprovalService approvals, ApprovalNotifier notifier) {
        this.approvals = approvals;
        this.notifier = notifier;
    }

    @PostMapping
    public ApiResponse<ApprovalView> create(@RequestBody JsonNode body) {
        rejectAuthority(body);
        ApprovalView view = approvals.create(currentUser(), uuid(body, "contractId", true), uuid(body, "conversationId", false));
        return ApiResponse.success(view);
    }

    @GetMapping
    public ApiResponse<List<ApprovalView>> list(@RequestParam Map<String, String> query) {
        if (query.containsKey("tenantId") || query.containsKey("tenant_id") || query.containsKey("threadId")) {
            throw new ApprovalException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        if (query.size() > 1 || (query.size() == 1 && !query.containsKey("status"))) {
            throw new ApprovalException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        if (!"pending".equals(query.getOrDefault("status", "pending"))) {
            throw new ApprovalException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        return ApiResponse.success(approvals.listPending(currentUser()));
    }

    @GetMapping(params = "status=all")
    public ApiResponse<List<ApprovalCenterView>> center(@RequestParam Map<String, String> query) {
        if (query.size() != 1 || !query.containsKey("status")) {
            throw new ApprovalException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        return ApiResponse.success(approvals.listCenter(currentUser()));
    }

    @GetMapping("/{approvalId}")
    public ApiResponse<ApprovalView> get(@PathVariable UUID approvalId) {
        return ApiResponse.success(approvals.get(currentUser(), approvalId));
    }

    @GetMapping("/{approvalId}/audits")
    public ApiResponse<List<AuditView>> audits(@PathVariable UUID approvalId) {
        return ApiResponse.success(approvals.audits(currentUser(), approvalId));
    }

    @PostMapping(value = "/{approvalId}/run", produces = "text/event-stream")
    public void run(@PathVariable UUID approvalId, HttpServletResponse response) {
        boolean executionStarted = false;
        boolean executionPersisted = false;
        AuthenticatedUser user = null;
        try {
            user = currentUser();
            ApprovalView view = approvals.requireRunnable(user, approvalId);
            approvals.recordExecutionStarted(user, approvalId);
            executionStarted = true;
            String events = notify("start", view);
            approvals.recordReviewEvent(user, view.approvalId(), events);
            executionPersisted = true;
            writeSse(response, events);
        } catch (ApprovalException exception) {
            recordRunFailure(user, approvalId, executionStarted && !executionPersisted);
            writeStreamFailure(response, exception.status().value(), exception.getMessage());
        } catch (ContractException exception) {
            recordRunFailure(user, approvalId, executionStarted && !executionPersisted);
            writeStreamFailure(response, exception.status().value(), exception.getMessage());
        } catch (AgentServiceException exception) {
            recordRunFailure(user, approvalId, executionStarted && !executionPersisted);
            String message = exception.getMessage() == null ? "Agent 服务不可用" : exception.getMessage();
            writeStreamFailure(response, exception.getStatus().value(), message);
        } catch (RuntimeException exception) {
            recordRunFailure(user, approvalId, executionStarted && !executionPersisted);
            log.warn("Approval run failed unexpectedly");
            writeStreamFailure(response, HttpStatus.BAD_GATEWAY.value(), "审查流程无法完成");
        }
    }

    @PostMapping("/{approvalId}/approve")
    public ApiResponse<ApprovalView> approve(@PathVariable UUID approvalId, @RequestBody JsonNode body) {
        ApprovalView view = decision(approvalId, body, true);
        resumeSaved(view);
        return ApiResponse.success(view);
    }

    @PostMapping("/{approvalId}/reject")
    public ApiResponse<ApprovalView> reject(@PathVariable UUID approvalId, @RequestBody JsonNode body) {
        ApprovalView view = decision(approvalId, body, false);
        resumeSaved(view);
        return ApiResponse.success(view);
    }

    @PostMapping(value = "/{approvalId}/resume", produces = "text/event-stream")
    public void resume(@PathVariable UUID approvalId, HttpServletResponse response) {
        AuthenticatedUser user = null;
        boolean resumeStarted = false;
        boolean resumePersisted = false;
        try {
            user = currentUser();
            ApprovalView view = approvals.requireDecided(user, approvalId);
            resumeStarted = true;
            String events = notify("resume", view);
            approvals.recordWorkflowEvents(user, approvalId, events);
            resumePersisted = true;
            writeSse(response, events);
        } catch (ApprovalException exception) {
            recordResumeFailure(user, approvalId, resumeStarted && !resumePersisted);
            writeStreamFailure(response, exception.status().value(), exception.getMessage());
        } catch (ContractException exception) {
            recordResumeFailure(user, approvalId, resumeStarted && !resumePersisted);
            writeStreamFailure(response, exception.status().value(), exception.getMessage());
        } catch (AgentServiceException exception) {
            recordResumeFailure(user, approvalId, resumeStarted && !resumePersisted);
            String message = exception.getMessage() == null ? "Agent 服务不可用" : exception.getMessage();
            writeStreamFailure(response, exception.getStatus().value(), message);
        } catch (RuntimeException exception) {
            recordResumeFailure(user, approvalId, resumeStarted && !resumePersisted);
            log.warn("Approval resume failed unexpectedly");
            writeStreamFailure(response, HttpStatus.BAD_GATEWAY.value(), "工作流恢复失败");
        }
    }

    private ApprovalView decision(UUID approvalId, JsonNode body, boolean approve) {
        rejectAuthority(body);
        int version = version(body);
        String reason = text(body, "reason");
        AuthenticatedUser user = currentUser();
        if (approve) {
            return approvals.approve(user, approvalId, version, reason);
        }
        return approvals.reject(user, approvalId, version, reason);
    }

    private void resumeSaved(ApprovalView view) {
        try {
            AuthenticatedUser user = currentUser();
            String events = notifier.resume(user.tenantId(), view.requestedBy(), view.approvalId());
            approvals.recordWorkflowEvents(user, view.approvalId(), events);
        } catch (AgentResumeException exception) {
            recordResumeFailure(currentUser(), view.approvalId(), true);
            throw new SavedDecisionResumeException(view, exception.detail());
        } catch (RuntimeException exception) {
            recordResumeFailure(currentUser(), view.approvalId(), true);
            throw new SavedDecisionResumeException(view, "工作流恢复失败");
        }
    }

    private void recordRunFailure(AuthenticatedUser user, UUID approvalId, boolean started) {
        if (!started || user == null) {
            return;
        }
        try {
            approvals.recordExecutionFailed(user, approvalId);
        } catch (RuntimeException exception) {
            log.warn("Unable to persist approval execution failure marker");
        }
    }

    private void recordResumeFailure(AuthenticatedUser user, UUID approvalId, boolean started) {
        if (user == null || !started) {
            return;
        }
        try {
            approvals.recordExecutionResumeFailed(user, approvalId);
        } catch (RuntimeException exception) {
            log.warn("Unable to persist approval resume failure marker");
        }
    }

    private String notify(String action, ApprovalView view) {
        try {
            AuthenticatedUser user = currentUser();
            if ("start".equals(action)) {
                if (view.fileId() != null && approvals.isMultiAgent(user, view.approvalId())) {
                    return notifier.startMultiAgent(user.tenantId(), view.requestedBy(), view.approvalId());
                }
                return notifier.start(user.tenantId(), view.requestedBy(), view.approvalId());
            }
            return notifier.resume(user.tenantId(), view.requestedBy(), view.approvalId());
        } catch (AgentResumeException exception) {
            String prefix = "start".equals(action) ? "审批流程启动失败：" : "工作流恢复失败：";
            throw new ApprovalException(HttpStatus.BAD_GATEWAY, prefix + exception.detail());
        } catch (ApprovalException exception) {
            throw exception;
        } catch (RuntimeException exception) {
            String message = "start".equals(action) ? "审批流程启动失败" : "工作流恢复失败";
            throw new ApprovalException(HttpStatus.BAD_GATEWAY, message);
        }
    }

    /**
     * The method declares text/event-stream, so a JSON ResponseEntity is rejected
     * by content negotiation when the client asks for an event stream.
     */
    private static void writeStreamFailure(HttpServletResponse response, int status, String message) {
        if (message == null || message.isBlank()) {
            message = "请求无法完成";
        }
        log.warn("Approval request rejected: {}", message);
        if (response.isCommitted()) {
            return;
        }
        response.reset();
        response.setStatus(status);
        response.setCharacterEncoding(StandardCharsets.UTF_8.name());
        response.setContentType(MediaType.APPLICATION_JSON_VALUE);
        String requestId = RequestIds.current().orElse(null);
        String json = "{\"code\":" + status
                + ",\"message\":" + quote(message)
                + ",\"data\":null,\"requestId\":" + (requestId == null ? "null" : quote(requestId))
                + "}";
        try {
            response.getOutputStream().write(json.getBytes(StandardCharsets.UTF_8));
            response.flushBuffer();
        } catch (IOException exception) {
            // The client went away before the error body could be written.
        }
    }

    private static String quote(String value) {
        StringBuilder builder = new StringBuilder(value.length() + 2);
        builder.append('"');
        for (int index = 0; index < value.length(); index++) {
            char current = value.charAt(index);
            if (current == '\\' || current == '"') {
                builder.append('\\').append(current);
            } else if (current < 0x20) {
                builder.append(' ');
            } else {
                builder.append(current);
            }
        }
        return builder.append('"').toString();
    }

    private static void writeSse(HttpServletResponse response, String body) {
        response.setStatus(200);
        response.setCharacterEncoding(StandardCharsets.UTF_8.name());
        response.setContentType("text/event-stream");
        response.setHeader("Cache-Control", "no-cache, no-transform");
        response.setHeader("X-Accel-Buffering", "no");
        try {
            response.getOutputStream().write(body.getBytes(StandardCharsets.UTF_8));
            response.flushBuffer();
        } catch (IOException exception) {
            throw new ApprovalException(HttpStatus.BAD_GATEWAY, "审批事件发送失败");
        }
    }

    private static void rejectAuthority(JsonNode body) {
        if (body == null || !body.isObject()) {
            throw new ApprovalException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        for (String field : REJECTED_FIELDS) {
            if (body.has(field)) {
                throw new ApprovalException(HttpStatus.BAD_REQUEST, "请求参数不合法");
            }
        }
    }

    private static UUID uuid(JsonNode body, String field, boolean required) {
        JsonNode node = body.get(field);
        if (node == null || node.isNull()) {
            if (required) {
                throw new ApprovalException(HttpStatus.BAD_REQUEST, "请求参数不合法");
            }
            return null;
        }
        if (!node.isTextual()) {
            throw new ApprovalException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        try {
            return UUID.fromString(node.asText());
        } catch (IllegalArgumentException exception) {
            throw new ApprovalException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
    }

    private static int version(JsonNode body) {
        JsonNode node = body.get("version");
        if (node == null || !node.isIntegralNumber()) {
            throw new ApprovalException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        return node.intValue();
    }

    private static String text(JsonNode body, String field) {
        JsonNode node = body.get(field);
        if (node == null || node.isNull()) {
            return null;
        }
        if (!node.isTextual()) {
            throw new ApprovalException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        return node.asText();
    }

    private static AuthenticatedUser currentUser() {
        Authentication authentication = SecurityContextHolder.getContext().getAuthentication();
        if (authentication == null || !(authentication.getPrincipal() instanceof AuthenticatedUser user)) {
            throw new ApprovalException(HttpStatus.UNAUTHORIZED, "未认证");
        }
        return user;
    }
}
