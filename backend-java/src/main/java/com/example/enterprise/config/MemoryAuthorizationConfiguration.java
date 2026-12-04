package com.example.enterprise.config;

import com.example.enterprise.internal.MemoryTicketStore;
import com.example.enterprise.internal.auth.AuthorizationGrantWriter;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

@Configuration
@EnableConfigurationProperties(MemoryAuthorizationProperties.class)
public class MemoryAuthorizationConfiguration {

    private static final Logger log = LoggerFactory.getLogger(MemoryAuthorizationConfiguration.class);

    @Bean
    MemoryAuthorizationGuard memoryAuthorizationGuard(
            MemoryAuthorizationProperties properties,
            ObjectProvider<AuthorizationGrantWriter> writers,
            ObjectProvider<MemoryTicketStore> tickets) {
        MemoryAuthorizationMode mode = properties.getAuthorizationMode();
        if (mode == null) {
            throw new IllegalStateException("必须明确配置 memory 授权模式");
        }
        if (mode == MemoryAuthorizationMode.GRANT) {
            if (writers.getIfAvailable() == null || tickets.getIfAvailable() == null) {
                throw new IllegalStateException("grant 模式缺少 AuthorizationGrantWriter 或 MemoryTicketStore，不能回退旧授权");
            }
            log.info("memory authorization mode=grant");
            return new MemoryAuthorizationGuard(mode);
        }
        log.info("memory authorization mode=legacy");
        return new MemoryAuthorizationGuard(mode);
    }

    public record MemoryAuthorizationGuard(MemoryAuthorizationMode mode) {
    }
}
