package com.example.enterprise.bootstrap;

import java.util.Arrays;

public final class AccountRequest {

    private final String tenantCode;
    private final String tenantName;
    private final String loginName;
    private final char[] password;

    public AccountRequest(String tenantCode, String tenantName, String loginName, char[] password) {
        this.tenantCode = tenantCode;
        this.tenantName = tenantName;
        this.loginName = loginName;
        this.password = password == null ? new char[0] : password;
    }

    public String tenantCode() {
        return tenantCode;
    }

    public String tenantName() {
        return tenantName;
    }

    public String loginName() {
        return loginName;
    }

    public char[] password() {
        return password;
    }

    public void wipe() {
        Arrays.fill(password, '\0');
    }

    @Override
    public String toString() {
        return "AccountRequest[tenantCode=" + tenantCode + ", loginName=" + loginName + "]";
    }
}
