package com.example.enterprise.config;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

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
import com.example.enterprise.invitation.InvitationService;
import com.example.enterprise.invitation.InvitationViews.InvitationCreated;
import com.example.enterprise.member.MemberRepository;
import com.example.enterprise.member.MemberRequests.ChangeMemberRoleRequest;
import com.example.enterprise.member.MemberService;
import com.example.enterprise.member.MemberViews.MemberView;
import com.example.enterprise.registration.RegistrationRequest;
import com.example.enterprise.registration.RegistrationService;
import com.example.enterprise.registration.RegistrationView;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import java.time.Clock;
import java.time.Duration;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import java.util.stream.Collectors;
import javax.sql.DataSource;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.springframework.context.annotation.AnnotationConfigApplicationContext;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.annotation.EnableTransactionManagement;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * Real PostgreSQL checks for member management.
 * Connects only to the phase2_it database on 127.0.0.1:55640 as business_app.
 */
@EnabledIfEnvironmentVariable(named = "PHASE2_IT_DATABASE", matches = "phase2_it")
class Phase2MemberPostgresIT {

    private static final String URL = "jdbc:postgresql://127.0.0.1:55640/phase2_it";
    private static final String PASSWORD = "Accept-Strong-2026!";
    private static final String JWT_SECRET = "phase2-it-member-test-secret-32b";

    private static AnnotationConfigApplicationContext context;
    private static JdbcTemplate jdbc;
    private static TransactionTemplate tx;
    private static IdentityService identity;
    private static InvitationService invitations;
    private static RegistrationService registration;
    private static MemberService members;
    private static AuthService auth;
    private static JwtService tokens;

    @BeforeAll
    static void migrateThenConnectAsApplicationRole() {
        requireTarget();
        String migratorPassword = System.getenv("BUSINESS_MIGRATOR_PASSWORD");
        try {
            BusinessSchemaMigration.runOnce(URL, "business_migrator", migratorPassword);
        } catch (RuntimeException ex) {
            throw new IllegalStateException("migration failed: " + ex.getClass().getSimpleName());
        }
        HikariConfig pool = new HikariConfig();
        pool.setJdbcUrl(URL);
        pool.setUsername("business_app");
        pool.setPassword(System.getenv("BUSINESS_APP_PASSWORD"));
        pool.setPoolName("phase2-it-member-business-app");
        pool.setMaximumPoolSize(8);
        pool.setConnectionInitSql("SET search_path TO business");
        HikariDataSource dataSource = new HikariDataSource(pool);
        context = new AnnotationConfigApplicationContext();
        context.registerBean(DataSource.class, () -> dataSource);
        context.register(Wiring.class);
        context.refresh();
        jdbc = context.getBean(JdbcTemplate.class);
        tx = new TransactionTemplate(context.getBean(PlatformTransactionManager.class));
        identity = context.getBean(IdentityService.class);
        invitations = context.getBean(InvitationService.class);
        registration = context.getBean(RegistrationService.class);
        members = context.getBean(MemberService.class);
        auth = context.getBean(AuthService.class);
        tokens = context.getBean(JwtService.class);
        BusinessSchemaGuard.verify(dataSource);
        assertDatabaseIdentity();
    }

    @AfterEach
    void clearRequestState() {
        TenantContext.clear();
        org.springframework.security.core.context.SecurityContextHolder.clearContext();
    }

    @Test
    void employeeCannotManageMembersAndAdminSeesOnlyCurrentTenant() {
        TenantFixture left = registerAdmin("left");
        TenantFixture right = registerAdmin("right");
        Employee leftEmployee = acceptEmployee(left, "contract_manager");
        acceptEmployee(right, "approver");

        IdentityException forbidden = assertThrows(IdentityException.class, () -> asUser(leftEmployee.user(), () ->
                members.list(leftEmployee.user())));
        assertEquals(HttpStatus.FORBIDDEN, forbidden.status());

        List<MemberView> listed = asAdmin(left, () -> members.list(left.user()));
        Set<String> logins = listed.stream().map(MemberView::loginName).collect(Collectors.toSet());
        assertTrue(logins.contains(left.adminLogin));
        assertTrue(logins.contains(leftEmployee.login()));
        assertFalse(logins.contains(right.adminLogin));
        listed.forEach(member -> {
            assertFalse(member.toString().contains("password"));
            assertFalse(member.toString().toLowerCase().contains("token"));
        });
    }

