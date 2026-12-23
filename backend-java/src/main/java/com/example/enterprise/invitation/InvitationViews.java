package com.example.enterprise.invitation;

import java.time.Instant;
import java.util.UUID;

public final class InvitationViews {

    private InvitationViews() {
    }

    public record InvitationCreated(
            UUID id,
            String loginName,
            String roleCode,
            String status,
            Instant expiresAt,
            Instant createdAt,
            String invitePath) {
    }

    public record InvitationListItem(
            UUID id,
            String loginName,
            String roleCode,
            String status,
            Instant expiresAt,
            Instant usedAt,
            Instant revokedAt,
            Instant createdAt) {
    }

    public record InvitationPreview(
            String tenantName,
            String loginName,
            String roleName,
            Instant expiresAt) {
    }

    public record InvitationAccepted(String tenantCode, String loginName) {
    }
}
