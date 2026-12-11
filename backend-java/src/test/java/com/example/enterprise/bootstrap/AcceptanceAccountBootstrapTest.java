package com.example.enterprise.bootstrap;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import com.example.enterprise.identity.IdentityException;
import com.example.enterprise.identity.IdentityRepository;
import com.example.enterprise.identity.IdentityService;
import com.example.enterprise.identity.IdentityViews.RoleView;
import com.example.enterprise.identity.IdentityViews.TenantView;
import com.example.enterprise.identity.IdentityViews.UserView;
import com.example.enterprise.identity.PasswordHasher;
import com.example.enterprise.identity.TenantContext;
import org.flywaydb.core.Flyway;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;
import org.springframework.boot.DefaultApplicationArguments;
import org.springframework.boot.WebApplicationType;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.boot.autoconfigure.flyway.FlywayAutoConfiguration;
import org.springframework.context.ConfigurableApplicationContext;
import org.springframework.context.annotation.AnnotationConfigApplicationContext;
import org.springframework.context.annotation.Configuration;
import org.springframework.context.annotation.Profile;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.mock.env.MockEnvironment;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.annotation.EnableTransactionManagement;
import org.springframework.transaction.annotation.Transactional;

import javax.sql.DataSource;
import java.lang.reflect.Method;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.SQLException;
import java.util.Arrays;
import java.util.List;
import java.util.Optional;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicReference;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertSame;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.inOrder;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class AcceptanceAccountBootstrapTest {

    private static final String SECRET = "fixture-secret";
    private static final UUID TENANT_ID = UUID.fromString("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa");
    private static final UUID USER_ID = UUID.fromString("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb");
    private static final UUID ROLE_ID = UUID.fromString("cccccccc-cccc-cccc-cccc-cccccccccccc");

    @AfterEach
    void clearContext() {
        TenantContext.clear();
        SecurityContextHolder.clearContext();
        FailureDiagnostics.reset();
    }

    @Test
    void rejectsDatabaseOtherThanAcceptanceDatabase() {
        AcceptanceAccountInitializer initializer = initializer(new DatabaseIdentity("enterprise", "business_app", false));

        BootstrapRejectedException exception = assertThrows(
                BootstrapRejectedException.class, () -> initializer.initialize(request()));

        assertTrue(exception.getMessage().contains("enterprise"));
        assertFalse(exception.getMessage().contains(SECRET));
        verifyNoInteractions(repository);
        verifyNoInteractions(identity);
        assertTrue(TenantContext.getTenantId().isEmpty());
    }

    @Test
    void rejectsDatabaseRoleOtherThanBusinessApp() {
        AcceptanceAccountInitializer initializer = initializer(new DatabaseIdentity("day119_accept", "business_migrator", false));

        BootstrapRejectedException exception = assertThrows(
                BootstrapRejectedException.class, () -> initializer.initialize(request()));

        assertTrue(exception.getMessage().contains("business_migrator"));
        verifyNoInteractions(repository);
        verifyNoInteractions(identity);
    }

    @Test
    void rejectsSuperuserEvenWhenNamesMatch() {
        AcceptanceAccountInitializer initializer = initializer(new DatabaseIdentity("day119_accept", "business_app", true));

        assertThrows(BootstrapRejectedException.class, () -> initializer.initialize(request()));

        verifyNoInteractions(identity);
    }

    @Test
    void exitsBeforeCreateWhenTenantCodeAlreadyExists() {
        when(session.current()).thenReturn(accepted());
        when(repository.findTenantByCode("phase62accept")).thenReturn(Optional.of(tenant()));
        when(repository.loginNameExists("phase62accept")).thenReturn(false);
        AcceptanceAccountInitializer initializer = new AcceptanceAccountInitializer(session, repository, identity);

        BootstrapResult result = initializer.initialize(request());

        assertFalse(result.created());
        verify(identity, never()).createTenant(any(), any());
        verify(identity, never()).createUser(any(), any(), any());
        verify(identity, never()).assignRole(any(), any());
        assertTrue(TenantContext.getTenantId().isEmpty());
    }

    @Test
    void exitsBeforeCreateWhenLoginNameAlreadyExists() {
        when(session.current()).thenReturn(accepted());
        when(repository.findTenantByCode("phase62accept")).thenReturn(Optional.empty());
        when(repository.loginNameExists("phase62accept")).thenReturn(true);
        AcceptanceAccountInitializer initializer = new AcceptanceAccountInitializer(session, repository, identity);

        BootstrapResult result = initializer.initialize(request());

        assertFalse(result.created());
        verify(identity, never()).createTenant(any(), any());
        verify(identity, never()).createUser(any(), any(), any());
        assertTrue(TenantContext.getTenantId().isEmpty());
    }

    @Test
    void existingAccountInsideTransactionDoesNotCommit() throws Exception {
        try (TransactionalHarness harness = TransactionalHarness.open()) {
            when(harness.session.current()).thenReturn(accepted());
            when(harness.repository.findTenantByCode("phase62accept")).thenReturn(Optional.of(tenant()));
            when(harness.repository.loginNameExists("phase62accept")).thenReturn(false);

            BootstrapResult result = harness.initializer.initialize(request());

            assertFalse(result.created());
            verify(harness.identity, never()).createTenant(any(), any());
            verify(harness.connection).rollback();
            verify(harness.connection, never()).commit();
        }
    }

    @Test
    void setsTenantContextForUserAndRoleThenClearsIt() throws Exception {
        try (TransactionalHarness harness = TransactionalHarness.open()) {
            stubSuccess(harness);
            AtomicReference<UUID> duringUser = new AtomicReference<>();
            AtomicReference<UUID> duringRole = new AtomicReference<>();
            when(harness.identity.createUser(any(), any(), any())).thenAnswer(invocation -> {
                duringUser.set(TenantContext.require());
                return user();
            });
            doAnswer(invocation -> {
                duringRole.set(TenantContext.require());
                return null;
            }).when(harness.identity).assignRole(any(), any());

            BootstrapResult result = harness.initializer.initialize(request());

            assertTrue(result.created());
            assertEquals(USER_ID, result.userId());
            assertEquals(TENANT_ID, duringUser.get());
            assertEquals(TENANT_ID, duringRole.get());
            assertTrue(TenantContext.getTenantId().isEmpty());
            verify(harness.identity, times(1)).assignRole(USER_ID, ROLE_ID);
            verify(harness.identity, never()).assignRole(eq(USER_ID), eq(UUID.fromString("dddddddd-dddd-dddd-dddd-dddddddddddd")));
            verify(harness.repository, never()).findRoleByCode("contract_manager");
            verify(harness.repository, never()).findRoleByCode("approver");
            org.mockito.InOrder order = inOrder(harness.session, harness.repository, harness.identity);
            order.verify(harness.session).current();
            order.verify(harness.repository).findTenantByCode("phase62accept");
            order.verify(harness.repository).loginNameExists("phase62accept");
            order.verify(harness.identity).createTenant("phase62accept", "Phase 6.2 acceptance");
            order.verify(harness.identity).createUser("phase62accept", SECRET, "Phase 6.2 acceptance");
            order.verify(harness.repository).findRoleByCode("tenant_admin");
            order.verify(harness.identity).assignRole(USER_ID, ROLE_ID);
            verify(harness.connection).commit();
            verify(harness.connection, never()).rollback();
        }
    }

    @Test
    void rollsBackWhenCreateUserFails() throws Exception {
        try (TransactionalHarness harness = TransactionalHarness.open()) {
            when(harness.session.current()).thenReturn(accepted());
            when(harness.repository.findTenantByCode(any())).thenReturn(Optional.empty());
            when(harness.repository.loginNameExists(any())).thenReturn(false);
            when(harness.identity.createTenant(any(), any())).thenReturn(tenant());
            when(harness.identity.createUser(any(), any(), any())).thenAnswer(invocation -> {
                assertEquals(TENANT_ID, TenantContext.require());
                throw new IdentityException(HttpStatus.CONFLICT, "同一租户内登录名已存在");
            });

            IdentityException exception = assertThrows(
                    IdentityException.class, () -> harness.initializer.initialize(request()));

            assertFalse(exception.getMessage().contains(SECRET));
            assertTrue(TenantContext.getTenantId().isEmpty());
            verify(harness.identity, never()).assignRole(any(), any());
            verify(harness.connection).rollback();
            verify(harness.connection, never()).commit();
        }
    }

    @Test
    void rollsBackWhenAssignRoleFails() throws Exception {
        try (TransactionalHarness harness = TransactionalHarness.open()) {
            when(harness.session.current()).thenReturn(accepted());
            when(harness.repository.findTenantByCode(any())).thenReturn(Optional.empty());
            when(harness.repository.loginNameExists(any())).thenReturn(false);
            when(harness.identity.createTenant(any(), any())).thenReturn(tenant());
            when(harness.identity.createUser(any(), any(), any())).thenAnswer(invocation -> {
                assertEquals(TENANT_ID, TenantContext.require());
                return user();
            });
            when(harness.repository.findRoleByCode("tenant_admin")).thenReturn(Optional.of(role()));
            doThrow(new IdentityException(HttpStatus.CONFLICT, "用户角色关联已存在"))
                    .when(harness.identity).assignRole(any(), any());

            assertThrows(IdentityException.class, () -> harness.initializer.initialize(request()));

            assertTrue(TenantContext.getTenantId().isEmpty());
            verify(harness.identity).createTenant(any(), any());
            verify(harness.identity).createUser(any(), any(), any());
            verify(harness.connection).rollback();
            verify(harness.connection, never()).commit();
        }
    }

    @Test
    void rollsBackWhenAssignedRolesAreNotOnlyTenantAdmin() throws Exception {
        try (TransactionalHarness harness = TransactionalHarness.open()) {
            stubSuccess(harness);
            when(harness.identity.listRoles(USER_ID)).thenReturn(List.of(
                    role(), new RoleView(UUID.randomUUID(), "approver", "审批人")));

            BootstrapRejectedException exception = assertThrows(
                    BootstrapRejectedException.class, () -> harness.initializer.initialize(request()));

            assertEquals("用户角色不是 tenant_admin", exception.getMessage());
            assertTrue(TenantContext.getTenantId().isEmpty());
            verify(harness.identity, times(1)).assignRole(any(), any());
            verify(harness.connection).rollback();
            verify(harness.connection, never()).commit();
        }
    }

    @Test
    void passwordDoesNotAppearInLogsOrExceptionText() {
        IdentityService identity = mock(IdentityService.class);
        AcceptanceAccountInitializer initializer = mock(AcceptanceAccountInitializer.class);
        when(initializer.initialize(any())).thenThrow(new IllegalStateException("创建失败"));
        AcceptanceAccountRunner runner = new AcceptanceAccountRunner(
                initializer, new MockEnvironment(), mock(ConfigurableApplicationContext.class));
        Logger logger = (Logger) LoggerFactory.getLogger(AcceptanceAccountRunner.class);
        ListAppender<ILoggingEvent> appender = new ListAppender<>();
        appender.start();
        logger.addAppender(appender);
        char[] secret = SECRET.toCharArray();
        AccountRequest request = new AccountRequest("phase62accept", "Phase 6.2 acceptance", "phase62accept", secret);
        MockEnvironment environment = new MockEnvironment();
        environment.setActiveProfiles("bootstrap-account");
        try {
            int code = runner.executeRequest(environment, new DefaultApplicationArguments(new String[0]), request);
            assertEquals(1, code);
            String logs = appender.list.stream()
                    .map(ILoggingEvent::getFormattedMessage)
                    .reduce("", (left, right) -> left + "\n" + right);
            assertFalse(logs.contains(SECRET));
            assertFalse(request.toString().contains(SECRET));
            assertEquals('\0', secret[0]);
            assertTrue(logs.contains("验收账号初始化未执行"));
            assertTrue(logs.contains("exception=java.lang.IllegalStateException"));
            assertTrue(logs.contains("message=" + FailureDiagnostics.OMITTED));
            assertFalse(logs.contains("创建失败"));
            assertEquals(FailureDiagnostics.OMITTED, AcceptanceAccountRunner.safeMessage(new IllegalStateException("创建失败")));
            assertEquals(
                    FailureDiagnostics.OMITTED,
                    AcceptanceAccountRunner.safeMessage(new IllegalStateException("jdbc:postgresql://localhost/day119_accept")));
            verifyNoInteractions(identity);
        } finally {
            logger.detachAppender(appender);
        }
    }

    @Test
    void rejectsMissingConsoleBeforeInitialization() {
        AcceptanceAccountInitializer initializer = mock(AcceptanceAccountInitializer.class);
        AcceptanceAccountRunner runner = new AcceptanceAccountRunner(
                initializer, new MockEnvironment(), mock(ConfigurableApplicationContext.class));
        MockEnvironment environment = new MockEnvironment();
        environment.setActiveProfiles("bootstrap-account");

        Logger logger = (Logger) LoggerFactory.getLogger(AcceptanceAccountRunner.class);
        ListAppender<ILoggingEvent> appender = new ListAppender<>();
        appender.start();
        logger.addAppender(appender);
        int code;
        try {
            code = runner.execute(environment, new DefaultApplicationArguments(new String[0]), null);
        } finally {
            logger.detachAppender(appender);
        }

        assertEquals(1, code);
        String logs = formatted(appender);
        assertTrue(logs.contains("stage=" + FailureDiagnostics.CONSOLE_INPUT));
        assertTrue(logs.contains("exception=com.example.enterprise.bootstrap.BootstrapRejectedException"));
        assertTrue(logs.contains("message=" + FailureDiagnostics.OMITTED));
        assertFalse(logs.contains("控制台不可用，已停止"));
        assertFalse(logs.contains("\tat "));
        assertTrue(appender.list.stream().allMatch(event -> event.getThrowableProxy() == null));
        verify(initializer, never()).initialize(any());
    }

    @Test
    void failureLogNamesExceptionAndOmitsMessage() {
        AcceptanceAccountInitializer real = new AcceptanceAccountInitializer(session, repository, identity);
        when(session.current()).thenReturn(new DatabaseIdentity("enterprise", "business_app", false));
        AcceptanceAccountRunner runner = runner(real);
        ListAppender<ILoggingEvent> appender = attach();
        try {
            int code = runner.executeRequest(environment(), new DefaultApplicationArguments(new String[0]), request());
            String logs = formatted(appender);
            assertEquals(1, code);
            assertTrue(logs.contains("stage=" + FailureDiagnostics.DATABASE_CONNECTION));
            assertTrue(logs.contains("exception=com.example.enterprise.bootstrap.BootstrapRejectedException"));
            assertTrue(logs.contains("message=" + FailureDiagnostics.OMITTED));
            assertFalse(logs.contains("当前连接是 enterprise"));
            assertFalse(logs.contains("验收账号已创建"));
            assertTrue(appender.list.stream().allMatch(event -> event.getThrowableProxy() == null));
        } finally {
            detach(appender);
        }
    }

    @Test
    void failureLogUsesStageAtTheThrowingCall() {
        when(session.current()).thenReturn(accepted());
        when(repository.findTenantByCode(any())).thenReturn(Optional.empty());
        when(repository.loginNameExists(any())).thenReturn(false);
        when(identity.createTenant(any(), any())).thenReturn(tenant());
        when(identity.createUser(any(), any(), any())).thenThrow(new IdentityException(HttpStatus.CONFLICT, "同一租户内登录名已存在"));
        AcceptanceAccountRunner runner = runner(new AcceptanceAccountInitializer(session, repository, identity));
        ListAppender<ILoggingEvent> appender = attach();
        try {
            int code = runner.executeRequest(environment(), new DefaultApplicationArguments(new String[0]), request());
            assertEquals(1, code);
            String logs = formatted(appender);
            assertTrue(logs.contains("stage=" + FailureDiagnostics.USER_CREATION));
            assertTrue(logs.contains("exception=com.example.enterprise.identity.IdentityException"));
            assertTrue(logs.contains("message=" + FailureDiagnostics.OMITTED));
            assertFalse(logs.contains("同一租户内登录名已存在"));
            verify(identity, never()).assignRole(any(), any());
        } finally {
            detach(appender);
        }
    }

    @Test
    void sensitiveFailureMessageIsReplacedAndCauseIsNotLogged() {
        IllegalStateException leaked = new IllegalStateException(
                "token=raw-token jdbc:postgresql://business_app:raw-password@127.0.0.1/day119_accept $2a$10$hash",
                new IllegalStateException("nested-secret"));
        assertEquals(FailureDiagnostics.OMITTED, AcceptanceAccountRunner.safeMessage(leaked));
        assertEquals(FailureDiagnostics.OMITTED, AcceptanceAccountRunner.safeMessage(
                new IllegalStateException("select password from business.app_user")));
        AcceptanceAccountInitializer initializer = mock(AcceptanceAccountInitializer.class);
        when(initializer.initialize(any())).thenThrow(leaked);
        AcceptanceAccountRunner runner = runner(initializer);
        ListAppender<ILoggingEvent> appender = attach();
        try {
            int code = runner.executeRequest(environment(), new DefaultApplicationArguments(new String[0]), request());
            String logs = formatted(appender);
            assertEquals(1, code);
            assertTrue(logs.contains("exception=java.lang.IllegalStateException"));
            assertTrue(logs.contains("message=" + FailureDiagnostics.OMITTED));
            assertFalse(logs.contains("raw-token"));
            assertFalse(logs.contains("raw-password"));
            assertFalse(logs.contains("jdbc:"));
            assertFalse(logs.contains("$2a$"));
            assertFalse(logs.contains("nested-secret"));
            assertFalse(logs.contains("Caused by"));
            assertTrue(appender.list.stream().allMatch(event -> event.getThrowableProxy() == null));
        } finally {
            detach(appender);
        }
    }

    @Test
    void failureLogOmitsEveryExceptionMessage() {
        String lineBreak = "\n" + "\u2028";
        String[] messages = {
                "创建失败",
                "password=raw-secret",
                "Bearer raw-token",
                "jdbc:postgresql://business_app:raw-password@127.0.0.1:5432/day119_accept",
                "$2a$10$abcdefghijklmnopqrstuv",
                "select * from business.app_user where login_name = $1 params=[raw-sql-param]",
                "PaSs WoRd" + lineBreak + "to ken $2A$10$hash SEL ECT $2x$10$other"
        };
        for (String message : messages) {
            IllegalStateException leaked = new IllegalStateException(message, new IllegalStateException("cause-secret-marker"));
            assertEquals(FailureDiagnostics.OMITTED, AcceptanceAccountRunner.safeMessage(leaked));
            AcceptanceAccountInitializer initializer = mock(AcceptanceAccountInitializer.class);
            when(initializer.initialize(any())).thenThrow(leaked);
            AcceptanceAccountRunner sampleRunner = runner(initializer);
            ListAppender<ILoggingEvent> appender = attach();
            try {
                int code = sampleRunner.executeRequest(
                        environment(), new DefaultApplicationArguments(new String[0]), request());
                String logs = formatted(appender);
                assertEquals(1, code);
                assertTrue(logs.contains("stage=" + FailureDiagnostics.TRANSACTION));
                assertTrue(logs.contains("exception=java.lang.IllegalStateException"));
                assertTrue(logs.contains("message=" + FailureDiagnostics.OMITTED));
                assertFalse(logs.contains(message));
                assertFalse(logs.contains("IllegalStateException:"));
                assertFalse(logs.contains("cause-secret-marker"));
                assertFalse(logs.contains("Caused by"));
                assertFalse(logs.contains("\tat "));
                assertFalse(logs.contains(SECRET));
                assertTrue(appender.list.stream().allMatch(event -> event.getThrowableProxy() == null));
                assertTrue(appender.list.stream().allMatch(event -> {
                    Object[] arguments = event.getArgumentArray();
                    if (arguments == null) {
                        return true;
                    }
                    return Arrays.stream(arguments).noneMatch(Throwable.class::isInstance);
                }));
            } finally {
                detach(appender);
            }
        }
    }

    @Test
    void commitFailureStaysOnTransactionStageAndOmitsDriverMessage() throws Exception {
        try (TransactionalHarness harness = TransactionalHarness.open()) {
            stubSuccess(harness);
            doThrow(new SQLException("commit-secret-marker")).when(harness.connection).commit();
            AcceptanceAccountRunner sampleRunner = runner(harness.initializer);
            ListAppender<ILoggingEvent> appender = attach();
            try {
                int code = sampleRunner.executeRequest(
                        environment(), new DefaultApplicationArguments(new String[0]), request());
                String logs = formatted(appender);
                assertEquals(1, code);
                assertTrue(logs.contains("stage=" + FailureDiagnostics.TRANSACTION));
                assertTrue(logs.contains("exception=org.springframework.transaction.TransactionSystemException"));
                assertTrue(logs.contains("message=" + FailureDiagnostics.OMITTED));
                assertFalse(logs.contains("commit-secret-marker"));
                assertFalse(logs.contains("Caused by"));
                assertFalse(logs.contains("\tat "));
                assertTrue(appender.list.stream().allMatch(event -> event.getThrowableProxy() == null));
                assertTrue(logs.contains("exception="));
            } finally {
                detach(appender);
            }
        }
    }

    @Test
    void successAndDuplicateAccountPathsStayUnchanged() {
        when(session.current()).thenReturn(accepted());
        when(repository.findTenantByCode(any())).thenReturn(Optional.empty());
        when(repository.loginNameExists(any())).thenReturn(false);
        when(identity.createTenant(any(), any())).thenReturn(tenant());
        when(identity.createUser(any(), any(), any())).thenReturn(user());
        when(repository.findRoleByCode("tenant_admin")).thenReturn(Optional.of(role()));
        when(identity.listRoles(USER_ID)).thenReturn(List.of(role()));
        when(identity.currentTenant()).thenReturn(tenant());
        AcceptanceAccountRunner runner = runner(new AcceptanceAccountInitializer(session, repository, identity));
        ListAppender<ILoggingEvent> appender = attach();
        try {
            int created = runner.executeRequest(environment(), new DefaultApplicationArguments(new String[0]), request());
            assertEquals(0, created);
            assertTrue(formatted(appender).contains("验收账号已创建 tenantCode=phase62accept loginName=phase62accept"));
            assertFalse(formatted(appender).contains("验收账号初始化未执行"));
        } finally {
            detach(appender);
        }

        when(repository.findTenantByCode("phase62accept")).thenReturn(Optional.of(tenant()));
        ListAppender<ILoggingEvent> duplicateLog = attach();
        try {
            int duplicate = runner.executeRequest(environment(), new DefaultApplicationArguments(new String[0]), request());
            String logs = formatted(duplicateLog);
            assertEquals(0, duplicate);
            assertTrue(logs.contains("租户编码或登录名已存在，未写入数据，未修改密码"));
            assertFalse(logs.contains("验收账号初始化未执行"));
            verify(identity, times(1)).createTenant(any(), any());
        } finally {
            detach(duplicateLog);
        }
    }

    @Test
    void consoleReadRejectsNullAndDoesNotEchoPassword() {
        BootstrapRejectedException missing = assertThrows(
                BootstrapRejectedException.class, () -> AcceptanceAccountConsole.require(null));
        assertEquals("控制台不可用，已停止", missing.getMessage());

        BootstrapRejectedException mismatch = assertThrows(BootstrapRejectedException.class, () -> AcceptanceAccountConsole.read(new AcceptanceAccountConsole.LineReader() {
            private int passwords;

            @Override
            public String readLine(String prompt) {
                return "";
            }

            @Override
            public char[] readPassword(String prompt) {
                passwords++;
                return (passwords == 1 ? "alpha-secret" : "beta-secret").toCharArray();
            }
        }));
        assertEquals("两次输入的密码不一致", mismatch.getMessage());
        assertFalse(mismatch.getMessage().contains("alpha-secret"));
        assertFalse(mismatch.getMessage().contains("beta-secret"));
    }

    @Test
    void consoleUsesDefaultsAndCanAcceptOtherValues() {
        AccountRequest defaults = AcceptanceAccountConsole.read(reader(new String[] {"", "", ""}, SECRET));
        assertEquals("phase62accept", defaults.tenantCode());
        assertEquals("Phase 6.2 acceptance", defaults.tenantName());
        assertEquals("phase62accept", defaults.loginName());
        assertEquals(SECRET, new String(defaults.password()));
        defaults.wipe();

        AccountRequest custom = AcceptanceAccountConsole.read(reader(
                new String[] {"other-tenant", "其他租户", "other-user"}, SECRET));
        assertEquals("other-tenant", custom.tenantCode());
        assertEquals("其他租户", custom.tenantName());
        assertEquals("other-user", custom.loginName());
        custom.wipe();
    }

    @Test
    void refusesForeignProfilesAndPasswordArguments() {
        assertTrue(BootstrapProfileGuard.foreignProfile(new String[] {"--spring.profiles.active=dev"}, null));
        assertTrue(BootstrapProfileGuard.foreignProfile(new String[0], "prod"));
        assertTrue(BootstrapProfileGuard.foreignProfile(new String[0], "migrate"));
        assertFalse(BootstrapProfileGuard.foreignProfile(new String[0], "bootstrap-account"));
        assertFalse(BootstrapProfileGuard.foreignProfile(new String[0], null));
        assertTrue(BootstrapProfileGuard.requestedOnBusinessEntry(
                new String[] {"--spring.profiles.active=bootstrap-account"}, null));
        assertFalse(BootstrapProfileGuard.requestedOnBusinessEntry(new String[] {"--spring.profiles.active=dev"}, null));

        AcceptanceAccountInitializer initializer = mock(AcceptanceAccountInitializer.class);
        AcceptanceAccountRunner runner = new AcceptanceAccountRunner(
                initializer, new MockEnvironment(), mock(ConfigurableApplicationContext.class));
        MockEnvironment dev = new MockEnvironment();
        dev.setActiveProfiles("dev", "bootstrap-account");
        char[] secret = SECRET.toCharArray();
        int rejected = runner.executeRequest(
                dev,
                new DefaultApplicationArguments("--password=" + SECRET),
                new AccountRequest("phase62accept", "Phase 6.2 acceptance", "phase62accept", secret));
        assertEquals(1, rejected);
        assertEquals('\0', secret[0]);
        verify(initializer, never()).initialize(any());
    }

    @Test
    void jdbcTargetRejectsOtherDatabasesWithoutOpeningThem() {
        assertThrows(IllegalStateException.class, () -> BootstrapAccountDataSourceConfig.requireTarget(
                "jdbc:postgresql://127.0.0.1:5432/enterprise", "business_app"));
        assertThrows(IllegalStateException.class, () -> BootstrapAccountDataSourceConfig.requireTarget(
                "jdbc:postgresql://127.0.0.1:55721/day119_memory_grant_accept", "business_app"));
        assertThrows(IllegalStateException.class, () -> BootstrapAccountDataSourceConfig.requireTarget(
                "jdbc:postgresql://127.0.0.1:55764/phase54_jwt_v9", "business_app"));
        assertThrows(IllegalStateException.class, () -> BootstrapAccountDataSourceConfig.requireTarget(
                "jdbc:postgresql://127.0.0.1:55721/day119_accept", "postgres"));
        IllegalStateException leaked = assertThrows(IllegalStateException.class, () -> BootstrapAccountDataSourceConfig.requireTarget(
                "jdbc:postgresql://127.0.0.1:55721/day119_accept?password=should-not-leak", "business_app"));
        assertFalse(leaked.getMessage().contains("should-not-leak"));
        BootstrapAccountDataSourceConfig.requireTarget(
                "jdbc:postgresql://127.0.0.1:55721/day119_accept?sslmode=disable", "business_app");
    }

    @Test
    void dataSourceFailureDiagnosticPrintsClassNamesOnlyAndRethrows() {
        Logger logger = (Logger) LoggerFactory.getLogger(BootstrapAccountDataSourceConfig.class);
        ListAppender<ILoggingEvent> appender = new ListAppender<>();
        appender.start();
        logger.addAppender(appender);
        String password = "simulated-password";
        String url = "jdbc:postgresql://127.0.0.1:9/day119_accept?password=simulated-password";
        try {
            RuntimeException plain = new RuntimeException(password + " " + url);
            RuntimeException plainThrown = assertThrows(RuntimeException.class,
                    () -> { throw BootstrapAccountDataSourceConfig.reportDataSourceFailure(plain); });
            assertSame(plain, plainThrown);

            SQLException deepest = new SQLException(url + " " + password);
            RuntimeException chained = new RuntimeException(password,
                    new IllegalStateException(url, deepest));
            RuntimeException chainedThrown = assertThrows(RuntimeException.class,
                    () -> { throw BootstrapAccountDataSourceConfig.reportDataSourceFailure(chained); });
            assertSame(chained, chainedThrown);

            IllegalStateException fromFactory = assertThrows(IllegalStateException.class,
                    () -> new BootstrapAccountDataSourceConfig().dataSource(url, "not_business_app", password));
            assertEquals("业务连接必须使用 business_app", fromFactory.getMessage());

            assertEquals(
                    "验收数据源创建失败 exception=java.lang.RuntimeException",
                    appender.list.get(0).getFormattedMessage());
            assertEquals(
                    "验收数据源创建失败 exception=java.lang.RuntimeException"
                            + " cause=java.lang.IllegalStateException cause=java.sql.SQLException",
                    appender.list.get(1).getFormattedMessage());
            assertEquals(
                    "验收数据源创建失败 exception=java.lang.IllegalStateException",
                    appender.list.get(2).getFormattedMessage());
            String logs = formatted(appender);
            assertFalse(logs.contains(password));
            assertFalse(logs.contains(url));
            assertFalse(logs.contains("jdbc:"));
            assertFalse(logs.contains("业务连接必须使用"));
            assertFalse(logs.contains("Caused by"));
            assertTrue(appender.list.stream().allMatch(event -> event.getThrowableProxy() == null));
            assertEquals(3, appender.list.size());
        } finally {
            logger.detachAppender(appender);
        }
    }

    @Test
    void profileLoadsIdentityBeansAndDoesNotDeclareFlyway() throws Exception {
        assertTrue(List.of(IdentityService.class.getAnnotation(Profile.class).value())
                .containsAll(List.of("dev", "prod", "bootstrap-account")));
        assertTrue(List.of(IdentityRepository.class.getAnnotation(Profile.class).value())
                .containsAll(List.of("dev", "prod", "bootstrap-account")));
        assertTrue(List.of(PasswordHasher.class.getAnnotation(Profile.class).value())
                .containsAll(List.of("dev", "prod", "bootstrap-account")));
        String dataSourceProfile = BootstrapAccountDataSourceConfig.class.getAnnotation(Profile.class).value()[0];
        assertTrue(dataSourceProfile.contains("bootstrap-account"));
        assertTrue(dataSourceProfile.contains("!dev"));
        assertTrue(dataSourceProfile.contains("!prod"));
        assertTrue(dataSourceProfile.contains("!migrate"));
        Method transactionManager = BootstrapAccountDataSourceConfig.class.getDeclaredMethod(
                "transactionManager", DataSource.class);
        assertEquals(PlatformTransactionManager.class, transactionManager.getReturnType());
        assertTrue(Arrays.asList(AcceptanceAccountApplication.class.getAnnotation(SpringBootApplication.class).exclude())
                .contains(FlywayAutoConfiguration.class));
        for (Method method : BootstrapAccountDataSourceConfig.class.getDeclaredMethods()) {
            assertFalse(Flyway.class.isAssignableFrom(method.getReturnType()));
        }
        String config = Files.readString(Path.of("src/main/java/com/example/enterprise/bootstrap/BootstrapAccountDataSourceConfig.java"));
        assertTrue(config.contains("return new DataSourceTransactionManager(dataSource)"));
        assertFalse(config.contains("Flyway"));
        String application = Files.readString(Path.of("src/main/java/com/example/enterprise/bootstrap/AcceptanceAccountApplication.java"));
        assertTrue(application.contains("setWebApplicationType(WebApplicationType.NONE)"));
        assertFalse(application.contains("WebApplicationType.SERVLET"));
        String yaml = Files.readString(Path.of("src/main/resources/application-bootstrap-account.yml"));
        assertFalse(yaml.contains("spring.datasource"));
        assertFalse(yaml.contains("spring.flyway"));
        assertFalse(yaml.contains("web-application-type"));
        try (var files = Files.walk(Path.of("src/main/java/com/example/enterprise/bootstrap"))) {
            for (Path file : files.filter(path -> path.toString().endsWith(".java")).toList()) {
                String source = Files.readString(file).toLowerCase();
                assertFalse(source.contains("insert into"), file.toString());
                assertFalse(source.contains("delete from"), file.toString());
                assertFalse(source.contains("update business"), file.toString());
            }
        }
        Transactional annotation = AcceptanceAccountInitializer.class
                .getDeclaredMethod("initialize", AccountRequest.class)
                .getAnnotation(Transactional.class);
        assertEquals(org.springframework.transaction.annotation.Propagation.REQUIRED, annotation.propagation());
        PasswordHasher hasher = new PasswordHasher();
        String hash = hasher.hash(SECRET);
        assertTrue(hash.startsWith("$2"));
        assertFalse(hash.contains(SECRET));
        assertTrue(hasher.matches(SECRET, hash));
    }

    private final DatabaseSession session = mock(DatabaseSession.class);
    private final IdentityRepository repository = mock(IdentityRepository.class);
    private final IdentityService identity = mock(IdentityService.class);

    private static MockEnvironment environment() {
        MockEnvironment environment = new MockEnvironment();
        environment.setActiveProfiles("bootstrap-account");
        return environment;
    }

    private static AcceptanceAccountRunner runner(AcceptanceAccountInitializer initializer) {
        return new AcceptanceAccountRunner(
                initializer, new MockEnvironment(), mock(ConfigurableApplicationContext.class));
    }

    private static ListAppender<ILoggingEvent> attach() {
        Logger logger = (Logger) LoggerFactory.getLogger(AcceptanceAccountRunner.class);
        ListAppender<ILoggingEvent> appender = new ListAppender<>();
        appender.start();
        logger.addAppender(appender);
        return appender;
    }

    private static void detach(ListAppender<ILoggingEvent> appender) {
        ((Logger) LoggerFactory.getLogger(AcceptanceAccountRunner.class)).detachAppender(appender);
    }

    private static String formatted(ListAppender<ILoggingEvent> appender) {
        return appender.list.stream()
                .map(ILoggingEvent::getFormattedMessage)
                .reduce("", (left, right) -> left + "\n" + right);
    }

    private AcceptanceAccountInitializer initializer(DatabaseIdentity identity) {
        when(session.current()).thenReturn(identity);
        return new AcceptanceAccountInitializer(session, repository, this.identity);
    }

    private static DatabaseIdentity accepted() {
        return new DatabaseIdentity("day119_accept", "business_app", false);
    }

    private static AccountRequest request() {
        return new AccountRequest("phase62accept", "Phase 6.2 acceptance", "phase62accept", SECRET.toCharArray());
    }

    private static TenantView tenant() {
        return new TenantView(TENANT_ID, "phase62accept", "Phase 6.2 acceptance", "active");
    }

    private static UserView user() {
        return new UserView(USER_ID, "phase62accept", "Phase 6.2 acceptance", "active");
    }

    private static RoleView role() {
        return new RoleView(ROLE_ID, "tenant_admin", "租户管理员");
    }

    private static void stubSuccess(TransactionalHarness harness) {
        when(harness.session.current()).thenReturn(accepted());
        when(harness.repository.findTenantByCode(any())).thenReturn(Optional.empty());
        when(harness.repository.loginNameExists(any())).thenReturn(false);
        when(harness.identity.createTenant(any(), any())).thenReturn(tenant());
        when(harness.identity.createUser(any(), any(), any())).thenReturn(user());
        when(harness.repository.findRoleByCode("tenant_admin")).thenReturn(Optional.of(role()));
        when(harness.identity.listRoles(USER_ID)).thenReturn(List.of(role()));
        when(harness.identity.currentTenant()).thenReturn(tenant());
    }

    private static AcceptanceAccountConsole.LineReader reader(String[] lines, String password) {
        return new AcceptanceAccountConsole.LineReader() {
            private int line;
            private int passwords;

            @Override
            public String readLine(String prompt) {
                return lines[line++];
            }

            @Override
            public char[] readPassword(String prompt) {
                passwords++;
                return password.toCharArray();
            }
        };
    }

    @Configuration
    @EnableTransactionManagement(proxyTargetClass = true)
    static class TransactionInfrastructure {
    }

    private static final class TransactionalHarness implements AutoCloseable {
        private final AnnotationConfigApplicationContext context;
        private final Connection connection;
        private final DatabaseSession session;
        private final IdentityRepository repository;
        private final IdentityService identity;
        private final AcceptanceAccountInitializer initializer;

        private TransactionalHarness(
                AnnotationConfigApplicationContext context,
                Connection connection,
                DatabaseSession session,
                IdentityRepository repository,
                IdentityService identity,
                AcceptanceAccountInitializer initializer) {
            this.context = context;
            this.connection = connection;
            this.session = session;
            this.repository = repository;
            this.identity = identity;
            this.initializer = initializer;
        }

        static TransactionalHarness open() throws Exception {
            Connection connection = mock(Connection.class);
            DataSource dataSource = mock(DataSource.class);
            when(dataSource.getConnection()).thenReturn(connection);
            when(connection.getAutoCommit()).thenReturn(true);
            DatabaseSession session = mock(DatabaseSession.class);
            IdentityRepository repository = mock(IdentityRepository.class);
            IdentityService identity = mock(IdentityService.class);
            AnnotationConfigApplicationContext context = new AnnotationConfigApplicationContext();
            context.getEnvironment().setActiveProfiles("bootstrap-account");
            context.register(TransactionInfrastructure.class);
            context.registerBean("dataSource", DataSource.class, () -> dataSource);
            context.registerBean(
                    "transactionManager",
                    PlatformTransactionManager.class,
                    () -> new DataSourceTransactionManager(dataSource));
            context.registerBean("databaseSession", DatabaseSession.class, () -> session);
            context.registerBean("identityRepository", IdentityRepository.class, () -> repository);
            context.registerBean("identityService", IdentityService.class, () -> identity);
            context.registerBean(AcceptanceAccountInitializer.class);
            context.refresh();
            return new TransactionalHarness(
                    context,
                    connection,
                    session,
                    repository,
                    identity,
                    context.getBean(AcceptanceAccountInitializer.class));
        }

        @Override
        public void close() {
            context.close();
        }
    }
}