    @Test
    void crossTenantReadRoleAndDisableReturnNotFound() {
        TenantFixture left = registerAdmin("iso-left");
        TenantFixture right = registerAdmin("iso-right");
        Employee foreign = acceptEmployee(right, "approver");

        IdentityException read = assertThrows(IdentityException.class, () -> asAdmin(left, () ->
                members.get(left.user(), foreign.id())));
        IdentityException role = assertThrows(IdentityException.class, () -> asAdmin(left, () ->
                members.changeRole(left.user(), foreign.id(), new ChangeMemberRoleRequest("contract_manager"))));
        IdentityException disable = assertThrows(IdentityException.class, () -> asAdmin(left, () ->
                members.disable(left.user(), foreign.id())));
        assertEquals(HttpStatus.NOT_FOUND, read.status());
        assertEquals(HttpStatus.NOT_FOUND, role.status());
        assertEquals(HttpStatus.NOT_FOUND, disable.status());
        assertEquals("approver", roleCodes(right.tenantId, foreign.login()).iterator().next());
        assertEquals("active", userStatus(right.tenantId, foreign.id()));
    }

    @Test
    void adminCannotGrantAdminOrChangeAdminRole() {
        TenantFixture admin = registerAdmin("roles");
        Employee employee = acceptEmployee(admin, "contract_manager");

        IdentityException grant = assertThrows(IdentityException.class, () -> asAdmin(admin, () ->
                members.changeRole(admin.user(), employee.id(), new ChangeMemberRoleRequest("tenant_admin"))));
        IdentityException changeAdmin = assertThrows(IdentityException.class, () -> asAdmin(admin, () ->
                members.changeRole(admin.user(), admin.adminId, new ChangeMemberRoleRequest("approver"))));
        assertEquals(HttpStatus.BAD_REQUEST, grant.status());
        assertEquals(HttpStatus.CONFLICT, changeAdmin.status());
        assertEquals(Set.of("contract_manager"), roleCodes(admin.tenantId, employee.login()));
        assertEquals(Set.of("tenant_admin"), roleCodes(admin.tenantId, admin.adminLogin));
    }

    @Test
    void employeeRoleSwitchReplacesThePreviousRole() {
        TenantFixture admin = registerAdmin("switch");
        Employee employee = acceptEmployee(admin, "contract_manager");

        MemberView updated = asAdmin(admin, () -> members.changeRole(
                admin.user(), employee.id(), new ChangeMemberRoleRequest("approver")));
        assertEquals(Set.of("approver"), roleCodes(admin.tenantId, employee.login()));
        assertEquals(1, updated.roles().size());
        assertEquals("approver", updated.roles().getFirst().code());
        TenantContext.set(admin.tenantId);
        try {
            assertTrue(identity.hasPermission(employee.id(), "approval:decide"));
            assertFalse(identity.hasPermission(employee.id(), "contract:write"));
        } finally {
            TenantContext.clear();
        }
    }

