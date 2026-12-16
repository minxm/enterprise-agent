package com.example.enterprise.approval;

import com.example.enterprise.auth.AuthenticatedUser;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.util.UUID;
import java.util.List;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpStatus;
import org.springframework.mock.web.MockHttpServletResponse;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class ApprovalControllerTest {

    private final ObjectMapper json = new ObjectMapper();
    private final ApprovalService approvals = mock(ApprovalService.class);
    private final ApprovalNotifier notifier = mock(ApprovalNotifier.class);
    private final ApprovalController controller = new ApprovalController(approvals, notifier);
    private final UUID userId = UUID.randomUUID();
    private final UUID tenantId = UUID.randomUUID();
    private final UUID approvalId = UUID.randomUUID();

    @AfterEach
    void clear() {
        SecurityContextHolder.clearContext();
    }

    @Test
    void unauthenticatedCallIsRejected() {
        ObjectNode body = json.createObjectNode().put("contractId", UUID.randomUUID().toString());
        ApprovalException exception = assertThrows(ApprovalException.class, () -> controller.create(body));
        assertEquals(HttpStatus.UNAUTHORIZED, exception.status());
        verifyNoInteractions(approvals);
    }

    @Test
    void clientTenantAndThreadAreRejected() {
        authenticate();
        ObjectNode body = json.createObjectNode()
                .put("contractId", UUID.randomUUID().toString())
                .put("tenantId", UUID.randomUUID().toString());
        ApprovalException exception = assertThrows(ApprovalException.class, () -> controller.create(body));
        assertEquals(HttpStatus.BAD_REQUEST, exception.status());
        verifyNoInteractions(approvals, notifier);
    }

    @Test
    void approveNotifiesPythonWithTheSavedTask() {
        authenticate();
        ApprovalViews.ApprovalView view = new ApprovalViews.ApprovalView(
                approvalId, UUID.randomUUID(), null, "approved", "approved", null,
                userId, UUID.randomUUID(), 1, java.time.Instant.now(), java.time.Instant.now(),
                null, null, null);
        when(approvals.approve(org.mockito.ArgumentMatchers.any(), org.mockito.ArgumentMatchers.eq(approvalId), org.mockito.ArgumentMatchers.eq(0), org.mockito.ArgumentMatchers.isNull()))
                .thenReturn(view);
        when(notifier.resume(tenantId, userId, approvalId)).thenReturn("event: run_completed\ndata: {\"applied\":1}\n\n");
        ObjectNode body = json.createObjectNode().put("version", 0);
        assertEquals(view, controller.approve(approvalId, body).data());
        verify(notifier).resume(tenantId, userId, approvalId);
        verify(approvals).recordWorkflowEvents(org.mockito.ArgumentMatchers.any(), org.mockito.ArgumentMatchers.eq(approvalId),
                org.mockito.ArgumentMatchers.eq("event: run_completed\ndata: {\"applied\":1}\n\n"));
    }

    @Test
    void runPersistsStartAndFailureWithoutChangingTheApprovalStatus() {
        authenticate();
        ApprovalViews.ApprovalView view = new ApprovalViews.ApprovalView(
                approvalId, UUID.randomUUID(), null, "pending", null, null,
                userId, null, 0, java.time.Instant.now(), null, null, null, null);
        when(approvals.requireRunnable(org.mockito.ArgumentMatchers.any(), org.mockito.ArgumentMatchers.eq(approvalId)))
                .thenReturn(view);
        when(notifier.start(tenantId, userId, approvalId)).thenThrow(new AgentResumeException("Agent 服务超时"));
        MockHttpServletResponse response = new MockHttpServletResponse();

        controller.run(approvalId, response);

        verify(approvals).recordExecutionStarted(org.mockito.ArgumentMatchers.any(), org.mockito.ArgumentMatchers.eq(approvalId));
        verify(approvals).recordExecutionFailed(org.mockito.ArgumentMatchers.any(), org.mockito.ArgumentMatchers.eq(approvalId));
        assertEquals(502, response.getStatus());
    }

    @Test
    void savedDecisionStaysAttachedWhenResumeFails() {
        authenticate();
        ApprovalViews.ApprovalView view = new ApprovalViews.ApprovalView(
                approvalId, UUID.randomUUID(), null, "approved", "approved", null,
                userId, UUID.randomUUID(), 1, java.time.Instant.now(), java.time.Instant.now(),
                null, null, null);
        when(approvals.approve(org.mockito.ArgumentMatchers.any(), org.mockito.ArgumentMatchers.eq(approvalId), org.mockito.ArgumentMatchers.eq(0), org.mockito.ArgumentMatchers.isNull()))
                .thenReturn(view);
        when(notifier.resume(tenantId, userId, approvalId)).thenThrow(new AgentResumeException("审批流程不存在"));
        ObjectNode body = json.createObjectNode().put("version", 0);
        SavedDecisionResumeException exception = assertThrows(SavedDecisionResumeException.class,
                () -> controller.approve(approvalId, body));
        assertEquals(view, exception.view());
        assertEquals("审批已保存，工作流恢复失败：审批流程不存在", exception.getMessage());
        verify(approvals).approve(org.mockito.ArgumentMatchers.any(), org.mockito.ArgumentMatchers.eq(approvalId), org.mockito.ArgumentMatchers.eq(0), org.mockito.ArgumentMatchers.isNull());
    }

    @Test
    void decisionBodyCannotCarryAnApprovedFlag() {
        authenticate();
        ObjectNode body = json.createObjectNode().put("version", 0).put("approved", true);
        ApprovalException exception = assertThrows(ApprovalException.class, () -> controller.approve(approvalId, body));
        assertEquals(HttpStatus.BAD_REQUEST, exception.status());
        verifyNoInteractions(approvals, notifier);
    }

    private void authenticate() {
        AuthenticatedUser user = new AuthenticatedUser(userId, tenantId, "approver");
        SecurityContextHolder.getContext().setAuthentication(
                new UsernamePasswordAuthenticationToken(user, "n/a", List.of()));
    }
}
