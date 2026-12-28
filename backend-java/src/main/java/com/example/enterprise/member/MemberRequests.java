package com.example.enterprise.member;

import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.Pattern;

public final class MemberRequests {

    private MemberRequests() {
    }

    @JsonIgnoreProperties(ignoreUnknown = false)
    public record ChangeMemberRoleRequest(
            @NotBlank(message = "角色不能为空")
            @Pattern(regexp = "^(contract_manager|approver)$", message = "成员角色不合法")
            String roleCode) {
    }
}