    @Test
    void abnormalDoubleEmployeeRolesAreCollapsedWithoutTouchingAdmin() {
        TenantFixture admin = registerAdmin("multi");
        Employee employee = acceptEmployee(admin, "contract_manager");
        tx.executeWithoutResult(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, admin.tenantId.toString());
            UUID approverId = jdbc.queryForObject(
                    "select id from business.role where code = 'approver'", UUID.class);
            jdbc.update(
                    "insert into business.user_role (user_id, role_id, tenant_id) values (?, ?, ?)",
                    employee.id(), approverId, admin.tenantId);
        });
        assertEquals(Set.of("approver", "contract_manager"), roleCodes(admin.tenantId, employee.login()));

        asAdmin(admin, () -> members.changeRole(
                admin.user(), employee.id(), new ChangeMemberRoleRequest("approver")));
        assertEquals(Set.of("approver"), roleCodes(admin.tenantId, employee.login()));
        assertEquals(Set.of("tenant_admin"), roleCodes(admin.tenantId, admin.adminLogin));
    }

    @Test
    void disableRejectsSelfAdminAndAlreadyDisabledThenRevokesJwt() {
        TenantFixture admin = registerAdmin("disable");
        Employee employee = acceptEmployee(admin, "approver");
        LoginView login = auth.login(admin.tenantCode, employee.login(), PASSWORD);
        AuthenticatedUser tokenUser = tokens.parse(login.token()).orElseThrow();
        int before = tokenVersion(admin.tenantId, employee.id());

        IdentityException self = assertThrows(IdentityException.class, () -> asAdmin(admin, () ->
                members.disable(admin.user(), admin.adminId)));
        UUID otherAdminId = createAdditionalAdmin(admin);
        IdentityException adminTarget = assertThrows(IdentityException.class, () -> asAdmin(admin, () ->
                members.disable(admin.user(), otherAdminId)));
        assertEquals("不能停用当前账号", self.getMessage());
        assertEquals(HttpStatus.CONFLICT, adminTarget.status());
        assertEquals("不能停用管理员账号", adminTarget.getMessage());
        assertEquals("active", userStatus(admin.tenantId, otherAdminId));

        MemberView disabled = asAdmin(admin, () -> members.disable(admin.user(), employee.id()));
        assertEquals("disabled", disabled.status());
        assertEquals("disabled", userStatus(admin.tenantId, employee.id()));
        assertEquals(before + 1, tokenVersion(admin.tenantId, employee.id()));
        assertTrue(auth.authenticate(tokenUser).isEmpty());
        IdentityException relogin = assertThrows(IdentityException.class, () ->
                auth.login(admin.tenantCode, employee.login(), PASSWORD));
        assertEquals(HttpStatus.UNAUTHORIZED, relogin.status());

        IdentityException again = assertThrows(IdentityException.class, () -> asAdmin(admin, () ->
                members.disable(admin.user(), employee.id())));
        assertEquals("成员已停用", again.getMessage());
        assertEquals(before + 1, tokenVersion(admin.tenantId, employee.id()));
    }

    @Test
    void invitationCreateAndAcceptStillWorkAfterMemberManagement() {
        TenantFixture admin = registerAdmin("invite");
        Employee employee = acceptEmployee(admin, "contract_manager");
        asAdmin(admin, () -> members.changeRole(
                admin.user(), employee.id(), new ChangeMemberRoleRequest("approver")));

        String login = "join" + suffix();
        InvitationCreated created = asAdmin(admin, () -> invitations.create(
                admin.user(), new CreateInvitationRequest(login, "contract_manager")));
        String fragment = created.invitePath().substring(created.invitePath().indexOf('#') + 1);
        String token = fragment.substring(fragment.indexOf('.') + 1);
        invitations.accept(new AcceptInvitationRequest(admin.tenantCode, token, "Joined", PASSWORD, null));
        assertEquals(Set.of("contract_manager"), roleCodes(admin.tenantId, login));
        List<MemberView> listed = asAdmin(admin, () -> members.list(admin.user()));
        assertTrue(listed.stream().anyMatch(member -> login.equals(member.loginName())));
    }

    @Test
    void rlsHidesForeignMembersWhenTenantContextIsSet() {
        TenantFixture left = registerAdmin("rls-left");
        TenantFixture right = registerAdmin("rls-right");
        Integer visible = tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, left.tenantId.toString());
            return jdbc.queryForObject(
                    "select count(*) from business.app_user where id = ?",
                    Integer.class, right.adminId);
        });
        Integer updated = tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, left.tenantId.toString());
            return jdbc.update(
                    "update business.app_user set status = 'disabled' where id = ?",
                    right.adminId);
        });
        assertEquals(0, visible);
        assertEquals(0, updated);
        assertEquals("active", userStatus(right.tenantId, right.adminId));
    }

    private static void assertDatabaseIdentity() {
        String database = jdbc.queryForObject("select current_database()", String.class);
        String user = jdbc.queryForObject("select current_user", String.class);
        Boolean superuser = jdbc.queryForObject(
                "select rolsuper from pg_roles where rolname = current_user", Boolean.class);
        assertEquals("phase2_it", database);
        assertEquals("business_app", user);
        assertFalse(Boolean.TRUE.equals(superuser));
        System.out.println("PHASE2_MEMBER_DB_IDENTITY database=" + database
                + " user=" + user
                + " rolsuper=" + superuser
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

    private TenantFixture registerAdmin(String label) {
        String login = "adm" + suffix();
        RegistrationView view = registration.register(
                new RegistrationRequest("Phase2 member " + label + " " + login, "Admin", login, PASSWORD));
        UUID tenantId = jdbc.queryForObject(
                "select id from business.tenant where code = ?", UUID.class, view.tenantCode());
        UUID adminId = tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenantId.toString());
            return jdbc.queryForObject(
                    "select id from business.app_user where login_name = ?", UUID.class, login);
        });
        return new TenantFixture(tenantId, adminId, view.tenantCode(), login);
    }

    private UUID createAdditionalAdmin(TenantFixture admin) {
        String login = "adm2" + suffix();
        return asAdmin(admin, () -> {
            UUID userId = identity.createUser(login, PASSWORD, "Second Admin").id();
            UUID roleId = tx.execute(status -> {
                jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, admin.tenantId.toString());
                return jdbc.queryForObject(
                        "select id from business.role where code = 'tenant_admin'", UUID.class);
            });
            identity.assignRole(userId, roleId);
            return userId;
        });
    }

    private Employee acceptEmployee(TenantFixture admin, String role) {
        String login = "emp" + suffix();
        InvitationCreated created = asAdmin(admin, () -> invitations.create(
                admin.user(), new CreateInvitationRequest(login, role)));
        String fragment = created.invitePath().substring(created.invitePath().indexOf('#') + 1);
        String token = fragment.substring(fragment.indexOf('.') + 1);
        invitations.accept(new AcceptInvitationRequest(admin.tenantCode, token, "Employee", PASSWORD, null));
        UUID userId = tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, admin.tenantId.toString());
            return jdbc.queryForObject(
                    "select id from business.app_user where login_name = ?", UUID.class, login);
        });
        return new Employee(userId, admin.tenantId, login);
    }

    private Set<String> roleCodes(UUID tenantId, String login) {
        return tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenantId.toString());
            return jdbc.query("""
                    select r.code
                    from business.app_user u
                    join business.user_role ur on ur.user_id = u.id
                    join business.role r on r.id = ur.role_id
                    where u.login_name = ?
                    """, (rs, row) -> rs.getString(1), login).stream().collect(Collectors.toSet());
        });
    }

    private String userStatus(UUID tenantId, UUID userId) {
        return tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenantId.toString());
            return jdbc.queryForObject(
                    "select status from business.app_user where id = ?", String.class, userId);
        });
    }

    private int tokenVersion(UUID tenantId, UUID userId) {
        Integer version = tx.execute(status -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenantId.toString());
            return jdbc.queryForObject(
                    "select token_version from business.app_user where id = ?", Integer.class, userId);
        });
        return version == null ? -1 : version;
    }

    private <T> T asAdmin(TenantFixture admin, java.util.function.Supplier<T> action) {
        return asUser(admin.user(), action);
    }

    private <T> T asUser(AuthenticatedUser user, java.util.function.Supplier<T> action) {
        TenantContext.set(user.tenantId());
        try {
            return action.get();
        } finally {
            TenantContext.clear();
        }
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
        MemberRepository memberRepository(JdbcTemplate jdbcTemplate) {
            return new MemberRepository(jdbcTemplate);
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
        MemberService memberService(
                MemberRepository members, IdentityRepository identities, IdentityService identity) {
            return new MemberService(members, identities, identity);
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

    private record Employee(UUID id, UUID tenantId, String login) {
        AuthenticatedUser user() {
            return new AuthenticatedUser(id, tenantId, login, 0);
        }
    }
}
