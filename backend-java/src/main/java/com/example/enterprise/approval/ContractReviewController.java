package com.example.enterprise.approval;

import com.example.enterprise.approval.ApprovalViews.ApprovalView;
import com.example.enterprise.auth.AuthenticatedUser;
import com.example.enterprise.common.response.ApiResponse;
import com.example.enterprise.contract.ContractService;
import com.example.enterprise.contract.ContractViews.ContractVersionView;
import com.fasterxml.jackson.databind.JsonNode;
import java.util.List;
import java.util.UUID;
import org.springframework.context.annotation.Profile;
import org.springframework.http.HttpStatus;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
@Profile({"dev", "prod"})
@RequestMapping("/api/v1/contracts/{contractId}/reviews")
public class ContractReviewController {

    private static final List<String> REJECTED_FIELDS = List.of(
            "tenantId", "tenant_id", "threadId", "thread_id", "fileId", "file_id",
            "status", "decision", "approved");

    private final ContractService contracts;
    private final ApprovalService approvals;

    public ContractReviewController(ContractService contracts, ApprovalService approvals) {
        this.contracts = contracts;
        this.approvals = approvals;
    }

    @PostMapping
    public ApiResponse<ApprovalView> start(@PathVariable UUID contractId, @RequestBody JsonNode body) {
        if (body == null || !body.isObject()) {
            throw new ApprovalException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        for (String field : REJECTED_FIELDS) {
            if (body.has(field)) {
                throw new ApprovalException(HttpStatus.BAD_REQUEST, "请求参数不合法");
            }
        }
        JsonNode node = body.get("versionId");
        if (node == null || !node.isTextual()) {
            throw new ApprovalException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        UUID versionId;
        try {
            versionId = UUID.fromString(node.asText());
        } catch (IllegalArgumentException exception) {
            throw new ApprovalException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        String mode = reviewMode(body.get("reviewMode"));
        AuthenticatedUser user = currentUser();
        ContractVersionView version = contracts.getVersion(user, contractId, versionId);
        if (ApprovalService.MULTI_AGENT.equals(mode)) {
            return ApiResponse.success(
                    approvals.createBound(user, contractId, version.fileId(), version.versionId(), mode));
        }
        return ApiResponse.success(approvals.createBound(user, contractId, version.fileId(), version.versionId()));
    }

    private static String reviewMode(JsonNode node) {
        if (node == null || node.isNull()) {
            return ApprovalService.SINGLE;
        }
        String mode = node.isTextual() ? node.asText() : "";
        if (!ApprovalService.SINGLE.equals(mode) && !ApprovalService.MULTI_AGENT.equals(mode)) {
            throw new ApprovalException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        return mode;
    }

    private static AuthenticatedUser currentUser() {
        Authentication authentication = SecurityContextHolder.getContext().getAuthentication();
        if (authentication == null || !(authentication.getPrincipal() instanceof AuthenticatedUser user)) {
            throw new ApprovalException(HttpStatus.UNAUTHORIZED, "未认证");
        }
        return user;
    }
}
