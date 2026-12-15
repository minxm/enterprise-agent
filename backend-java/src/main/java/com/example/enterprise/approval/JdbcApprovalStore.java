package com.example.enterprise.approval;

import com.example.enterprise.approval.ApprovalViews.AuditView;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Timestamp;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.Optional;
import java.util.UUID;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.JdbcTemplate;

final class JdbcApprovalStore implements ApprovalStore {

    private final JdbcTemplate jdbc;

    JdbcApprovalStore(JdbcTemplate jdbc) {
        this.jdbc = jdbc;
    }

    @Override
    public void applyTenant(UUID tenantId) {
        jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenantId.toString());
    }

    @Override
    public boolean hasPermission(UUID userId, String code) {
        Boolean allowed = jdbc.queryForObject("""
                select exists (
                    select 1
                    from business.user_role ur
                    join business.role_permission rp
                      on rp.role_id = ur.role_id and rp.tenant_id = ur.tenant_id
                    join business.permission p on p.id = rp.permission_id
                    where ur.user_id = ? and p.code = ?
                )
                """, Boolean.class, userId, code);
        return Boolean.TRUE.equals(allowed);
    }

    @Override
    public Optional<String> contractStatus(UUID contractId) {
        List<String> rows = jdbc.query(
                "select status from business.contract where id = ? and tenant_id = ?::uuid",
                (rs, rowNum) -> rs.getString("status"),
                contractId,
                currentTenant());
        return rows.stream().findFirst();
    }

    @Override
    public boolean transitionContract(UUID contractId, String from, String to, UUID actor) {
        return jdbc.update("""
                update business.contract
                set status = ?, updated_by = ?, updated_at = now()
                where id = ? and tenant_id = ?::uuid and status = ?
                """, to, actor, contractId, currentTenant(), from) == 1;
    }

    @Override
    public boolean conversationOwned(UUID conversationId, UUID userId) {
        Boolean owned = jdbc.queryForObject("""
                select exists (
                    select 1 from business.agent_conversation
                    where id = ? and tenant_id = ?::uuid and owner_user_id = ?
                )
                """, Boolean.class, conversationId, currentTenant(), userId);
        return Boolean.TRUE.equals(owned);
    }

    @Override
    public void insertPending(ApprovalTask task) {
        try {
            jdbc.update("""
                    insert into business.approval_task (
                        id, tenant_id, contract_id, conversation_id, thread_id, status,
                        requested_by, decision, reason, decided_by, version, created_at, updated_at,
                        file_id, version_id)
                    values (?, ?, ?, ?, ?, 'pending',
                            ?, null, null, null, 0, now(), now(), ?, ?)
                    """,
                    task.id(), task.tenantId(), task.contractId(), task.conversationId(),
                    task.threadId(), task.requestedBy(), task.fileId(), task.versionId());
        } catch (DataIntegrityViolationException exception) {
            throw new ApprovalException(HttpStatus.CONFLICT, "该合同已有待审批任务");
        }
    }

    @Override
    public boolean recordReview(UUID approvalId, String reviewJson) {
        if (jdbc.update("""
                update business.approval_task
                set review_result = cast(? as jsonb), updated_at = now()
                where id = ? and tenant_id = ?::uuid and review_result is null
                """, reviewJson, approvalId, currentTenant()) == 1) {
            return true;
        }
        Boolean stored = jdbc.query("""
                select review_result is not null
                from business.approval_task
                where id = ? and tenant_id = ?::uuid
                """, rs -> rs.next() ? rs.getBoolean(1) : null, approvalId, currentTenant());
        return Boolean.TRUE.equals(stored);
    }

    @Override
    public Optional<ApprovalTask> find(UUID approvalId) {
        return jdbc.query(selectTask() + " where id = ? and tenant_id = ?::uuid",
                (rs, rowNum) -> mapTask(rs), approvalId, currentTenant()).stream().findFirst();
    }

    @Override
    public List<ApprovalTask> listPending() {
        return jdbc.query(selectTask() + " where tenant_id = ?::uuid and status = 'pending' order by created_at desc, id desc",
                (rs, rowNum) -> mapTask(rs), currentTenant());
    }

    @Override
    public boolean decide(UUID approvalId, int version, String status, String decision, UUID actor, String reason) {
        return jdbc.update("""
                update business.approval_task
                set status = ?, decision = ?, decided_by = ?, decided_at = now(),
                    reason = ?, version = version + 1, updated_at = now()
                where id = ? and tenant_id = ?::uuid and status = 'pending' and version = ?
                """, status, decision, actor, reason, approvalId, currentTenant(), version) == 1;
    }

    @Override
    public void audit(UUID auditId, UUID approvalId, UUID actor, String action, String detail) {
        jdbc.update("""
                insert into business.approval_audit (id, tenant_id, approval_id, actor_user_id, action, detail)
                values (?, ?::uuid, ?, ?, ?, cast(? as jsonb))
                """, auditId, currentTenant(), approvalId, actor, action, detail);
    }

    @Override
    public List<AuditView> audits(UUID approvalId) {
        return jdbc.query("""
                select id, actor_user_id, action, detail::text as detail, created_at
                from business.approval_audit
                where approval_id = ? and tenant_id = ?::uuid
                order by created_at
                """, (rs, rowNum) -> new AuditView(
                rs.getObject("id", UUID.class),
                rs.getObject("actor_user_id", UUID.class),
                rs.getString("action"),
                rs.getString("detail"),
                instant(rs, "created_at")), approvalId, currentTenant());
    }

    private String currentTenant() {
        return jdbc.queryForObject("select current_setting('app.tenant_id', true)", String.class);
    }

    private static String selectTask() {
        return """
                select id, tenant_id, contract_id, conversation_id, thread_id, status, decision, reason,
                       requested_by, decided_by, version, created_at, decided_at,
                       file_id, version_id, review_result::text as review_result
                from business.approval_task
                """;
    }

    private static ApprovalTask mapTask(ResultSet rs) throws SQLException {
        return new ApprovalTask(
                rs.getObject("id", UUID.class),
                rs.getObject("tenant_id", UUID.class),
                rs.getObject("contract_id", UUID.class),
                rs.getObject("conversation_id", UUID.class),
                rs.getObject("thread_id", UUID.class),
                rs.getString("status"),
                rs.getString("decision"),
                rs.getString("reason"),
                rs.getObject("requested_by", UUID.class),
                rs.getObject("decided_by", UUID.class),
                rs.getInt("version"),
                instant(rs, "created_at"),
                instant(rs, "decided_at"),
                rs.getObject("file_id", UUID.class),
                rs.getObject("version_id", UUID.class),
                rs.getString("review_result"));
    }

    private static Instant instant(ResultSet rs, String column) throws SQLException {
        Object value = rs.getObject(column);
        if (value == null) {
            return null;
        }
        if (value instanceof OffsetDateTime offset) {
            return offset.toInstant();
        }
        if (value instanceof Instant instant) {
            return instant;
        }
        if (value instanceof Timestamp timestamp) {
            return timestamp.toInstant();
        }
        return OffsetDateTime.parse(value.toString()).toInstant();
    }
}
