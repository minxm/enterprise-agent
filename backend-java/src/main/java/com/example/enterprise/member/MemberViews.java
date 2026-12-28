package com.example.enterprise.member;

import java.time.Instant;
import java.util.List;
import java.util.UUID;

public final class MemberViews {

    private MemberViews() {
    }

    public record MemberRoleView(String code, String name) {
    }

    public record MemberView(
            UUID id,
            String loginName,
            String displayName,
            String status,
            List<MemberRoleView> roles,
            Instant createdAt) {
    }
}
