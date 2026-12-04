package com.example.enterprise.internal.auth;

import org.springframework.context.annotation.Condition;
import org.springframework.context.annotation.ConditionContext;
import org.springframework.core.type.AnnotatedTypeMetadata;

/**
 * The authorization pool exists only when url, username, password, and schema
 * are all present. A partial configuration fails instead of using business_app.
 * All four blank leaves the business application unchanged.
 */
final class AuthorizationDataSourceCondition implements Condition {

    static final String URL = "enterprise.authorization.datasource.url";
    static final String USERNAME = "enterprise.authorization.datasource.username";
    static final String PASSWORD = "enterprise.authorization.datasource.password";
    static final String SCHEMA = "enterprise.authorization.schema";

    @Override
    public boolean matches(ConditionContext context, AnnotatedTypeMetadata metadata) {
        String url = context.getEnvironment().getProperty(URL);
        String username = context.getEnvironment().getProperty(USERNAME);
        String password = context.getEnvironment().getProperty(PASSWORD);
        String schema = context.getEnvironment().getProperty(SCHEMA);
        boolean any = text(url) || text(username) || text(password) || text(schema);
        boolean all = text(url) && text(username) && text(password) && text(schema);
        if (any && !all) {
            throw new IllegalStateException("授权数据库配置不完整");
        }
        return all;
    }

    private static boolean text(String value) {
        return value != null && !value.isBlank();
    }
}
