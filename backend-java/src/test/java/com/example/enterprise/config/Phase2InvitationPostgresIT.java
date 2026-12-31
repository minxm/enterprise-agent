package com.example.enterprise.config;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import com.example.enterprise.auth.AuthRepository;
import com.example.enterprise.auth.AuthService;
import com.example.enterprise.auth.AuthenticatedUser;
import com.example.enterprise.auth.JwtService;
import com.example.enterprise.auth.LoginView;
import com.example.enterprise.identity.IdentityException;
import com.example.enterprise.identity.IdentityRepository;
import com.example.enterprise.identity.IdentityService;
import com.example.enterprise.identity.PasswordHasher;
import com.example.enterprise.identity.TenantContext;
import com.example.enterprise.invitation.InvitationRepository;
import com.example.enterprise.invitation.InvitationRequests.AcceptInvitationRequest;
import com.example.enterprise.invitation.InvitationRequests.CreateInvitationRequest;
import com.example.enterprise.invitation.InvitationRequests.PreviewInvitationRequest;
import com.example.enterprise.invitation.InvitationService;
import com.example.enterprise.invitation.InvitationTokens;
import com.example.enterprise.invitation.InvitationViews.InvitationAccepted;
import com.example.enterprise.invitation.InvitationViews.InvitationCreated;
import com.example.enterprise.registration.RegistrationRequest;
import com.example.enterprise.registration.RegistrationService;
import com.example.enterprise.registration.RegistrationView;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.DriverManager;
import java.time.Clock;
import java.time.Duration;
import java.sql.SQLException;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import javax.sql.DataSource;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.slf4j.LoggerFactory;
import org.springframework.context.annotation.AnnotationConfigApplicationContext;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.dao.DataAccessException;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.annotation.EnableTransactionManagement;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * Real PostgreSQL checks for employee invitations.
 * Connects only to the phase2_it database on 127.0.0.1:55640 as business_app.
 * Schema changes go through {@link BusinessSchemaMigration#runOnce} as business_migrator.
 */
@EnabledIfEnvironmentVariable(named = "PHASE2_IT_DATABASE", matches = "phase2_it")
class Phase2InvitationPostgresIT {

    private static final String URL = "jdbc:postgresql://127.0.0.1:55640/phase2_it";
    private static final String PASSWORD = "Accept-Strong-2026!";
    private static final String JWT_SECRET = "phase2-it-invitation-test-secret-32";

    private static AnnotationConfigApplicationContext context;
    private static JdbcTemplate jdbc;
    private static TransactionTemplate tx;
    private static IdentityRepository identities;
    private static IdentityService identity;
    private static InvitationService invitations;
    private static RegistrationService registration;
    private static AuthService auth;
    private static JwtService tokens;
    private static PasswordHasher passwords;
    private static int migrationsExecuted = -1;

    @BeforeAll
    static void migrateThenConnectAsApplicationRole() {
        requireTarget();
        String migratorPassword = System.getenv("BUSINESS_MIGRATOR_PASSWORD");
        try {
            migrationsExecuted = BusinessSchemaMigration.runOnce(URL, "business_migrator", migratorPassword);
        } catch (RuntimeException ex) {
            throw new IllegalStateException("migration failed: " + redact(ex, migratorPassword), ex.getCause());
        }
        HikariConfig pool = new HikariConfig();
        pool.setJdbcUrl(URL);
        pool.setUsername("business_app");
        pool.setPassword(System.getenv("BUSINESS_APP_PASSWORD"));
        pool.setPoolName("phase2-it-business-app");
        pool.setMaximumPoolSize(8);
        pool.setConnectionInitSql("SET search_path TO business");
        HikariDataSource dataSource = new HikariDataSource(pool);
        context = new AnnotationConfigApplicationContext();
        context.registerBean(DataSource.class, () -> dataSource);
        context.register(Wiring.class);
        context.refresh();
        jdbc = context.getBean(JdbcTemplate.class);
        tx = new TransactionTemplate(context.getBean(PlatformTransactionManager.class));
        identities = context.getBean(IdentityRepository.class);
        identity = context.getBean(IdentityService.class);
        invitations = context.getBean(InvitationService.class);
        registration = context.getBean(RegistrationService.class);
        auth = context.getBean(AuthService.class);
        tokens = context.getBean(JwtService.class);
        passwords = context.getBean(PasswordHasher.class);
        BusinessSchemaGuard.verify(dataSource);
        assertDatabaseIdentity();
    }

    @AfterAll
    static void closeContext() {
        try {
            assertNoTenantMissingEmployeeRoles();
        } finally {
            if (context != null) {
                context.close();
            }
        }
    }

    @AfterEach
    void clearRequestState() {
        TenantContext.clear();
        org.springframework.security.core.context.SecurityContextHolder.clearContext();
    }

    @Test
    void migrationHistoryIsV1ThroughV14() {
        assertTrue(migrationsExecuted >= 0, "unexpected migration count");
        List<String> versions = jdbc.query(
                "select version || ':' || success from business.flyway_schema_history order by installed_rank",
                (rs, row) -> rs.getString(1));
        assertEquals(List.of(
                "1:true", "2:true", "3:true", "4:true", "5:true",
                "6:true", "7:true", "8:true", "9:true", "10:true", "11:true", "12:true", "13:true",
                "14:true"), versions);
        Integer failed = jdbc.queryForObject(
                "select count(*) from business.flyway_schema_history where not success", Integer.class);
        assertEquals(0, failed);
        int again = BusinessSchemaMigration.runOnce(URL, "business_migrator", System.getenv("BUSINESS_MIGRATOR_PASSWORD"));
        assertEquals(0, again);
        System.out.println("PHASE2_MIGRATION executed=" + migrationsExecuted + " repeat=0 versions=" + versions);
    }

    @Test
    void invitationSchemaConstraintsRlsAndGrants() {
        Integer forced = jdbc.queryForObject("""
                select count(*)
                from pg_class c
                join pg_namespace n on n.oid = c.relnamespace
                where n.nspname = 'business'
                  and c.relname in ('employee_invitation', 'employee_invitation_audit')
                  and c.relrowsecurity and c.relforcerowsecurity
                """, Integer.class);
        assertEquals(2, forced);
        Integer deferred = jdbc.queryForObject("""
                select count(*)
                from pg_constraint
                where conname = 'employee_invitation_state_check'
                  and condeferrable and condeferred
                """, Integer.class);
        assertEquals(1, deferred);
        Integer indexes = jdbc.queryForObject("""
                select count(*)
                from pg_indexes
                where schemaname = 'business'
                  and indexname in (
                    'employee_invitation_one_pending',
                    'employee_invitation_tenant_created_idx',
                    'employee_invitation_token_hash_unique',
                    'employee_invitation_audit_tenant_idx')
                """, Integer.class);
        assertEquals(4, indexes);
        assertTrue(privilege("business.employee_invitation", "SELECT"));
        assertTrue(privilege("business.employee_invitation", "INSERT"));
        assertTrue(privilege("business.employee_invitation", "UPDATE"));
        assertFalse(privilege("business.employee_invitation", "DELETE"));
        assertTrue(privilege("business.employee_invitation_audit", "SELECT"));
        assertTrue(privilege("business.employee_invitation_audit", "INSERT"));
        assertFalse(privilege("business.employee_invitation_audit", "UPDATE"));
        assertFalse(privilege("business.employee_invitation_audit", "DELETE"));
        assertTrue(privilege("business.flyway_schema_history", "SELECT"));
        assertFalse(privilege("business.flyway_schema_history", "INSERT"));
        assertFalse(privilege("business.flyway_schema_history", "UPDATE"));
        assertFalse(privilege("business.flyway_schema_history", "DELETE"));
        assertFalse(privilege("business.flyway_schema_history", "TRUNCATE"));
        assertTrue(privilege("business.policy_document", "SELECT"));
        assertTrue(privilege("business.policy_document", "INSERT"));
        assertTrue(privilege("business.policy_document", "UPDATE"));
        assertFalse(privilege("business.policy_document", "DELETE"));
        assertEquals("42501", sqlState(assertThrows(DataAccessException.class, () -> jdbc.update(
                "delete from business.policy_document"))));
        Boolean schemaCreate = jdbc.queryForObject(
                "select has_schema_privilege('business_app', 'business', 'CREATE')", Boolean.class);
        assertFalse(Boolean.TRUE.equals(schemaCreate));
        Boolean migratorMember = jdbc.queryForObject(
                "select pg_has_role('business_app', 'business_migrator', 'member')", Boolean.class);
        assertFalse(Boolean.TRUE.equals(migratorMember));
        assertEquals("42501", sqlState(assertThrows(DataAccessException.class, () ->
                jdbc.execute("create table business.phase2_it_should_not_exist(id int)"))));
        String createdTable = jdbc.query(
                "select to_regclass('business.phase2_it_should_not_exist')::text",
                rs -> rs.next() ? rs.getString(1) : null);
        assertEquals(null, createdTable);
        assertEquals("42501", sqlState(assertThrows(DataAccessException.class, () -> jdbc.update("""
                insert into business.flyway_schema_history
                    (installed_rank, description, type, script, checksum, installed_by, execution_time, success)
                values (1000, 'forged', 'SQL', 'forged.sql', 0, 'business_app', 0, true)
                """))));
    }

    @Test
    void adminCreatesDigestOnlyInvitationForCurrentTenant() throws Exception {
        TenantFixture admin = registerAdmin("create");
        ObjectMapper mapper = new ObjectMapper();
        assertThrows(Exception.class, () -> mapper.readValue(
                "{\"loginName\":\"clerk01\",\"roleCode\":\"approver\",\"tenantId\":\"" + UUID.randomUUID() + "\"}",
                CreateInvitationRequest.class));
        String login = "clerk" + suffix();
        ListAppender<ILoggingEvent> logs = attachLogs();
        InvitationCreated created;
        try {
            created = asAdmin(admin, () -> invitations.create(
                    admin.user(), new CreateInvitationRequest(login, "approver")));
        } finally {
            detachLogs(logs);
        }
        Issued issued = issued(created);
        assertFalse(logsContainSecret(logs, issued.token()), "plaintext token entered a log event");
        assertEquals(admin.tenantCode, issued.tenantCode());
        assertEquals("pending", created.status());
        StoredInvite stored = readInvite(admin.tenantId, created.id());
        assertEquals(admin.tenantId, stored.tenantId());
        assertEquals(login, stored.loginName());
        assertEquals("approver", stored.roleCode());
        assertEquals(InvitationTokens.sha256(issued.token()), stored.tokenHash());
        if (stored.tokenHash().equals(issued.token()) || stored.rowText().contains(issued.token())) {
            throw new AssertionError("plaintext token stored");
        }
        String audit = readAudit(admin.tenantId, created.id());
        if (audit.contains(issued.token())) {
            throw new AssertionError("plaintext token stored in audit");
        }
        assertTrue(audit.contains("invitation.create"));
        assertTrue(audit.contains(login));
        TenantContext.set(admin.tenantId);
        try {
            var listed = invitations.list(admin.user());
            assertTrue(listed.stream().anyMatch(item -> created.id().equals(item.id())));
        } finally {
            TenantContext.clear();
        }
        var preview = invitations.preview(new PreviewInvitationRequest(admin.tenantCode, issued.token()));
        assertEquals(login, preview.loginName());
        assertEquals("审批人", preview.roleName());
    }

    @Test
    void unauthorizedCallerAndIllegalRoleCannotCreate() {
        TenantFixture admin = registerAdmin("guard");
        TenantFixture other = registerAdmin("other");
        UUID employeeId = asAdmin(admin, () -> identity.createUser("emp" + suffix(), PASSWORD, "Employee").id());
        UUID roleId = tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, admin.tenantId.toString());
            return jdbc.queryForObject(
                    "select id from business.role where code = 'contract_manager'", UUID.class);
        });
        asAdmin(admin, () -> {
            identity.assignRole(employeeId, roleId);
            return null;
        });
        IdentityException forbidden = assertThrows(IdentityException.class, () -> asAdmin(admin, () ->
                invitations.create(
                        new AuthenticatedUser(employeeId, admin.tenantId, "employee", 0),
                        new CreateInvitationRequest("nope" + suffix(), "approver"))));
        assertEquals(HttpStatus.FORBIDDEN, forbidden.status());
        IdentityException foreign = assertThrows(IdentityException.class, () -> {
            TenantContext.set(admin.tenantId);
            try {
                invitations.create(other.user(), new CreateInvitationRequest("nope" + suffix(), "approver"));
            } finally {
                TenantContext.clear();
            }
        });
        assertEquals(HttpStatus.FORBIDDEN, foreign.status());
        IdentityException badRole = assertThrows(IdentityException.class, () -> asAdmin(admin, () ->
                invitations.create(admin.user(), new CreateInvitationRequest("nope" + suffix(), "tenant_admin"))));
        assertEquals(HttpStatus.BAD_REQUEST, badRole.status());
        assertThrows(DataAccessException.class, () -> tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, admin.tenantId.toString());
            jdbc.update("""
                    insert into business.employee_invitation (
                        id, tenant_id, login_name, role_code, token_hash, created_by, status, expires_at)
                    values (?::uuid, ?::uuid, 'badrole01', 'tenant_admin',
                            'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                            ?::uuid, 'pending', now() + interval '1 day')
                    """, UUID.randomUUID(), admin.tenantId, admin.adminId);
            return null;
        }));
        String pendingLogin = "pend" + suffix();
        asAdmin(admin, () -> invitations.create(admin.user(), new CreateInvitationRequest(pendingLogin, "contract_manager")));
        IdentityException duplicate = assertThrows(IdentityException.class, () -> asAdmin(admin, () ->
                invitations.create(admin.user(), new CreateInvitationRequest(pendingLogin, "contract_manager"))));
        assertEquals(HttpStatus.CONFLICT, duplicate.status());
        assertEquals("该登录名已有未过期的邀请", duplicate.getMessage());
    }

    @Test
    void acceptCreatesAccountInInvitedTenantWithEncodedPassword() {
        TenantFixture admin = registerAdmin("accept");
        String login = "join" + suffix();
        Issued issued = issue(admin, login, "contract_manager");
        InvitationAccepted accepted = invitations.accept(new AcceptInvitationRequest(
                admin.tenantCode, issued.token(), "Joined User", PASSWORD, null));
        assertEquals(admin.tenantCode, accepted.tenantCode());
        assertEquals(login, accepted.loginName());
        StoredUser user = readUser(admin.tenantId, login);
        assertEquals(admin.tenantId, user.tenantId());
        assertEquals("contract_manager", user.roleCode());
        if (user.passwordHash() == null
                || !user.passwordHash().startsWith("$2")
                || user.passwordHash().equals(PASSWORD)
                || !passwords.matches(PASSWORD, user.passwordHash())) {
            throw new AssertionError("password encoding mismatch");
        }
        StoredInvite stored = readInvite(admin.tenantId, issued.id());
        assertEquals("accepted", stored.status());
        assertEquals(user.id(), stored.acceptedUserId());
        assertTrue(readAudit(admin.tenantId, issued.id()).contains("invitation.accept"));
        TenantFixture elsewhere = registerAdmin("elsewhere");
        String shared = "same" + suffix();
        issue(admin, shared, "approver");
        Issued otherInvite = issue(elsewhere, shared, "approver");
        invitations.accept(new AcceptInvitationRequest(
                elsewhere.tenantCode, otherInvite.token(), "Other Tenant", PASSWORD, shared));
        assertEquals(elsewhere.tenantId, readUser(elsewhere.tenantId, shared).tenantId());
    }

    @Test
    void badExpiredRevokedAndUsedTokensAreRejected() {
        TenantFixture admin = registerAdmin("reject");
        Issued pending = issue(admin, "live" + suffix(), "approver");
        IdentityException wrong = assertThrows(IdentityException.class, () -> invitations.accept(new AcceptInvitationRequest(
                admin.tenantCode, rotate(pending.token()), "Nobody", PASSWORD, null)));
        assertEquals("邀请无效", wrong.getMessage());
        IdentityException wrongTenant = assertThrows(IdentityException.class, () -> invitations.accept(new AcceptInvitationRequest(
                "missing-tenant-code", pending.token(), "Nobody", PASSWORD, null)));
        assertEquals("邀请无效", wrongTenant.getMessage());
        tx.executeWithoutResult(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, admin.tenantId.toString());
            jdbc.update(
                    "update business.employee_invitation set expires_at = now() - interval '1 minute' where id = ?",
                    pending.id());
        });
        IdentityException expired = assertThrows(IdentityException.class, () -> invitations.accept(new AcceptInvitationRequest(
                admin.tenantCode, pending.token(), "Nobody", PASSWORD, null)));
        assertEquals("邀请已过期", expired.getMessage());
        assertEquals("pending", readInvite(admin.tenantId, pending.id()).status());

        Issued revoked = issue(admin, "undo" + suffix(), "approver");
        asAdmin(admin, () -> {
            invitations.revoke(admin.user(), revoked.id());
            return null;
        });
        IdentityException revokedError = assertThrows(IdentityException.class, () -> invitations.accept(new AcceptInvitationRequest(
                admin.tenantCode, revoked.token(), "Nobody", PASSWORD, null)));
        assertEquals("邀请已撤销", revokedError.getMessage());

        Issued used = issue(admin, "once" + suffix(), "approver");
        invitations.accept(new AcceptInvitationRequest(admin.tenantCode, used.token(), "Once", PASSWORD, null));
        IdentityException usedError = assertThrows(IdentityException.class, () -> invitations.accept(new AcceptInvitationRequest(
                admin.tenantCode, used.token(), "Twice", PASSWORD, null)));
        assertEquals("邀请已使用", usedError.getMessage());
        assertEquals(1, countUsers(admin.tenantId, used.login()));
    }

    @Test
    void acceptIgnoresAttemptToChangeTenantRoleOrLogin() {
        TenantFixture admin = registerAdmin("bind");
        TenantFixture other = registerAdmin("bind-other");
        String login = "role" + suffix();
        Issued issued = issue(admin, login, "approver");
        IdentityException mismatch = assertThrows(IdentityException.class, () -> invitations.accept(new AcceptInvitationRequest(
                admin.tenantCode, issued.token(), "Role User", PASSWORD, "someoneelse")));
        assertEquals("邀请对象不一致", mismatch.getMessage());
        assertEquals("pending", readInvite(admin.tenantId, issued.id()).status());
        IdentityException otherTenant = assertThrows(IdentityException.class, () -> invitations.accept(new AcceptInvitationRequest(
                other.tenantCode, issued.token(), "Role User", PASSWORD, null)));
        assertEquals("邀请无效", otherTenant.getMessage());
        assertEquals(0, countUsers(other.tenantId, login));
        invitations.accept(new AcceptInvitationRequest(admin.tenantCode, issued.token(), "Role User", PASSWORD, login));
        assertEquals("approver", readUser(admin.tenantId, login).roleCode());
        assertEquals(0, countUsers(other.tenantId, login));
    }

    @Test
    void duplicateLoginRollsBackTheClaim() {
        TenantFixture admin = registerAdmin("dup");
        String login = "dup" + suffix();
        Issued issued = issue(admin, login, "approver");
        asAdmin(admin, () -> identity.createUser(login, PASSWORD, "Already"));
        IdentityException conflict = assertThrows(IdentityException.class, () -> invitations.accept(new AcceptInvitationRequest(
                admin.tenantCode, issued.token(), "Already", PASSWORD, null)));
        assertEquals("同一租户内登录名已存在", conflict.getMessage());
        StoredInvite stored = readInvite(admin.tenantId, issued.id());
        assertEquals("pending", stored.status());
        assertEquals(null, stored.acceptedUserId());
        assertEquals(1, countUsers(admin.tenantId, login));
        assertEquals(0, countRoles(admin.tenantId, login));
    }

    @Test
    void missingRoleRollsBackTheClaim() {
        TenantFixture admin = registerAdmin("norole");
        String login = "norole" + suffix();
        Issued issued = issue(admin, login, "approver");
        tx.executeWithoutResult(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, admin.tenantId.toString());
            jdbc.update("""
                    delete from business.role_permission
                    where role_id in (select id from business.role where code = 'approver')
                    """);
            jdbc.update("delete from business.role where code = 'approver'");
        });
        try {
            IdentityException unavailable = assertThrows(IdentityException.class, () -> invitations.accept(new AcceptInvitationRequest(
                    admin.tenantCode, issued.token(), "No Role", PASSWORD, null)));
            assertEquals("邀请角色不可用", unavailable.getMessage());
            assertEquals("pending", readInvite(admin.tenantId, issued.id()).status());
            assertEquals(0, countUsers(admin.tenantId, login));
        } finally {
            restoreStandardRole(admin.tenantId, "approver", "审批人", List.of("contract:read", "approval:decide"));
        }
        assertEquals(Set.of("contract:read", "approval:decide"), rolePermissions(admin.tenantId, "approver"));
    }

    @Test
    void v12BackfillLetsAdminOnlyTenantAcceptInvitation() throws Exception {
        IncompleteTenant incomplete = createAdminOnlyTenant();
        assertEquals(1, roleCount(incomplete.tenantId));
        assertEquals(Set.of("tenant_admin"), roleCodes(incomplete.tenantId));
        UUID adminRoleId = roleId(incomplete.tenantId, "tenant_admin");
        applyV12Sql();
        assertEquals(3, roleCount(incomplete.tenantId));
        assertEquals(adminRoleId, roleId(incomplete.tenantId, "tenant_admin"));
        assertEquals(Set.of("contract:read", "approval:decide"), rolePermissions(incomplete.tenantId, "approver"));
        assertEquals(
                Set.of("contract:read", "contract:write", "contract:submit"),
                rolePermissions(incomplete.tenantId, "contract_manager"));
        assertFalse(rolePermissions(incomplete.tenantId, "approver").contains("contract:submit"));
        UUID managerId = roleId(incomplete.tenantId, "contract_manager");
        UUID approverId = roleId(incomplete.tenantId, "approver");
        applyV12Sql();
        assertEquals(3, roleCount(incomplete.tenantId));
        assertEquals(managerId, roleId(incomplete.tenantId, "contract_manager"));
        assertEquals(approverId, roleId(incomplete.tenantId, "approver"));

        TenantFixture admin = new TenantFixture(
                incomplete.tenantId, incomplete.adminId, incomplete.tenantCode, incomplete.adminLogin);
        String approverLogin = "v12a" + suffix();
        Issued approverInvite = issue(admin, approverLogin, "approver");
        invitations.accept(new AcceptInvitationRequest(
                admin.tenantCode, approverInvite.token(), "Backfilled Approver", PASSWORD, null));
        assertEquals("approver", readUser(admin.tenantId, approverLogin).roleCode());
        TenantContext.set(admin.tenantId);
        try {
            UUID accepted = readUser(admin.tenantId, approverLogin).id();
            assertTrue(identity.hasPermission(accepted, "contract:read"));
            assertTrue(identity.hasPermission(accepted, "approval:decide"));
            assertFalse(identity.hasPermission(accepted, "contract:submit"));
            assertFalse(identity.hasPermission(accepted, "tenant:manage"));
        } finally {
            TenantContext.clear();
        }

        String managerLogin = "v12m" + suffix();
        Issued managerInvite = issue(admin, managerLogin, "contract_manager");
        invitations.accept(new AcceptInvitationRequest(
                admin.tenantCode, managerInvite.token(), "Backfilled Manager", PASSWORD, null));
        assertEquals("contract_manager", readUser(admin.tenantId, managerLogin).roleCode());

        TenantFixture other = registerAdmin("v12-other");
        Integer leaked = tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, other.tenantId.toString());
            return jdbc.queryForObject(
                    "select count(*) from business.role where id in (?, ?)",
                    Integer.class, managerId, approverId);
        });
        assertEquals(0, leaked);
        IdentityException crossed = assertThrows(IdentityException.class, () -> asAdmin(other, () -> {
            identity.assignRole(other.adminId, approverId);
            return null;
        }));
        assertEquals("角色不存在", crossed.getMessage());
    }

    @Test
    void completeTenantKeepsRoleIdsWhenV12SqlRunsAgain() throws Exception {
        TenantFixture admin = registerAdmin("v12-complete");
        UUID adminRole = roleId(admin.tenantId, "tenant_admin");
        UUID managerRole = roleId(admin.tenantId, "contract_manager");
        UUID approverRole = roleId(admin.tenantId, "approver");
        Set<String> adminPerms = rolePermissions(admin.tenantId, "tenant_admin");
        applyV12Sql();
        assertEquals(3, roleCount(admin.tenantId));
        assertEquals(adminRole, roleId(admin.tenantId, "tenant_admin"));
        assertEquals(managerRole, roleId(admin.tenantId, "contract_manager"));
        assertEquals(approverRole, roleId(admin.tenantId, "approver"));
        assertEquals(adminPerms, rolePermissions(admin.tenantId, "tenant_admin"));
        assertEquals(
                "b2222222-2222-4222-8222-222222222202",
                fixtureRoleId("v12-complete-20261222", "contract_manager"));
        assertEquals(
                Set.of("approval:decide", "contract:read", "contract:submit"),
                fixtureRolePermissions("v12-drift-20261222", "approver"));
    }

    @Test
    void auditInsertFailureRollsBackTheClaim() {
        TenantFixture admin = registerAdmin("audit");
        String login = "audit" + suffix();
        Issued issued = issue(admin, login, "contract_manager");
        try {
            asMigrator("revoke insert on table business.employee_invitation_audit from business_app");
            assertThrows(DataAccessException.class, () -> invitations.accept(new AcceptInvitationRequest(
                    admin.tenantCode, issued.token(), "Audit Fail", PASSWORD, null)));
            assertEquals("pending", readInvite(admin.tenantId, issued.id()).status());
            assertEquals(0, countUsers(admin.tenantId, login));
            assertFalse(readAudit(admin.tenantId, issued.id()).contains("invitation.accept"));
        } finally {
            asMigrator("grant insert on table business.employee_invitation_audit to business_app");
        }
        assertTrue(privilege("business.employee_invitation_audit", "INSERT"));
    }

    @Test
    void concurrentAcceptAllowsOnlyOneAccount() throws Exception {
        TenantFixture admin = registerAdmin("race");
        String login = "race" + suffix();
        Issued issued = issue(admin, login, "approver");
        CountDownLatch start = new CountDownLatch(1);
        ExecutorService pool = Executors.newFixedThreadPool(2);
        try {
            Future<Object> first = pool.submit(() -> acceptAfter(start, admin.tenantCode, issued.token(), "Race One"));
            Future<Object> second = pool.submit(() -> acceptAfter(start, admin.tenantCode, issued.token(), "Race Two"));
            start.countDown();
            List<Object> results = List.of(first.get(30, TimeUnit.SECONDS), second.get(30, TimeUnit.SECONDS));
            long winners = results.stream().filter(InvitationAccepted.class::isInstance).count();
            long losers = results.stream().filter(item -> item instanceof IdentityException exception
                    && "邀请已使用".equals(exception.getMessage())).count();
            assertEquals(1, winners);
            assertEquals(1, losers);
        } finally {
            pool.shutdownNow();
        }
        assertEquals(1, countUsers(admin.tenantId, login));
        assertEquals(1, countRoles(admin.tenantId, login));
        StoredInvite stored = readInvite(admin.tenantId, issued.id());
        assertEquals("accepted", stored.status());
        assertEquals(readUser(admin.tenantId, login).id(), stored.acceptedUserId());
        assertEquals(1, countAudit(admin.tenantId, issued.id(), "invitation.accept"));
    }

    @Test
    void tenantsCannotSeeOrChangeEachOthersInvitations() {
        TenantFixture left = registerAdmin("left");
        TenantFixture right = registerAdmin("right");
        Issued leftInvite = issue(left, "left" + suffix(), "approver");
        Issued rightInvite = issue(right, "right" + suffix(), "contract_manager");
        Integer visibleToRight = tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, right.tenantId.toString());
            return jdbc.queryForObject(
                    "select count(*) from business.employee_invitation where id = ?",
                    Integer.class, leftInvite.id());
        });
        assertEquals(0, visibleToRight);
        Integer updated = tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, right.tenantId.toString());
            return jdbc.update(
                    "update business.employee_invitation set login_name = 'hijacked1' where id = ?",
                    leftInvite.id());
        });
        assertEquals(0, updated);
        assertEquals(leftInvite.login(), readInvite(left.tenantId, leftInvite.id()).loginName());
        Integer withoutTenant = tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', '', true)", String.class);
            return jdbc.queryForObject("select count(*) from business.employee_invitation", Integer.class);
        });
        assertEquals(0, withoutTenant);
        IdentityException hidden = assertThrows(IdentityException.class, () -> asAdmin(right, () -> {
            invitations.revoke(right.user(), leftInvite.id());
            return null;
        }));
        assertEquals(HttpStatus.NOT_FOUND, hidden.status());
        assertEquals("pending", readInvite(left.tenantId, leftInvite.id()).status());
        assertEquals("pending", readInvite(right.tenantId, rightInvite.id()).status());
        TenantContext.set(left.tenantId);
        try {
            assertTrue(identity.hasPermission(left.adminId, "tenant:manage"));
            assertTrue(identity.hasPermission(left.adminId, "approval:decide"));
        } finally {
            TenantContext.clear();
        }
        invitations.accept(new AcceptInvitationRequest(
                right.tenantCode, rightInvite.token(), "Right User", PASSWORD, null));
        UUID accepted = readUser(right.tenantId, readInvite(right.tenantId, rightInvite.id()).loginName()).id();
        TenantContext.set(right.tenantId);
        try {
            assertTrue(identity.hasPermission(accepted, "contract:write"));
            assertFalse(identity.hasPermission(accepted, "tenant:manage"));
            assertFalse(identity.hasPermission(accepted, "approval:decide"));
        } finally {
            TenantContext.clear();
        }
    }

    @Test
    void registrationAndLoginWorkOnThisDatabase() {
        String login = "reg" + suffix();
        RegistrationView registered = registration.register(
                new RegistrationRequest("Phase2 IT Co " + login, "Owner", login, PASSWORD));
        LoginView loggedIn = auth.login(registered.tenantCode(), registered.loginName(), PASSWORD);
        assertEquals(registered.loginName(), loggedIn.user().loginName());
        assertEquals(registered.tenantCode(), loggedIn.tenant().code());
        var parsed = tokens.parse(loggedIn.token());
        assertTrue(parsed.isPresent());
        assertEquals(loggedIn.tenant().id(), parsed.get().tenantId());
        assertEquals(loggedIn.user().id(), parsed.get().userId());
        IdentityException rejected = assertThrows(IdentityException.class, () ->
                auth.login(registered.tenantCode(), registered.loginName(), "Wrong-Password-2026!"));
        assertEquals(HttpStatus.UNAUTHORIZED, rejected.status());
        UUID tenantId = loggedIn.tenant().id();
        TenantContext.set(tenantId);
        try {
            assertTrue(identity.hasPermission(loggedIn.user().id(), "tenant:manage"));
            assertTrue(identity.hasPermission(loggedIn.user().id(), "memory:read_tenant"));
        } finally {
            TenantContext.clear();
        }
    }

    private static void assertDatabaseIdentity() {
        String database = jdbc.queryForObject("select current_database()", String.class);
        String user = jdbc.queryForObject("select current_user", String.class);
        Boolean superuser = jdbc.queryForObject(
                "select rolsuper from pg_roles where rolname = current_user", Boolean.class);
        String version = jdbc.queryForObject("select current_setting('server_version')", String.class);
        assertEquals("phase2_it", database);
        assertEquals("business_app", user);
        assertFalse(Boolean.TRUE.equals(superuser));
        assertTrue(version.startsWith("16.15"));
        System.out.println("PHASE2_DB_IDENTITY database=" + database
                + " user=" + user
                + " rolsuper=" + superuser
                + " server_version=" + version
                + " jdbc_target=127.0.0.1:55640/phase2_it");
    }

    private static void requireTarget() {
        if (!"phase2_it".equals(System.getenv("PHASE2_IT_DATABASE"))
                || !"phase2_it".equals(System.getenv("POSTGRES_DB"))
                || !"55640".equals(System.getenv("POSTGRES_PORT"))
                || !"127.0.0.1".equals(System.getenv("POSTGRES_HOST"))) {
            throw new IllegalStateException("refused database target");
        }
        String appPassword = System.getenv("BUSINESS_APP_PASSWORD");
        String migratorPassword = System.getenv("BUSINESS_MIGRATOR_PASSWORD");
        if (appPassword == null || appPassword.isBlank() || migratorPassword == null || migratorPassword.isBlank()) {
            throw new IllegalStateException("phase2 it credentials missing");
        }
    }

    private static String redact(RuntimeException ex, String secret) {
        String text = ex.getMessage() == null ? ex.getClass().getSimpleName() : ex.getMessage();
        if (secret != null && !secret.isBlank()) {
            text = text.replace(secret, "***");
        }
        String appPassword = System.getenv("BUSINESS_APP_PASSWORD");
        if (appPassword != null && !appPassword.isBlank()) {
            text = text.replace(appPassword, "***");
        }
        String lower = text.toLowerCase();
        if (lower.contains("password") || text.contains("jdbc:")) {
            return ex.getClass().getSimpleName();
        }
        return text;
    }

    private TenantFixture registerAdmin(String label) {
        String login = "adm" + suffix();
        RegistrationView view = registration.register(
                new RegistrationRequest("Phase2 " + label + " " + login, "Admin", login, PASSWORD));
        UUID tenantId = jdbc.queryForObject(
                "select id from business.tenant where code = ?", UUID.class, view.tenantCode());
        UUID adminId = tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenantId.toString());
            return jdbc.queryForObject(
                    "select id from business.app_user where login_name = ?", UUID.class, login);
        });
        return new TenantFixture(tenantId, adminId, view.tenantCode(), login);
    }

    private Issued issue(TenantFixture admin, String login, String role) {
        InvitationCreated created = asAdmin(admin, () ->
                invitations.create(admin.user(), new CreateInvitationRequest(login, role)));
        return issued(created);
    }

    private static Issued issued(InvitationCreated created) {
        String fragment = created.invitePath().substring(created.invitePath().indexOf('#') + 1);
        int dot = fragment.indexOf('.');
        return new Issued(
                created.id(), fragment.substring(0, dot), fragment.substring(dot + 1), created.loginName());
    }

    private <T> T asAdmin(TenantFixture admin, java.util.function.Supplier<T> action) {
        TenantContext.set(admin.tenantId);
        try {
            return action.get();
        } finally {
            TenantContext.clear();
        }
    }

    private StoredInvite readInvite(UUID tenantId, UUID invitationId) {
        return tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenantId.toString());
            return jdbc.queryForObject("""
                    select tenant_id, login_name, role_code, token_hash, status, accepted_user_id,
                           concat_ws('|', login_name, role_code, token_hash, status)
                    from business.employee_invitation
                    where id = ?
                    """, (rs, row) -> new StoredInvite(
                    rs.getObject(1, UUID.class),
                    rs.getString(2),
                    rs.getString(3),
                    rs.getString(4),
                    rs.getString(5),
                    rs.getObject(6, UUID.class),
                    rs.getString(7)), invitationId);
        });
    }

    private String readAudit(UUID tenantId, UUID invitationId) {
        return tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenantId.toString());
            List<String> rows = jdbc.query(
                    "select action || ':' || detail::text from business.employee_invitation_audit where invitation_id = ?",
                    (rs, row) -> rs.getString(1), invitationId);
            return String.join("\n", rows);
        });
    }

    private StoredUser readUser(UUID tenantId, String login) {
        return tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenantId.toString());
            return jdbc.queryForObject("""
                    select u.id, u.tenant_id, u.password_hash, r.code
                    from business.app_user u
                    join business.user_role ur on ur.user_id = u.id
                    join business.role r on r.id = ur.role_id
                    where u.login_name = ?
                    """, (rs, row) -> new StoredUser(
                    rs.getObject(1, UUID.class),
                    rs.getObject(2, UUID.class),
                    rs.getString(3),
                    rs.getString(4)), login);
        });
    }

    private int countUsers(UUID tenantId, String login) {
        Integer count = tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenantId.toString());
            return jdbc.queryForObject(
                    "select count(*) from business.app_user where login_name = ?", Integer.class, login);
        });
        return count == null ? 0 : count;
    }

    private int countRoles(UUID tenantId, String login) {
        Integer count = tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenantId.toString());
            return jdbc.queryForObject("""
                    select count(*)
                    from business.user_role ur
                    join business.app_user u on u.id = ur.user_id
                    where u.login_name = ?
                    """, Integer.class, login);
        });
        return count == null ? 0 : count;
    }

    private int countAudit(UUID tenantId, UUID invitationId, String action) {
        Integer count = tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenantId.toString());
            return jdbc.queryForObject("""
                    select count(*) from business.employee_invitation_audit
                    where invitation_id = ? and action = ?
                    """, Integer.class, invitationId, action);
        });
        return count == null ? 0 : count;
    }

    private static boolean privilege(String table, String privilege) {
        Boolean allowed = jdbc.queryForObject(
                "select has_table_privilege('business_app', ?, ?)", Boolean.class, table, privilege);
        return Boolean.TRUE.equals(allowed);
    }

    private static void asMigrator(String sql) {
        try (var connection = DriverManager.getConnection(
                URL, "business_migrator", System.getenv("BUSINESS_MIGRATOR_PASSWORD"));
             var statement = connection.createStatement()) {
            statement.execute(sql);
        } catch (Exception ex) {
            throw new IllegalStateException("migrator privilege change failed: " + ex.getClass().getSimpleName());
        }
    }

    private static void applyV12Sql() throws Exception {
        Path script = Path.of("src/main/resources/db/migration/V12__backfill_missing_tenant_employee_roles.sql");
        if (!Files.exists(script)) {
            script = Path.of("backend-java/src/main/resources/db/migration/V12__backfill_missing_tenant_employee_roles.sql");
        }
        String sql = Files.readString(script, StandardCharsets.UTF_8);
        try (var connection = DriverManager.getConnection(
                URL, "business_migrator", System.getenv("BUSINESS_MIGRATOR_PASSWORD"))) {
            connection.setAutoCommit(false);
            try (var statement = connection.createStatement()) {
                statement.execute(sql);
                connection.commit();
            } catch (Exception ex) {
                connection.rollback();
                throw ex;
            }
        }
    }

    private IncompleteTenant createAdminOnlyTenant() {
        UUID tenantId = UUID.randomUUID();
        UUID roleId = UUID.randomUUID();
        UUID adminId = UUID.randomUUID();
        String tenantCode = "v12reg" + suffix();
        String login = "adm" + suffix();
        String passwordHash = passwords.hash(PASSWORD);
        try (var connection = DriverManager.getConnection(
                URL, "business_migrator", System.getenv("BUSINESS_MIGRATOR_PASSWORD"))) {
            connection.setAutoCommit(false);
            try (var statement = connection.createStatement()) {
                statement.execute("alter table business.role disable row level security");
                statement.execute("alter table business.role_permission disable row level security");
                statement.execute("alter table business.app_user disable row level security");
                statement.execute("alter table business.user_role disable row level security");
                statement.execute("""
                        insert into business.tenant (id, code, name, status)
                        values ('%s', '%s', 'V12 admin only', 'active')
                        """.formatted(tenantId, tenantCode));
                statement.execute("""
                        insert into business.role (id, tenant_id, code, name)
                        values ('%s', '%s', 'tenant_admin', '租户管理员')
                        """.formatted(roleId, tenantId));
                statement.execute("""
                        insert into business.role_permission (role_id, permission_id, tenant_id)
                        select '%s', id, '%s' from business.permission
                        where code in (
                          'tenant:manage','contract:read','contract:write','contract:submit',
                          'approval:decide','policy:manage','memory:read_tenant','memory:manage_tenant')
                        """.formatted(roleId, tenantId));
                statement.execute("""
                        insert into business.app_user (id, tenant_id, login_name, password_hash, display_name, status)
                        values ('%s', '%s', '%s', '%s', 'Admin', 'active')
                        """.formatted(adminId, tenantId, login, passwordHash));
                statement.execute("""
                        insert into business.user_role (user_id, role_id, tenant_id)
                        values ('%s', '%s', '%s')
                        """.formatted(adminId, roleId, tenantId));
                statement.execute("alter table business.role enable row level security");
                statement.execute("alter table business.role force row level security");
                statement.execute("alter table business.role_permission enable row level security");
                statement.execute("alter table business.role_permission force row level security");
                statement.execute("alter table business.app_user enable row level security");
                statement.execute("alter table business.app_user force row level security");
                statement.execute("alter table business.user_role enable row level security");
                statement.execute("alter table business.user_role force row level security");
                connection.commit();
            } catch (Exception ex) {
                connection.rollback();
                throw new IllegalStateException("admin-only tenant setup failed: " + ex.getClass().getSimpleName(), ex);
            }
        } catch (SQLException ex) {
            throw new IllegalStateException("admin-only tenant setup failed: " + ex.getClass().getSimpleName(), ex);
        }
        return new IncompleteTenant(tenantId, adminId, tenantCode, login);
    }

    private void restoreStandardRole(UUID tenantId, String code, String name, List<String> permissions) {
        tx.executeWithoutResult(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenantId.toString());
            Integer existing = jdbc.queryForObject(
                    "select count(*) from business.role where code = ?", Integer.class, code);
            if (existing != null && existing > 0) {
                return;
            }
            UUID roleId = UUID.randomUUID();
            jdbc.update(
                    "insert into business.role (id, tenant_id, code, name) values (?, ?, ?, ?)",
                    roleId, tenantId, code, name);
            for (String permission : permissions) {
                jdbc.update("""
                        insert into business.role_permission (role_id, permission_id, tenant_id)
                        select ?, id, ? from business.permission where code = ?
                        """, roleId, tenantId, permission);
            }
        });
    }

    private int roleCount(UUID tenantId) {
        Integer count = tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenantId.toString());
            return jdbc.queryForObject("select count(*) from business.role", Integer.class);
        });
        return count == null ? 0 : count;
    }

    private Set<String> roleCodes(UUID tenantId) {
        return tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenantId.toString());
            return new LinkedHashSet<>(jdbc.query("select code from business.role order by code", (rs, row) -> rs.getString(1)));
        });
    }

    private UUID roleId(UUID tenantId, String code) {
        return tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenantId.toString());
            return jdbc.queryForObject("select id from business.role where code = ?", UUID.class, code);
        });
    }

    private Set<String> rolePermissions(UUID tenantId, String code) {
        return tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenantId.toString());
            return new LinkedHashSet<>(jdbc.query("""
                    select p.code
                    from business.role r
                    join business.role_permission rp on rp.role_id = r.id
                    join business.permission p on p.id = rp.permission_id
                    where r.code = ?
                    order by p.code
                    """, (rs, row) -> rs.getString(1), code));
        });
    }

    private static String fixtureRoleId(String tenantCode, String roleCode) {
        return migratorQuery("""
                select r.id::text
                from business.role r
                join business.tenant t on t.id = r.tenant_id
                where t.code = '%s' and r.code = '%s'
                """.formatted(tenantCode, roleCode));
    }

    private static Set<String> fixtureRolePermissions(String tenantCode, String roleCode) {
        Set<String> permissions = new LinkedHashSet<>();
        try (var connection = DriverManager.getConnection(
                URL, "business_migrator", System.getenv("BUSINESS_MIGRATOR_PASSWORD"))) {
            connection.setAutoCommit(false);
            try (var statement = connection.createStatement()) {
                statement.execute("alter table business.role disable row level security");
                statement.execute("alter table business.role_permission disable row level security");
                try (var rows = statement.executeQuery("""
                        select p.code
                        from business.tenant t
                        join business.role r on r.tenant_id = t.id
                        join business.role_permission rp on rp.role_id = r.id
                        join business.permission p on p.id = rp.permission_id
                        where t.code = '%s' and r.code = '%s'
                        order by p.code
                        """.formatted(tenantCode, roleCode))) {
                    while (rows.next()) {
                        permissions.add(rows.getString(1));
                    }
                }
                statement.execute("alter table business.role enable row level security");
                statement.execute("alter table business.role force row level security");
                statement.execute("alter table business.role_permission enable row level security");
                statement.execute("alter table business.role_permission force row level security");
                connection.commit();
            } catch (Exception ex) {
                connection.rollback();
                throw ex;
            }
        } catch (Exception ex) {
            throw new IllegalStateException("fixture permission read failed: " + ex.getClass().getSimpleName(), ex);
        }
        return permissions;
    }

    private static String migratorQuery(String sql) {
        try (var connection = DriverManager.getConnection(
                URL, "business_migrator", System.getenv("BUSINESS_MIGRATOR_PASSWORD"))) {
            connection.setAutoCommit(false);
            try (var statement = connection.createStatement()) {
                statement.execute("alter table business.role disable row level security");
                String value;
                try (var rows = statement.executeQuery(sql)) {
                    if (!rows.next()) {
                        throw new IllegalStateException("fixture role missing");
                    }
                    value = rows.getString(1);
                }
                statement.execute("alter table business.role enable row level security");
                statement.execute("alter table business.role force row level security");
                connection.commit();
                return value;
            } catch (Exception ex) {
                connection.rollback();
                throw ex;
            }
        } catch (Exception ex) {
            throw new IllegalStateException("fixture role read failed: " + ex.getClass().getSimpleName(), ex);
        }
    }

    private static void assertNoTenantMissingEmployeeRoles() {
        if (System.getenv("BUSINESS_MIGRATOR_PASSWORD") == null) {
            return;
        }
        try (var connection = DriverManager.getConnection(
                URL, "business_migrator", System.getenv("BUSINESS_MIGRATOR_PASSWORD"))) {
            connection.setAutoCommit(false);
            try (var statement = connection.createStatement()) {
                statement.execute("alter table business.role disable row level security");
                try (var rows = statement.executeQuery("""
                        select count(*)
                        from business.tenant t
                        where not exists (
                            select 1 from business.role r
                            where r.tenant_id = t.id and r.code = 'contract_manager')
                           or not exists (
                            select 1 from business.role r
                            where r.tenant_id = t.id and r.code = 'approver')
                        """)) {
                    rows.next();
                    if (rows.getInt(1) != 0) {
                        throw new AssertionError("tenant missing standard employee roles: " + rows.getInt(1));
                    }
                }
                statement.execute("alter table business.role enable row level security");
                statement.execute("alter table business.role force row level security");
                connection.commit();
            } catch (Exception ex) {
                connection.rollback();
                throw ex;
            }
        } catch (AssertionError ex) {
            throw ex;
        } catch (Exception ex) {
            throw new IllegalStateException("role completeness check failed: " + ex.getClass().getSimpleName(), ex);
        }
    }

    private static Object acceptAfter(CountDownLatch start, String tenantCode, String token, String name) {
        try {
            start.await(10, TimeUnit.SECONDS);
            return invitations.accept(new AcceptInvitationRequest(tenantCode, token, name, PASSWORD, null));
        } catch (IdentityException ex) {
            return ex;
        } catch (Exception ex) {
            return ex;
        }
    }

    private static ListAppender<ILoggingEvent> attachLogs() {
        Logger logger = (Logger) LoggerFactory.getLogger("com.example.enterprise");
        ListAppender<ILoggingEvent> appender = new ListAppender<>();
        appender.start();
        logger.addAppender(appender);
        return appender;
    }

    private static void detachLogs(ListAppender<ILoggingEvent> appender) {
        ((Logger) LoggerFactory.getLogger("com.example.enterprise")).detachAppender(appender);
    }

    private static boolean logsContainSecret(ListAppender<ILoggingEvent> appender, String secret) {
        return appender.list.stream().anyMatch(event -> {
            String message = event.getFormattedMessage();
            return message != null && message.contains(secret);
        });
    }

    private static String rotate(String token) {
        char[] chars = token.toCharArray();
        chars[chars.length - 1] = chars[chars.length - 1] == 'a' ? 'b' : 'a';
        return new String(chars);
    }

    private static String sqlState(Throwable failure) {
        Throwable current = failure;
        while (current != null) {
            if (current instanceof SQLException sql && sql.getSQLState() != null) {
                return sql.getSQLState();
            }
            current = current.getCause();
        }
        return "";
    }

    private static String suffix() {
        return UUID.randomUUID().toString().replace("-", "").substring(0, 8);
    }

    @Configuration
    @EnableTransactionManagement
    static class Wiring {
        @Bean
        JdbcTemplate jdbcTemplate(DataSource dataSource) {
            return new JdbcTemplate(dataSource);
        }

        @Bean
        PlatformTransactionManager transactionManager(DataSource dataSource) {
            return new DataSourceTransactionManager(dataSource);
        }

        @Bean
        IdentityRepository identityRepository(JdbcTemplate jdbcTemplate) {
            return new IdentityRepository(jdbcTemplate);
        }

        @Bean
        PasswordHasher passwordHasher() {
            return new PasswordHasher();
        }

        @Bean
        IdentityService identityService(IdentityRepository repository, PasswordHasher hasher) {
            return new IdentityService(repository, hasher);
        }

        @Bean
        InvitationRepository invitationRepository(JdbcTemplate jdbcTemplate) {
            return new InvitationRepository(jdbcTemplate);
        }

        @Bean
        InvitationService invitationService(
                InvitationRepository repository, IdentityRepository identities, IdentityService identity) {
            return new InvitationService(repository, identities, identity);
        }

        @Bean
        RegistrationService registrationService(IdentityService identity, IdentityRepository repository) {
            return new RegistrationService(identity, repository);
        }

        @Bean
        AuthRepository authRepository(JdbcTemplate jdbcTemplate) {
            return new AuthRepository(jdbcTemplate);
        }

        @Bean
        JwtService jwtService() {
            return new JwtService(JWT_SECRET, "phase2-it", Duration.ofMinutes(30), Clock.systemUTC());
        }

        @Bean
        AuthService authService(AuthRepository repository, PasswordHasher hasher, JwtService jwtService) {
            return new AuthService(repository, hasher, jwtService);
        }
    }

    private record TenantFixture(UUID tenantId, UUID adminId, String tenantCode, String adminLogin) {
        AuthenticatedUser user() {
            return new AuthenticatedUser(adminId, tenantId, adminLogin, 0);
        }
    }

    private record IncompleteTenant(UUID tenantId, UUID adminId, String tenantCode, String adminLogin) {
    }

    private record Issued(UUID id, String tenantCode, String token, String login) {
    }

    private record StoredInvite(
            UUID tenantId,
            String loginName,
            String roleCode,
            String tokenHash,
            String status,
            UUID acceptedUserId,
            String rowText) {
    }

    private record StoredUser(UUID id, UUID tenantId, String passwordHash, String roleCode) {
    }
}
