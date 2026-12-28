package com.example.enterprise.member;

import com.example.enterprise.auth.AuthenticatedUser;
import com.example.enterprise.common.response.ApiResponse;
import com.example.enterprise.identity.IdentityException;
import com.example.enterprise.member.MemberRequests.ChangeMemberRoleRequest;
import com.example.enterprise.member.MemberViews.MemberView;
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
@RequestMapping("/api/v1/members")
public class MemberController {

    private final MemberService members;

    public MemberController(MemberService members) {
        this.members = members;
    }

    @GetMapping
    public ApiResponse<List<MemberView>> list() {
        return ApiResponse.success(members.list(currentUser()));
    }

    @GetMapping("/{userId}")
    public ApiResponse<MemberView> get(@PathVariable UUID userId) {
        return ApiResponse.success(members.get(currentUser(), userId));
    }

    @PostMapping("/{userId}/role")
    public ApiResponse<MemberView> changeRole(
            @PathVariable UUID userId,
            @Valid @RequestBody ChangeMemberRoleRequest request) {
        return ApiResponse.success(members.changeRole(currentUser(), userId, request));
    }

    @PostMapping("/{userId}/disable")
    public ApiResponse<MemberView> disable(@PathVariable UUID userId) {
        return ApiResponse.success(members.disable(currentUser(), userId));
    }

    private static AuthenticatedUser currentUser() {
        Authentication authentication = SecurityContextHolder.getContext().getAuthentication();
        if (authentication == null || !(authentication.getPrincipal() instanceof AuthenticatedUser user)) {
            throw new IdentityException(HttpStatus.UNAUTHORIZED, "未认证");
        }
        return user;
    }
}
