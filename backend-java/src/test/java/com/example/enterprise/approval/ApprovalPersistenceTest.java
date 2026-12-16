package com.example.enterprise.approval;

import com.example.enterprise.auth.AuthenticatedUser;
import java.math.BigDecimal;
import java.sql.SQLException;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.springframework.transaction.support.TransactionTemplate;

import javax.sql.DataSource;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

@EnabledIfEnvironmentVariable(named = "APPROVAL_IT_JDBC_URL", matches = "jdbc:postgresql://127\\.0\\.0\\.1:55630/it_day108_approval")
class ApprovalPersistenceTest {

    @BeforeAll
    static void isolated() {
        String url = System.getenv("APPROVAL_IT_JDBC_URL");
        if (url.contains(":5432/") || url.contains("enterprise") || url.contains("day83")
                || url.contains("it_day105") || url.contains("it_day107")) {
            throw new IllegalStateException("审批持久化测试拒绝非隔离库");
        }
        if (!"business_app".equals(System.getenv("APPROVAL_IT_USER"))) {
            throw new IllegalStateException("审批持久化测试必须使用 business_app");
        }
    }

    @Test
    void persistedDecisionsAreIsolatedAtomicAndAudited() throws Exception {
        DataSource dataSource = dataSource();
        JdbcTemplate jdbc = new JdbcTemplate(dataSource);
        Integer tables = jdbc.queryForObject("""
                select count(*) from information_schema.tables
                where table_schema = 'business' and table_name = 'approval_task'
                """, Integer.class);
        assertEquals(1, tables);
        assertAuditCannotBeUpdated(dataSource);

        UUID tenant = UUID.randomUUID();
        UUID other = UUID.randomUUID();
        UUID submitter = UUID.randomUUID();
        UUID approver = UUID.randomUUID();
        UUID outsider = UUID.randomUUID();
        UUID stranger = UUID.randomUUID();
        UUID contract = UUID.randomUUID();
        UUID rejectedContract = UUID.randomUUID();
        seed(jdbc, tenant, submitter, "contract_manager", "contract:submit", contract, "HT-A-" + contract.toString().substring(0, 8));
        grant(jdbc, tenant, submitter, "contract:read");
        seedUser(jdbc, tenant, approver, "approver", "approval:decide");
        seedUser(jdbc, tenant, stranger, "tenant_admin", "contract:read");
        seed(jdbc, other, outsider, "approver", "approval:decide", UUID.randomUUID(), "HT-B-" + other.toString().substring(0, 8));
        insertContract(jdbc, tenant, rejectedContract, submitter, "HT-C-" + rejectedContract.toString().substring(0, 8));

        ApprovalService service = new ApprovalService(jdbc, new DataSourceTransactionManager(dataSource));
        AuthenticatedUser owner = new AuthenticatedUser(submitter, tenant, "owner");
        AuthenticatedUser decider = new AuthenticatedUser(approver, tenant, "approver");
        ApprovalViews.ApprovalView created = service.create(owner, contract, null);
        assertEquals("pending_review", status(jdbc, tenant, contract));
        assertEquals(1, countForTenant(jdbc, tenant, "select count(*) from business.approval_task where id = ?", created.approvalId()));
        assertThrows(org.springframework.dao.DataIntegrityViolationException.class, () ->
                new TransactionTemplate(new DataSourceTransactionManager(dataSource)).executeWithoutResult(tx -> {
                    jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenant.toString());
                    jdbc.update("""
                            insert into business.approval_task (
                                id, tenant_id, contract_id, thread_id, status, requested_by, version)
                            values (?, ?, ?, ?, 'pending', ?, 0)
                            """, UUID.randomUUID(), tenant, contract, UUID.randomUUID(), submitter);
                }));

        assertEquals(HttpStatus.FORBIDDEN, assertThrows(ApprovalException.class,
                () -> service.approve(owner, created.approvalId(), 0, null)).status());
        assertEquals(HttpStatus.FORBIDDEN, assertThrows(ApprovalException.class,
                () -> service.get(new AuthenticatedUser(stranger, tenant, "reader"), created.approvalId())).status());
        assertEquals(HttpStatus.NOT_FOUND, assertThrows(ApprovalException.class,
                () -> service.get(new AuthenticatedUser(outsider, other, "other"), created.approvalId())).status());

