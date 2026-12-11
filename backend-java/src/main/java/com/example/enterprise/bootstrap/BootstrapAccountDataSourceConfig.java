package com.example.enterprise.bootstrap;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import java.util.Collections;
import java.util.IdentityHashMap;
import java.util.Set;
import javax.sql.DataSource;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.context.annotation.Primary;
import org.springframework.context.annotation.Profile;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.transaction.PlatformTransactionManager;

@Configuration
@Profile("bootstrap-account & !dev & !prod & !migrate")
public class BootstrapAccountDataSourceConfig {

    private static final Logger log = LoggerFactory.getLogger(BootstrapAccountDataSourceConfig.class);

    @Bean
    public DataSource dataSource(
            @Value("${enterprise.bootstrap.datasource.url}") String url,
            @Value("${enterprise.bootstrap.datasource.username}") String username,
            @Value("${enterprise.bootstrap.datasource.password}") String password) {
        try {
            requireTarget(url, username);
            if (password == null || password.isBlank()) {
                throw new IllegalStateException("基础设施配置不完整: enterprise.bootstrap.datasource.password");
            }
            HikariConfig config = new HikariConfig();
            config.setJdbcUrl(url);
            config.setUsername(username);
            config.setPassword(password);
            config.setPoolName("business-app-bootstrap");
            config.setMaximumPoolSize(2);
            config.setMinimumIdle(0);
            config.setConnectionTimeout(3000);
            config.setInitializationFailTimeout(-1);
            config.setConnectionInitSql("SET search_path TO business");
            return new HikariDataSource(config);
        } catch (RuntimeException failure) {
            throw reportDataSourceFailure(failure);
        }
    }

    static RuntimeException reportDataSourceFailure(RuntimeException failure) {
        log.error(dataSourceFailureClasses(failure));
        return failure;
    }

    static String dataSourceFailureClasses(Throwable failure) {
        StringBuilder line = new StringBuilder("验收数据源创建失败");
        Set<Throwable> seen = Collections.newSetFromMap(new IdentityHashMap<>());
        Throwable current = failure;
        boolean first = true;
        while (current != null && seen.add(current)) {
            line.append(first ? " exception=" : " cause=");
            line.append(current.getClass().getName());
            current = current.getCause();
            first = false;
        }
        return line.toString();
    }

    @Bean
    public JdbcTemplate jdbcTemplate(DataSource dataSource) {
        return new JdbcTemplate(dataSource);
    }

    @Bean
    @Primary
    public PlatformTransactionManager transactionManager(DataSource dataSource) {
        return new DataSourceTransactionManager(dataSource);
    }

    @Bean
    public DatabaseSession databaseSession(JdbcTemplate jdbc) {
        return () -> jdbc.queryForObject("""
                select current_database(), current_user, r.rolsuper
                from pg_roles r
                where r.rolname = current_user
                """, (rs, rowNum) -> new DatabaseIdentity(
                rs.getString(1),
                rs.getString(2),
                rs.getBoolean(3)));
    }

    public static void requireTarget(String url, String username) {
        if (!"business_app".equals(username)) {
            throw new IllegalStateException("业务连接必须使用 business_app");
        }
        if (!"day119_accept".equals(databaseName(url))) {
            throw new IllegalStateException("初始化连接只允许 day119_accept");
        }
    }

    static String databaseName(String url) {
        if (url == null || url.isBlank()) {
            throw new IllegalStateException("业务库地址未配置");
        }
        String lower = url.toLowerCase();
        if (lower.contains("password=") || lower.contains("user=")) {
            throw new IllegalStateException("JDBC URL 不能携带凭据");
        }
        if (!lower.startsWith("jdbc:postgresql:")) {
            throw new IllegalStateException("只接受 PostgreSQL 连接");
        }
        int slash = url.lastIndexOf('/');
        if (slash < "jdbc:postgresql:".length() || slash == url.length() - 1) {
            throw new IllegalStateException("JDBC URL 缺少数据库名");
        }
        String rest = url.substring(slash + 1);
        int query = rest.indexOf('?');
        String name = query >= 0 ? rest.substring(0, query) : rest;
        if (name.isBlank()) {
            throw new IllegalStateException("JDBC URL 缺少数据库名");
        }
        return name;
    }
}
