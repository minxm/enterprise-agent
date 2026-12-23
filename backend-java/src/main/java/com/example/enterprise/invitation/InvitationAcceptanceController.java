package com.example.enterprise.invitation;

import com.example.enterprise.common.response.ApiResponse;
import com.example.enterprise.invitation.InvitationRequests.AcceptInvitationRequest;
import com.example.enterprise.invitation.InvitationRequests.PreviewInvitationRequest;
import com.example.enterprise.invitation.InvitationViews.InvitationAccepted;
import com.example.enterprise.invitation.InvitationViews.InvitationPreview;
import jakarta.validation.Valid;
import org.springframework.context.annotation.Profile;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
@Profile({"dev", "prod"})
@RequestMapping("/api/auth/invitations")
public class InvitationAcceptanceController {

    private final InvitationService invitations;

    public InvitationAcceptanceController(InvitationService invitations) {
        this.invitations = invitations;
    }

    @PostMapping("/preview")
    public ApiResponse<InvitationPreview> preview(@Valid @RequestBody PreviewInvitationRequest request) {
        return ApiResponse.success(invitations.preview(request));
    }

    @PostMapping("/accept")
    public ApiResponse<InvitationAccepted> accept(@Valid @RequestBody AcceptInvitationRequest request) {
        return ApiResponse.success(invitations.accept(request));
    }
}
