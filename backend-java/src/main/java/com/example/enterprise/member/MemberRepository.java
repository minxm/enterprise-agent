package com.example.enterprise.member;

import com.example.enterprise.identity.IdentityException;
import com.example.enterprise.member.MemberViews.MemberRoleView;
import org.springframework.context.annotation.Profile;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;

import java.time.OffsetDateTime;
import java.util.List;
import java.util.Optional;
import java.util.UUID;

@Repository
@Profile({"dev", "prod"})
public class MemberRepository {

    private final JdbcTemplate jdbc;

    public MemberRepository(JdbcTemplate jdbc) {
        this.jdbc = jdbc;
    }

    public List<MemberRow> listMembers() {
        return jdbc.query("""
                select id, login_name, display_name, status, created_at
                from business.app_user
                order by login_name
                """, (rs, rowNum) -> new MemberRow(
                rs.getObject("id", UUID.class),
                rs.getString("login_name"),
                rs.getString("display_name"),
                rs.getString("status"),
                rs.getObject("created_at", OffsetDateTime.class).toInstant()));
    }

    public Optional<MemberRow> findMember(UUID userId) {
        List<MemberRow> rows = jdbc.query("""
                select id, login_name, display_name, status, created_at
                from business.app_user
                where id = ?
                """, (rs, rowNum) -> new MemberRow(
                rs.getObject("id", UUID.class),
                rs.getString("login_name"),
                rs.getString("display_name"),
                rs.getString("status"),
                rs.getObject("created_at", OffsetDateTime.class).toInstant()), userId);
        return rows.stream().findFirst();
    }

    public List<MemberRoleView> listRoles(UUID userId) {
        return jdbc.query("""
                select r.code, r.name
                from business.user_role ur
                join business.role r on r.id = ur.role_id
                where ur.user_id = ?
                order by r.code
                """, (rs, rowNum) -> new MemberRoleView(
                rs.getString("code"),
                rs.getString("name")), userId);
    }

    public Optional<UUID> findRoleIdByCode(String code) {
        List<UUID> rows = jdbc.query("""
                select id
                from business.role
                where code = ?
                """, (rs, rowNum) -> rs.getObject("id", UUID.class), code);
        return rows.stream().findFirst();
    }

    public int deleteEmployeeRoles(UUID userId) {
        return jdbc.update("""
                delete from business.user_role ur
                using business.role r
                where ur.user_id = ?
                  and ur.role_id = r.id
                  and r.code in ('contract_manager', 'approver')
                """, userId);
    }

    public void insertUserRole(UUID userId, UUID roleId, UUID tenantId) {
        try {
            jdbc.update("""
                    insert into business.user_role (user_id, role_id, tenant_id)
                    values (?, ?, ?)
                    """, userId, roleId, tenantId);
        } catch (DataIntegrityViolationException exception) {
            throw new IdentityException(HttpStatus.CONFLICT, "不能跨租户分配角色");
        }
    }

    public int countActiveTenantAdmins() {
        Integer count = jdbc.queryForObject("""
                select count(distinct u.id)
                from business.app_user u
                join business.user_role ur on ur.user_id = u.id and ur.tenant_id = u.tenant_id
                join business.role r on r.id = ur.role_id and r.tenant_id = ur.tenant_id
                where r.code = 'tenant_admin'
                  and u.status = 'active'
                """, Integer.class);
        return count == null ? 0 : count;
    }

    public int disableMember(UUID userId, UUID tenantId) {
        return jdbc.update("""
                update business.app_user
                set status = 'disabled',
                    token_version = token_version + 1,
                    updated_at = now()
                where id = ?
                  and tenant_id = ?
                  and status = 'active'
                  and token_version >= 0
                  and token_version < 2147483647
                """, userId, tenantId);
    }

    public record MemberRow(
            UUID id,
            String loginName,
            String displayName,
            String status,
            java.time.Instant createdAt) {
    }
}
