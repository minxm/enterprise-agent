package com.example.enterprise.registration;

import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.Pattern;
import jakarta.validation.constraints.Size;

@JsonIgnoreProperties(ignoreUnknown = false)
public record RegistrationRequest(
        @NotBlank(message = "企业名称不能为空")
        @Size(max = 120, message = "企业名称不能超过 120 个字符")
        String enterpriseName,
        @NotBlank(message = "管理员姓名不能为空")
        @Size(max = 80, message = "管理员姓名不能超过 80 个字符")
        String adminName,
        @NotBlank(message = "登录账号不能为空")
        @Pattern(regexp = "^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$", message = "登录账号须为 3 至 64 位字母、数字或 . _ -，且以字母或数字开头")
        String loginName,
        @NotBlank(message = "密码不能为空")
        @Size(min = 12, max = 72, message = "密码长度须为 12 至 72 个字符")
        @Pattern(regexp = "^(?=.*[a-z])(?=.*[A-Z])(?=.*\\d)(?=.*[^A-Za-z0-9])[!-~]+$", message = "密码须为可见 ASCII 字符，并包含大小写字母、数字和符号")
        String password) {
}
