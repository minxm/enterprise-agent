package com.example.enterprise.approval;

import java.math.BigDecimal;
import java.util.UUID;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

final class ApprovalPersistenceTestSupport {

    private ApprovalPersistenceTestSupport() {
    }

    static void seed(JdbcTemplate jdbc, UUID tenant, UUID submitter, UUID approver, UUID first, UUID second) {
        jdbc.update("insert into business.tenant (id, code, name, status) values (?, ?, ?, 'active')",
                tenant, "t-" + tenant.toString().substring(0, 8), "租户");
        user(jdbc, tenant, submitter, "contract_manager", "contract:submit");
        grant(jdbc, tenant, submitter, "contract:read");
        user(jdbc, tenant, approver, "approver", "approval:decide");
        contract(jdbc, tenant, first, submitter, "HT-L-" + first.toString().substring(0, 8));
        contract(jdbc, tenant, second, submitter, "HT-M-" + second.toString().substring(0, 8));
    }

    static String status(JdbcTemplate jdbc, UUID tenant, UUID contract) {
        return new TransactionTemplate(new DataSourceTransactionManager(jdbc.getDataSource())).execute(tx -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenant.toString());
            return jdbc.queryForObject(
                    "select status from business.contract where id = ?", String.class, contract);
        });
    }

    private static void user(JdbcTemplate jdbc, UUID tenant, UUID user, String role, String permission) {
        new TransactionTemplate(new DataSourceTransactionManager(jdbc.getDataSource())).executeWithoutResult(tx -> {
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
        new TransactionTemplate(new DataSourceTransactionManager(jdbc.getDataSource())).executeWithoutResult(tx -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenant.toString());
            UUID roleId = jdbc.queryForObject(
                    "select role_id from business.user_role where user_id = ?", UUID.class, user);
            UUID permissionId = jdbc.queryForObject(
                    "select id from business.permission where code = ?", UUID.class, permission);
            jdbc.update("insert into business.role_permission (role_id, permission_id, tenant_id) values (?, ?, ?)",
                    roleId, permissionId, tenant);
        });
    }

    private static void contract(JdbcTemplate jdbc, UUID tenant, UUID contract, UUID user, String contractNo) {
        new TransactionTemplate(new DataSourceTransactionManager(jdbc.getDataSource())).executeWithoutResult(tx -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenant.toString());
            jdbc.update("""
                    insert into business.contract (
                        id, tenant_id, contract_no, title, contract_type, counterparty_name,
                        amount, currency, status, created_by, updated_by)
                    values (?, ?, ?, '采购合同', '采购', '南方公司', ?, 'CNY', 'draft', ?, ?)
                    """, contract, tenant, contractNo, new BigDecimal("10.00"), user, user);
        });
    }
}
