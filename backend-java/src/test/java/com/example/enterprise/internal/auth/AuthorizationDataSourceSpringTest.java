package com.example.enterprise.internal.auth;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;

class AuthorizationDataSourceSpringTest {

    @Test
    @EnabledIfEnvironmentVariable(named = "ENTERPRISE_AUTH_DB_PASSWORD", matches = ".+")
    @EnabledIfEnvironmentVariable(named = "ENTERPRISE_AUTH_DB_URL", matches = ".+")
    void springContextUsesTheShadowAuthorizer() {
        assertEquals(0, new AuthorizationDataSourceContextProbe().run(
                System.getenv("ENTERPRISE_AUTH_DB_URL"),
                System.getenv("ENTERPRISE_AUTH_DB_PASSWORD")));
    }
}
