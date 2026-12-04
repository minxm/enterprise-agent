package com.example.enterprise.internal.auth;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import javax.sql.DataSource;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Conditional;
import org.springframework.context.annotation.Configuration;
import org.springframework.core.env.Environment;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.transaction.PlatformTransactionManager;

/**
 * Separate pool for issuing grants. It is not @Primary, it does not use the
 * business_app pool, and it is absent unless the authorization settings exist.
 */
@Configuration
public class AuthorizationDataSourceConfig {

    static final String DATA_SOURCE = "authorizationDataSource";
    static final String TRANSACTION_MANAGER = "authorizationTransactionManager";

    private static final Logger log = LoggerFactory.getLogger(AuthorizationDataSourceConfig.class);

    @Bean(name = DATA_SOURCE)
    @Conditional(AuthorizationDataSourceCondition.class)
    public DataSource authorizationDataSource(Environment environment) {
        String url = environment.getProperty(AuthorizationDataSourceCondition.URL);
        String username = environment.getProperty(AuthorizationDataSourceCondition.USERNAME);
        String password = environment.getProperty(AuthorizationDataSourceCondition.PASSWORD);
        if (url.contains("password=") || url.contains("user=")) {
            throw new IllegalStateException("授权 JDBC URL 不能携带凭据");
        }
        if ("postgres".equals(username) || "business_app".equals(username) || "agent_app".equals(username)) {
            throw new IllegalStateException("授权连接不能使用业务账号或超级用户");
        }
        String mode = environment.getProperty("enterprise.memory.authorization-mode", "legacy");
        if ("grant".equalsIgnoreCase(mode) && !"agent_authorizer".equals(username)) {
            throw new IllegalStateException("grant 模式必须使用 agent_authorizer，不能回退旧授权");
        }
        int poolSize = integer(environment, "enterprise.authorization.datasource.maximum-pool-size", 2);
        long connectionTimeout = integer(
                environment, "enterprise.authorization.datasource.connection-timeout-ms", 3000);
        if (poolSize < 1 || poolSize > 4) {
            throw new IllegalStateException("授权连接池大小必须在 1 到 4 之间");
        }
        if (connectionTimeout < 250 || connectionTimeout > 10000) {
            throw new IllegalStateException("授权连接超时必须在 250 到 10000 毫秒之间");
        }
        HikariConfig config = new HikariConfig();
        config.setJdbcUrl(url);
        config.setUsername(username);
        config.setPassword(password);
        config.setPoolName("authorization-grant");
        config.setMaximumPoolSize(poolSize);
        config.setMinimumIdle(0);
        config.setConnectionTimeout(connectionTimeout);
        config.setValidationTimeout(Math.min(1000, connectionTimeout));
        config.setInitializationFailTimeout(connectionTimeout);
        config.setIdleTimeout(60000);
        config.setMaxLifetime(300000);
        config.setAutoCommit(true);
        config.addDataSourceProperty("connectTimeout", "3");
        config.addDataSourceProperty("socketTimeout", "5");
        config.setConnectionInitSql("SET statement_timeout = '5s'");
        log.info("authorization pool created for user {}", username);
        return new HikariDataSource(config);
    }

    @Bean(name = TRANSACTION_MANAGER)
    @Conditional(AuthorizationDataSourceCondition.class)
    public PlatformTransactionManager authorizationTransactionManager(
            @Qualifier(DATA_SOURCE) DataSource authorizationDataSource) {
        return new DataSourceTransactionManager(authorizationDataSource);
    }

    @Bean
    @Conditional(AuthorizationDataSourceCondition.class)
    public AuthorizationGrantWriter authorizationGrantWriter(
            Environment environment,
            @Qualifier(DATA_SOURCE) DataSource authorizationDataSource) {
        String schema = environment.getProperty(AuthorizationDataSourceCondition.SCHEMA);
        return new AuthorizationGrantWriter(schema, authorizationDataSource);
    }

    private static int integer(Environment environment, String name, int fallback) {
        String value = environment.getProperty(name);
        if (value == null || value.isBlank()) {
            return fallback;
        }
        try {
            return Integer.parseInt(value.trim());
        } catch (NumberFormatException exception) {
            throw new IllegalStateException("授权数据源配置不是整数: " + name);
        }
    }
}
