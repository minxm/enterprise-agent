package com.example.enterprise.knowledge;

import com.example.enterprise.auth.AuthenticatedUser;
import com.example.enterprise.common.response.ApiResponse;
import com.example.enterprise.contract.ContractException;
import com.example.enterprise.knowledge.KnowledgeViews.KnowledgeView;
import jakarta.servlet.http.HttpServletRequest;
import java.util.UUID;
import org.springframework.context.annotation.Profile;
import org.springframework.http.HttpStatus;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
@Profile({"dev", "prod"})
@RequestMapping("/api/v1/contracts/{contractId}/files/{fileId}/knowledge")
public class ContractKnowledgeController {

    private final ContractKnowledgeService knowledge;

    public ContractKnowledgeController(ContractKnowledgeService knowledge) {
        this.knowledge = knowledge;
    }

    @PostMapping
    public ApiResponse<KnowledgeView> start(
            @PathVariable UUID contractId,
            @PathVariable UUID fileId,
            HttpServletRequest request) {
        KnowledgeRequestGuard.rejectClientIdentity(request);
        return ApiResponse.success(knowledge.start(currentUser(), contractId, fileId));
    }

    @GetMapping
    public ApiResponse<KnowledgeView> status(
            @PathVariable UUID contractId,
            @PathVariable UUID fileId,
            HttpServletRequest request) {
        KnowledgeRequestGuard.rejectClientIdentity(request);
        return ApiResponse.success(knowledge.status(currentUser(), contractId, fileId));
    }

    private static AuthenticatedUser currentUser() {
        Authentication authentication = SecurityContextHolder.getContext().getAuthentication();
        if (authentication == null || !(authentication.getPrincipal() instanceof AuthenticatedUser user)) {
            throw new ContractException(HttpStatus.UNAUTHORIZED, "未认证");
        }
        return user;
    }
}
