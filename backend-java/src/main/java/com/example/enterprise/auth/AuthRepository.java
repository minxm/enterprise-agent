package com.example.enterprise.auth;

import com.example.enterprise.identity.IdentityViews.TenantView;
import org.springframework.context.annotation.Profile;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;

import java.util.Optional;
import java.util.UUID;

@Repository
@Profile({"dev", "prod"})
public class AuthRepository {

    private final JdbcTemplate jdbc;

    public AuthRepository(JdbcTemplate jdbc) {
        this.jdbc = jdbc;
    }

    public Optional<TenantView> findTenantById(java.util.UUID id) {
        return jdbc.query("""
                select id, code, name, status
                from business.tenant
                where id = ?
                """, (rs, rowNum) -> new TenantView(
                rs.getObject("id", UUID.class),
                rs.getString("code"),
                rs.getString("name"),
                rs.getString("status")), id).stream().findFirst();
    }

    public Optional<TenantView> findTenantByCode(String code) {
        return jdbc.query("""
                select id, code, name, status
                from business.tenant
                where code = ?
                """, (rs, rowNum) -> new TenantView(
                rs.getObject("id", UUID.class),
                rs.getString("code"),
                rs.getString("name"),
                rs.getString("status")), code).stream().findFirst();
    }

    public void applyTenant(UUID tenantId) {
        jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenantId.toString());
    }

    public Optional<StoredUser> findUserByLogin(String loginName) {
        return jdbc.query("""
                select id, tenant_id, login_name, display_name, status, password_hash, token_version
                from business.app_user
                where login_name = ?
                """, (rs, rowNum) -> new StoredUser(
                rs.getObject("id", UUID.class),
                rs.getObject("tenant_id", UUID.class),
                rs.getString("login_name"),
                rs.getString("display_name"),
                rs.getString("status"),
                rs.getString("password_hash"),
                rs.getInt("token_version")), loginName).stream().findFirst();
    }

    public Optional<StoredUser> findUserById(UUID userId) {
        return jdbc.query("""
                select id, tenant_id, login_name, display_name, status, password_hash, token_version
                from business.app_user
                where id = ?
                """, (rs, rowNum) -> new StoredUser(
                rs.getObject("id", UUID.class),
                rs.getObject("tenant_id", UUID.class),
                rs.getString("login_name"),
                rs.getString("display_name"),
                rs.getString("status"),
                rs.getString("password_hash"),
                rs.getInt("token_version")), userId).stream().findFirst();
    }

    public int incrementTokenVersion(UUID userId, UUID tenantId) {
        if (userId == null || tenantId == null) {
            return 0;
        }
        return jdbc.update("""
                update business.app_user
                set token_version = token_version + 1,
                    updated_at = now()
                where id = ?
                  and tenant_id = ?
                  and status = 'active'
                  and token_version >= 0
                  and token_version < 2147483647
                """, userId, tenantId);
    }

    public record StoredUser(
            UUID id,
            UUID tenantId,
            String loginName,
            String displayName,
            String status,
            String passwordHash,
            int tokenVersion) {
    }
}
