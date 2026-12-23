package com.example.enterprise.invitation;

import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.Pattern;
import jakarta.validation.constraints.Size;

public final class InvitationRequests {

    private InvitationRequests() {
    }

    @JsonIgnoreProperties(ignoreUnknown = false)
    public record CreateInvitationRequest(
            @NotBlank(message = "登录账号不能为空")
            @Pattern(regexp = "^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$", message = "登录账号不合法")
            String loginName,
            @NotBlank(message = "角色不能为空")
            @Pattern(regexp = "^(contract_manager|approver)$", message = "邀请角色不合法")
            String roleCode) {
    }

    @JsonIgnoreProperties(ignoreUnknown = false)
    public record PreviewInvitationRequest(
            @NotBlank String tenantCode,
            @NotBlank String token) {
    }

    @JsonIgnoreProperties(ignoreUnknown = false)
    public record AcceptInvitationRequest(
            @NotBlank String tenantCode,
            @NotBlank String token,
            @NotBlank(message = "姓名不能为空")
            @Size(max = 80, message = "姓名不能超过 80 个字符")
            String displayName,
            @NotBlank(message = "密码不能为空")
            @Size(min = 12, max = 72, message = "密码长度须为 12 至 72 个字符")
            @Pattern(
                    regexp = "^(?=.*[a-z])(?=.*[A-Z])(?=.*\\d)(?=.*[^A-Za-z0-9])[!-~]+$",
                    message = "密码须为可见 ASCII 字符，并包含大小写字母、数字和符号")
            String password,
            @Pattern(regexp = "^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$", message = "登录账号不合法")
            String loginName) {
    }
}