        var pool = Executors.newFixedThreadPool(2);
        try {
            List<Future<Object>> results = new ArrayList<>();
            for (int i = 0; i < 2; i++) {
                results.add(pool.submit(() -> {
                    try {
                        return service.approve(decider, created.approvalId(), 0, "同意");
                    } catch (ApprovalException exception) {
                        return exception;
                    }
                }));
            }
            int wins = 0;
            int conflicts = 0;
            for (Future<Object> result : results) {
                Object value = result.get();
                if (value instanceof ApprovalViews.ApprovalView view && "approved".equals(view.status())) {
                    wins++;
                } else if (value instanceof ApprovalException exception && exception.status() == HttpStatus.CONFLICT) {
                    conflicts++;
                }
            }
            assertEquals(1, wins);
            assertEquals(1, conflicts);
        } finally {
            pool.shutdownNow();
        }
        assertEquals("approved", status(jdbc, tenant, contract));
        assertEquals(1, countForTenant(jdbc, tenant, """
                select count(*) from business.approval_audit
                where approval_id = ? and action = 'approval.approve'
                """, created.approvalId()));

        ApprovalViews.ApprovalView rejected = service.create(owner, rejectedContract, null);
        assertEquals(HttpStatus.BAD_REQUEST, assertThrows(ApprovalException.class,
                () -> service.reject(decider, rejected.approvalId(), 0, " ")).status());
        assertEquals("pending", service.get(decider, rejected.approvalId()).status());
        ApprovalViews.ApprovalView done = service.reject(decider, rejected.approvalId(), 0, "账期过长");
        assertEquals("rejected", done.decision());
        assertEquals("rejected", status(jdbc, tenant, rejectedContract));
        assertTrue(service.audits(decider, rejected.approvalId()).stream()
                .anyMatch(item -> "approval.reject".equals(item.action())));
    }

    @Test
    void reviewAndExecutionTimelinePersistTogetherAndStayTenantScoped() {
        DataSource dataSource = dataSource();
        JdbcTemplate jdbc = new JdbcTemplate(dataSource);
        UUID tenant = UUID.randomUUID();
        UUID other = UUID.randomUUID();
        UUID submitter = UUID.randomUUID();
        UUID decider = UUID.randomUUID();
        UUID outsider = UUID.randomUUID();
        UUID contract = UUID.randomUUID();
        UUID otherContract = UUID.randomUUID();
        seed(jdbc, tenant, submitter, "contract_manager", "contract:submit", contract, "HT-R-" + contract.toString().substring(0, 8));
        grant(jdbc, tenant, submitter, "contract:read");
        seedUser(jdbc, tenant, decider, "approver", "approval:decide");
        seed(jdbc, other, outsider, "approver", "approval:decide", otherContract, "HT-S-" + other.toString().substring(0, 8));

        ApprovalService service = new ApprovalService(jdbc, new DataSourceTransactionManager(dataSource));
        AuthenticatedUser owner = new AuthenticatedUser(submitter, tenant, "owner");
        UUID fileId = UUID.randomUUID();
        UUID versionId = UUID.randomUUID();
        ApprovalViews.ApprovalView created = service.createBound(owner, contract, fileId, versionId);
        service.recordExecutionStarted(owner, created.approvalId());
        String review = """
                {"source":"ingested_document","contractId":"%s","fileId":"%s","versionId":"%s",
                 "method":"model_structured_partial","modelReviewStatus":"partial",
                 "modelBatchSummary":{"total":3,"succeeded":2,"failed":1},"findings":[],"risks":[],"excerpts":[]}
                """.formatted(contract, fileId, versionId).replace("\n", "");
        service.recordReviewEvent(owner, created.approvalId(), """
                event: review_ready
                data: %s

                event: approval_required
                data: {"status":"pending"}

                """.formatted(review));

        ApprovalViews.ApprovalView loaded = service.get(owner, created.approvalId());
        assertTrue(loaded.reviewResult().contains("\"method\":\"model_structured_partial\""));
        assertTrue(loaded.reviewResult().contains("\"event\":\"run_started\""));
        assertTrue(loaded.reviewResult().contains("\"event\":\"review_ready\""));
        assertTrue(loaded.reviewResult().contains("\"event\":\"approval_required\""));
        ApprovalViews.ApprovalCenterView row = service.listCenter(new AuthenticatedUser(decider, tenant, "approver"))
                .stream().filter(item -> item.approvalId().equals(created.approvalId())).findFirst().orElseThrow();
        assertEquals(true, row.reportAvailable());
        assertEquals("model_structured_partial", row.reviewMethod());
        assertEquals("partial", row.modelReviewStatus());
        assertEquals(0, row.riskCount());
        assertEquals("approval_required", row.latestExecutionEvent());
        assertTrue(service.listCenter(new AuthenticatedUser(outsider, other, "approver")).stream()
                .noneMatch(item -> item.approvalId().equals(created.approvalId())));
    }

    private static void assertAuditCannotBeUpdated(DataSource dataSource) throws SQLException {
        try (var connection = dataSource.getConnection();
             var statement = connection.createStatement()) {
            statement.executeUpdate("update business.approval_audit set action = 'approval.create'");
            throw new AssertionError("审计表允许了更新");
        } catch (SQLException exception) {
            assertEquals("42501", exception.getSQLState());
        }
    }

    private static DataSource dataSource() {
        DriverManagerDataSource source = new DriverManagerDataSource(
                System.getenv("APPROVAL_IT_JDBC_URL"),
                System.getenv("APPROVAL_IT_USER"),
                System.getenv("APPROVAL_IT_PASSWORD"));
        source.setDriverClassName("org.postgresql.Driver");
        return source;
    }

    private static void seed(
            JdbcTemplate jdbc, UUID tenant, UUID user, String role, String permission, UUID contract, String contractNo) {
        jdbc.update("insert into business.tenant (id, code, name, status) values (?, ?, ?, 'active')",
                tenant, "t-" + tenant.toString().substring(0, 8), "租户");
        seedUser(jdbc, tenant, user, role, permission);
        insertContract(jdbc, tenant, contract, user, contractNo);
    }

    private static void seedUser(JdbcTemplate jdbc, UUID tenant, UUID user, String role, String permission) {
        new TransactionTemplate(new DataSourceTransactionManager(jdbc.getDataSource())).executeWithoutResult(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenant.toString());
            jdbc.update("""
                    insert into business.app_user (id, tenant_id, login_name, password_hash, display_name, status)
                    values (?, ?, ?, 'not-used', '用户', 'active')
                    """, user, tenant, "u-" + user.toString().substring(0, 8));
            UUID roleId = UUID.randomUUID();
            jdbc.update("insert into business.role (id, tenant_id, code, name) values (?, ?, ?, ?)",
                    roleId, tenant, role, role);
            UUID permissionId = jdbc.queryForObject(
                    "select id from business.permission where code = ?", UUID.class, permission);
            jdbc.update("insert into business.role_permission (role_id, permission_id, tenant_id) values (?, ?, ?)",
                    roleId, permissionId, tenant);
            jdbc.update("insert into business.user_role (user_id, role_id, tenant_id) values (?, ?, ?)",
                    user, roleId, tenant);
        });
    }

    private static void grant(JdbcTemplate jdbc, UUID tenant, UUID user, String permission) {
        new TransactionTemplate(new DataSourceTransactionManager(jdbc.getDataSource())).executeWithoutResult(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenant.toString());
            UUID roleId = jdbc.queryForObject("""
                    select role_id from business.user_role where user_id = ? and tenant_id = ?
                    """, UUID.class, user, tenant);
            UUID permissionId = jdbc.queryForObject(
                    "select id from business.permission where code = ?", UUID.class, permission);
            jdbc.update("insert into business.role_permission (role_id, permission_id, tenant_id) values (?, ?, ?)",
                    roleId, permissionId, tenant);
        });
    }

    private static void insertContract(JdbcTemplate jdbc, UUID tenant, UUID contract, UUID user, String contractNo) {
        new TransactionTemplate(new DataSourceTransactionManager(jdbc.getDataSource())).executeWithoutResult(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenant.toString());
            jdbc.update("""
                    insert into business.contract (
                        id, tenant_id, contract_no, title, contract_type, counterparty_name,
                        amount, currency, status, created_by, updated_by)
                    values (?, ?, ?, '采购合同', '采购', '南方公司', ?, 'CNY', 'draft', ?, ?)
                    """, contract, tenant, contractNo, new BigDecimal("10.00"), user, user);
        });
    }

    private static String status(JdbcTemplate jdbc, UUID tenant, UUID contract) {
        return new TransactionTemplate(new DataSourceTransactionManager(jdbc.getDataSource())).execute(tx -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenant.toString());
            return jdbc.queryForObject(
                    "select status from business.contract where id = ? and tenant_id = ?", String.class, contract, tenant);
        });
    }

    private static int countForTenant(JdbcTemplate jdbc, UUID tenant, String sql, Object... args) {
        Integer count = new TransactionTemplate(new DataSourceTransactionManager(jdbc.getDataSource())).execute(tx -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenant.toString());
            return jdbc.queryForObject(sql, Integer.class, args);
        });
        return count == null ? 0 : count;
    }
}
