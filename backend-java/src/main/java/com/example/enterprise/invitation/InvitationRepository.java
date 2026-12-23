package com.example.enterprise.invitation;

import com.example.enterprise.identity.IdentityException;
import org.springframework.context.annotation.Profile;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;

import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.List;
import java.util.Optional;
import java.util.UUID;

@Repository
@Profile({"dev", "prod"})
public class InvitationRepository {

    static final String CLAIM_SQL = """
            update business.employee_invitation
            set status = 'accepted',
                used_at = now()
            where id = ?
              and status = 'pending'
              and used_at is null
              and accepted_user_id is null
              and revoked_at is null
              and expires_at > now()
            """;

    static final String LIST_SQL = """
            select id, tenant_id, login_name, role_code, status, expires_at, used_at, revoked_at, created_at
            from business.employee_invitation
            order by created_at desc
            """;

    private final JdbcTemplate jdbc;

    public InvitationRepository(JdbcTemplate jdbc) {
        this.jdbc = jdbc;
    }

    public void insert(
            UUID id,
            UUID tenantId,
            String loginName,
            String roleCode,
            String tokenHash,
            UUID createdBy,
            Instant expiresAt) {
        write(() -> jdbc.update("""
                insert into business.employee_invitation (
                    id, tenant_id, login_name, role_code, token_hash, created_by, status, expires_at)
                values (?, ?, ?, ?, ?, ?, 'pending', ?)
                """, id, tenantId, loginName, roleCode, tokenHash, createdBy, timestamp(expiresAt)));
    }

    public int expireStale(String loginName) {
        return jdbc.update("""
                update business.employee_invitation
                set status = 'expired'
                where login_name = ?
                  and status = 'pending'
                  and expires_at <= now()
                """, loginName);
    }

    public int countOpenPending(String loginName) {
        Integer count = jdbc.queryForObject("""
                select count(*)
                from business.employee_invitation
                where login_name = ?
                  and status = 'pending'
                  and expires_at > now()
                """, Integer.class, loginName);
        return count == null ? 0 : count;
    }

    public List<InvitationRow> list() {
        return jdbc.query(LIST_SQL, (rs, rowNum) -> map(rs));
    }

    public Optional<InvitationRow> findById(UUID id) {
        List<InvitationRow> rows = jdbc.query("""
                select id, tenant_id, login_name, role_code, status, expires_at, used_at, revoked_at, created_at
                from business.employee_invitation
                where id = ?
                """, (rs, rowNum) -> map(rs), id);
        return rows.stream().findFirst();
    }

    public Optional<InvitationRow> findByTokenHash(String tokenHash) {
        List<InvitationRow> rows = jdbc.query("""
                select id, tenant_id, login_name, role_code, status, expires_at, used_at, revoked_at, created_at
                from business.employee_invitation
                where token_hash = ?
                """, (rs, rowNum) -> map(rs), tokenHash);
        return rows.stream().findFirst();
    }

    public int claim(UUID id) {
        return jdbc.update(CLAIM_SQL, id);
    }

    public int bindAcceptedUser(UUID id, UUID userId) {
        return jdbc.update("""
                update business.employee_invitation
                set accepted_user_id = ?
                where id = ?
                  and status = 'accepted'
                  and used_at is not null
                  and accepted_user_id is null
                  and revoked_at is null
                """, userId, id);
    }

    public int revoke(UUID id) {
        return jdbc.update("""
                update business.employee_invitation
                set status = 'revoked',
                    revoked_at = now()
                where id = ?
                  and status = 'pending'
                  and used_at is null
                  and accepted_user_id is null
                  and revoked_at is null
                  and expires_at > now()
                """, id);
    }

    public void insertAudit(UUID invitationId, UUID tenantId, UUID actorUserId, String action, String loginName, String roleCode) {
        write(() -> jdbc.update("""
                insert into business.employee_invitation_audit (
                    id, tenant_id, invitation_id, actor_user_id, action, detail)
                values (?, ?, ?, ?, ?, jsonb_build_object('loginName', ?, 'roleCode', ?))
                """, UUID.randomUUID(), tenantId, invitationId, actorUserId, action, loginName, roleCode));
    }

    private static InvitationRow map(java.sql.ResultSet rs) throws java.sql.SQLException {
        return new InvitationRow(
                rs.getObject("id", UUID.class),
                rs.getObject("tenant_id", UUID.class),
                rs.getString("login_name"),
                rs.getString("role_code"),
                rs.getString("status"),
                instant(rs.getObject("expires_at", OffsetDateTime.class)),
                instant(rs.getObject("used_at", OffsetDateTime.class)),
                instant(rs.getObject("revoked_at", OffsetDateTime.class)),
                instant(rs.getObject("created_at", OffsetDateTime.class)));
    }

    private static OffsetDateTime timestamp(Instant instant) {
        return OffsetDateTime.ofInstant(instant, ZoneOffset.UTC);
    }

    private static Instant instant(OffsetDateTime value) {
        return value == null ? null : value.toInstant();
    }

    private void write(Runnable statement) {
        try {
            statement.run();
        } catch (DataIntegrityViolationException exception) {
            String detail = exception.getMostSpecificCause().getMessage();
            String text = detail == null ? "" : detail;
            if (text.contains("employee_invitation_one_pending")) {
                throw new IdentityException(HttpStatus.CONFLICT, "该登录名已有未过期的邀请");
            }
            throw new IdentityException(HttpStatus.CONFLICT, "邀请数据约束冲突");
        }
    }

    public record InvitationRow(
            UUID id,
            UUID tenantId,
            String loginName,
            String roleCode,
            String status,
            Instant expiresAt,
            Instant usedAt,
            Instant revokedAt,
            Instant createdAt) {
    }
}
