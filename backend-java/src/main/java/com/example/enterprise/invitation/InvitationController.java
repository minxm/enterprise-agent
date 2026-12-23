package com.example.enterprise.invitation;

import com.example.enterprise.auth.AuthenticatedUser;
import com.example.enterprise.common.response.ApiResponse;
import com.example.enterprise.identity.IdentityException;
import com.example.enterprise.invitation.InvitationRequests.CreateInvitationRequest;
import com.example.enterprise.invitation.InvitationViews.InvitationCreated;
import com.example.enterprise.invitation.InvitationViews.InvitationListItem;
import jakarta.validation.Valid;
import org.springframework.context.annotation.Profile;
import org.springframework.http.HttpStatus;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.util.List;
import java.util.UUID;

@RestController
@Profile({"dev", "prod"})
@RequestMapping("/api/v1/invitations")
public class InvitationController {

    private final InvitationService invitations;

    public InvitationController(InvitationService invitations) {
        this.invitations = invitations;
    }

    @PostMapping
    public ApiResponse<InvitationCreated> create(@Valid @RequestBody CreateInvitationRequest request) {
        return ApiResponse.success(invitations.create(currentUser(), request));
    }

    @GetMapping
    public ApiResponse<List<InvitationListItem>> list() {
        return ApiResponse.success(invitations.list(currentUser()));
    }

    @PostMapping("/{invitationId}/revoke")
    public ApiResponse<Void> revoke(@PathVariable UUID invitationId) {
        invitations.revoke(currentUser(), invitationId);
        return ApiResponse.success(null);
    }

    private static AuthenticatedUser currentUser() {
        Authentication authentication = SecurityContextHolder.getContext().getAuthentication();
        if (authentication == null || !(authentication.getPrincipal() instanceof AuthenticatedUser user)) {
            throw new IdentityException(HttpStatus.UNAUTHORIZED, "未认证");
        }
        return user;
    }
}
