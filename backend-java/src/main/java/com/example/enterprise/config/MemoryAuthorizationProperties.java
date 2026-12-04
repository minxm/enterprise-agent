package com.example.enterprise.config;

import jakarta.validation.constraints.NotNull;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.validation.annotation.Validated;

@Validated
@ConfigurationProperties(prefix = "enterprise.memory")
public class MemoryAuthorizationProperties {

    @NotNull
    private MemoryAuthorizationMode authorizationMode;

    public MemoryAuthorizationMode getAuthorizationMode() {
        return authorizationMode;
    }

    public void setAuthorizationMode(MemoryAuthorizationMode authorizationMode) {
        this.authorizationMode = authorizationMode;
    }
}
