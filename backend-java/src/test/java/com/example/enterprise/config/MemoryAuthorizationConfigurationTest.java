package com.example.enterprise.config;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;
import org.springframework.boot.test.context.runner.ApplicationContextRunner;

class MemoryAuthorizationConfigurationTest {

    private final ApplicationContextRunner runner = new ApplicationContextRunner()
            .withUserConfiguration(MemoryAuthorizationConfiguration.class);

    @Test
    void legacyStartsOnlyWhenTheModeIsSet() {
        runner.withPropertyValues("enterprise.memory.authorization-mode=legacy")
                .run(context -> {
                    assertThat(context).hasNotFailed();
                    assertThat(context).getBean(MemoryAuthorizationConfiguration.MemoryAuthorizationGuard.class)
                            .extracting(MemoryAuthorizationConfiguration.MemoryAuthorizationGuard::mode)
                            .isEqualTo(MemoryAuthorizationMode.LEGACY);
                });
    }

    @Test
    void missingModeDoesNotStart() {
        runner.run(context -> assertThat(context).hasFailed());
    }

    @Test
    void grantModeWithoutWriterDoesNotFallBack() {
        runner.withPropertyValues("enterprise.memory.authorization-mode=grant")
                .run(context -> {
                    assertThat(context).hasFailed();
                    assertThat(context.getStartupFailure()).hasMessageContaining("不能回退旧授权");
                });
    }

    @Test
    void grantModeRejectsAnAuthorizerThatIsNotTheDedicatedRole() {
        new ApplicationContextRunner()
                .withUserConfiguration(
                        MemoryAuthorizationConfiguration.class,
                        com.example.enterprise.internal.auth.AuthorizationDataSourceConfig.class)
                .withPropertyValues(
                        "enterprise.memory.authorization-mode=grant",
                        "enterprise.authorization.datasource.url=jdbc:postgresql://127.0.0.1:1/day84",
                        "enterprise.authorization.datasource.username=other_user",
                        "enterprise.authorization.datasource.password=unused",
                        "enterprise.authorization.schema=auth")
                .run(context -> {
                    assertThat(context).hasFailed();
                    assertThat(context.getStartupFailure()).hasStackTraceContaining("agent_authorizer");
                });
    }
}
