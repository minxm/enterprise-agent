package com.example.enterprise.policy;

import com.example.enterprise.policy.PolicyViews.PolicyView;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.Optional;
import java.util.UUID;
import org.springframework.context.annotation.Profile;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;

@Repository
@Profile({"dev", "prod"})
public class PolicyRepository {

    private final JdbcTemplate jdbc;

    public PolicyRepository(JdbcTemplate jdbc) {
        this.jdbc = jdbc;
    }

    public void applyTenant(UUID tenantId) {
        jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenantId.toString());
    }

    public void insert(PolicyRow row) {
        jdbc.update("""
                insert into business.policy_document (
                    id, tenant_id, title, file_id, status, created_by, updated_by)
                values (?, ?, ?, ?, ?, ?, ?)
                """, row.id(), row.tenantId(), row.title(), row.fileId(), row.status(),
                row.createdBy(), row.updatedBy());
    }

    public List<PolicyView> list() {
        return jdbc.query("""
                select p.id, p.title, p.status, p.file_id, f.filename, f.media_type, f.byte_size,
                       f.extension, f.checksum_sha256, p.created_by, p.created_at, p.updated_at
                from business.policy_document p
                join business.stored_file f on f.id = p.file_id and f.tenant_id = p.tenant_id
                order by p.created_at desc
                """, (rs, rowNum) -> toView(rs));
    }

    public Optional<PolicyView> find(UUID policyId) {
        List<PolicyView> rows = jdbc.query("""
                select p.id, p.title, p.status, p.file_id, f.filename, f.media_type, f.byte_size,
                       f.extension, f.checksum_sha256, p.created_by, p.created_at, p.updated_at
                from business.policy_document p
                join business.stored_file f on f.id = p.file_id and f.tenant_id = p.tenant_id
                where p.id = ?
                """, (rs, rowNum) -> toView(rs), policyId);
        return rows.stream().findFirst();
    }

    public boolean disable(UUID policyId, UUID actorId) {
        int updated = jdbc.update("""
                update business.policy_document
                set status = 'disabled', updated_by = ?, updated_at = now()
                where id = ? and status = 'active'
                """, actorId, policyId);
        return updated == 1;
    }

    public record PolicyRow(
            UUID id,
            UUID tenantId,
            String title,
            UUID fileId,
            String status,
            UUID createdBy,
            UUID updatedBy) {
    }

    private static PolicyView toView(java.sql.ResultSet rs) throws java.sql.SQLException {
        return new PolicyView(
                rs.getObject("id", UUID.class),
                rs.getString("title"),
                rs.getString("status"),
                rs.getObject("file_id", UUID.class),
                rs.getString("filename"),
                rs.getString("media_type"),
                rs.getLong("byte_size"),
                rs.getString("extension"),
                rs.getString("checksum_sha256"),
                rs.getObject("created_by", UUID.class),
                rs.getObject("created_at", OffsetDateTime.class).toInstant(),
                rs.getObject("updated_at", OffsetDateTime.class).toInstant());
    }
}
