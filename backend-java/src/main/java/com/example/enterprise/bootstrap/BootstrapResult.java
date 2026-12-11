package com.example.enterprise.bootstrap;

import java.util.UUID;

public record BootstrapResult(boolean created, UUID userId, String tenantCode, String loginName) {

    public static BootstrapResult existing() {
        return new BootstrapResult(false, null, null, null);
    }

    public static BootstrapResult created(UUID userId, String tenantCode, String loginName) {
        return new BootstrapResult(true, userId, tenantCode, loginName);
    }
}
