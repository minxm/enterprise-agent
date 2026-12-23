package com.example.enterprise.invitation;

import com.example.enterprise.auth.AuthenticatedUser;
import com.example.enterprise.identity.IdentityException;
import com.example.enterprise.identity.IdentityRepository;
import com.example.enterprise.identity.IdentityService;
import com.example.enterprise.identity.IdentityViews.RoleView;
import com.example.enterprise.identity.IdentityViews.TenantView;
import com.example.enterprise.identity.IdentityViews.UserView;
import com.example.enterprise.identity.TenantContext;
import com.example.enterprise.invitation.InvitationRepository.InvitationRow;
import com.example.enterprise.invitation.InvitationRequests.AcceptInvitationRequest;
import com.example.enterprise.invitation.InvitationRequests.CreateInvitationRequest;
import com.example.enterprise.invitation.InvitationRequests.PreviewInvitationRequest;
import com.example.enterprise.invitation.InvitationViews.InvitationAccepted;
import com.example.enterprise.invitation.InvitationViews.InvitationCreated;
import com.fasterxml.jackson.databind.JsonMappingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.transaction.annotation.Transactional;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.Optional;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class InvitationServiceTest {

    private static final Instant NOW = Instant.parse("2026-12-18T06:00:00Z");
    private static final String TOKEN = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQ";
    private static final String PASSWORD = "Accept-Strong-2026!";
    private static final UUID TENANT_ID = UUID.fromString("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa");
    private static final UUID OTHER_TENANT_ID = UUID.fromString("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb");
    private static final UUID ADMIN_ID = UUID.fromString("cccccccc-cccc-4ccc-8ccc-cccccccccccc");
    private static final UUID EMPLOYEE_ID = UUID.fromString("dddddddd-dddd-4ddd-8ddd-dddddddddddd");
    private static final UUID INVITATION_ID = UUID.fromString("eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee");
    private static final UUID ROLE_ID = UUID.fromString("ffffffff-ffff-4fff-8fff-ffffffffffff");
    private static final UUID NEW_USER_ID = UUID.fromString("11111111-1111-4111-8111-111111111111");

    private final InvitationRepository invitations = mock(InvitationRepository.class);
    private final IdentityRepository identities = mock(IdentityRepository.class);
    private final IdentityService identity = mock(IdentityService.class);
    private final InvitationService service = new InvitationService(
            invitations, identities, identity, Clock.fixed(NOW, ZoneOffset.UTC));

    @AfterEach
    void clearContexts() {
        TenantContext.clear();
        SecurityContextHolder.clearContext();
    }

    @Test
    void tenantAdminCreatesInvitationAndStoresOnlyTheDigest() {
        authenticate(admin());
        when(identity.hasPermission(ADMIN_ID, InvitationService.MANAGE)).thenReturn(true);
        when(identities.findTenant(TENANT_ID)).thenReturn(Optional.of(tenant("reg-example")));

        InvitationCreated created = service.create(admin(), new CreateInvitationRequest("new.user", "approver"));

        assertTrue(created.invitePath().startsWith("/invite#reg-example."));
        String token = created.invitePath().substring(created.invitePath().indexOf('.') + 1);
        org.mockito.ArgumentCaptor<String> hash = org.mockito.ArgumentCaptor.forClass(String.class);
        verify(invitations).insert(any(), eq(TENANT_ID), eq("new.user"), eq("approver"), hash.capture(), eq(ADMIN_ID), eq(NOW.plus(InvitationService.VALID_FOR)));
        assertEquals(InvitationTokens.sha256(token), hash.getValue());
        assertEquals(64, hash.getValue().length());
        assertFalse(hash.getValue().equals(token));
        assertFalse(created.invitePath().contains(hash.getValue()));
        verify(invitations).insertAudit(any(), eq(TENANT_ID), eq(ADMIN_ID), eq("invitation.create"), eq("new.user"), eq("approver"));
        verify(identity, never()).assignRole(any(), any());
    }

    @Test
    void employeeWithoutTenantManageCannotCreateOrRevoke() {
        authenticate(employee());
        when(identity.hasPermission(EMPLOYEE_ID, InvitationService.MANAGE)).thenReturn(false);

        IdentityException create = assertThrows(IdentityException.class,
                () -> service.create(employee(), new CreateInvitationRequest("new.user", "contract_manager")));
        IdentityException revoke = assertThrows(IdentityException.class, () -> service.revoke(employee(), INVITATION_ID));

        assertEquals(403, create.status().value());
        assertEquals(403, revoke.status().value());
        verify(invitations, never()).insert(any(), any(), any(), any(), any(), any(), any());
        verify(invitations, never()).revoke(any());
    }

    @Test
    void roleOutsideTheWhitelistIsRejected() {
        authenticate(admin());
        when(identity.hasPermission(ADMIN_ID, InvitationService.MANAGE)).thenReturn(true);

        IdentityException rejected = assertThrows(IdentityException.class,
                () -> service.create(admin(), new CreateInvitationRequest("new.user", "tenant_admin")));

        assertEquals(400, rejected.status().value());
        verify(invitations, never()).insert(any(), any(), any(), any(), any(), any(), any());
    }

    @Test
    void duplicateLoginInTheSameTenantIsRejected() {
        authenticate(admin());
        when(identity.hasPermission(ADMIN_ID, InvitationService.MANAGE)).thenReturn(true);
        when(identities.loginNameExists("taken.user")).thenReturn(true);

        IdentityException rejected = assertThrows(IdentityException.class,
                () -> service.create(admin(), new CreateInvitationRequest("taken.user", "contract_manager")));

        assertEquals(409, rejected.status().value());
        assertEquals("同一租户内登录名已存在", rejected.getMessage());
        verify(identities).applyTenant(TENANT_ID);
        verify(invitations, never()).insert(any(), any(), any(), any(), any(), any(), any());
    }

    @Test
    void validTokenCreatesTheUserInTheInvitationTenantWithTheStoredRole() {
        AuthenticatedUser outsider = new AuthenticatedUser(ADMIN_ID, OTHER_TENANT_ID, "outsider", 0);
        authenticate(outsider);
        InvitationRow row = pending("approver");
        when(identities.findTenantByCode("reg-example")).thenReturn(Optional.of(tenant("reg-example")));
        when(invitations.findByTokenHash(InvitationTokens.sha256(TOKEN))).thenReturn(Optional.of(row));
        when(invitations.claim(INVITATION_ID)).thenReturn(1);
        when(invitations.bindAcceptedUser(INVITATION_ID, NEW_USER_ID)).thenReturn(1);
        when(identities.findRoleByCode("approver")).thenReturn(Optional.of(new RoleView(ROLE_ID, "approver", "审批人")));
        AtomicReference<UUID> tenantDuringCreate = new AtomicReference<>();
        when(identity.createUser(eq("invited.user"), eq(PASSWORD), eq("李四"))).thenAnswer(invocation -> {
            tenantDuringCreate.set(TenantContext.require());
            return new UserView(NEW_USER_ID, "invited.user", "李四", "active");
        });

        InvitationAccepted accepted = service.accept(acceptRequest(null));

        assertEquals("reg-example", accepted.tenantCode());
        assertEquals("invited.user", accepted.loginName());
        assertEquals(TENANT_ID, tenantDuringCreate.get());
        assertFalse(OTHER_TENANT_ID.equals(tenantDuringCreate.get()));
        verify(identities).applyTenant(TENANT_ID);
        verify(identity).assignRole(NEW_USER_ID, ROLE_ID);
        verify(identity, never()).assignRole(eq(NEW_USER_ID), eq(ADMIN_ID));
        verify(invitations).insertAudit(INVITATION_ID, TENANT_ID, NEW_USER_ID, "invitation.accept", "invited.user", "approver");
        assertTrue(SecurityContextHolder.getContext().getAuthentication().getPrincipal() instanceof AuthenticatedUser);
    }

    @Test
    void acceptRejectsTenantAdminEvenIfARowCarriesIt() {
        when(identities.findTenantByCode("reg-example")).thenReturn(Optional.of(tenant("reg-example")));
        when(invitations.findByTokenHash(any())).thenReturn(Optional.of(pending("tenant_admin")));

        IdentityException rejected = assertThrows(IdentityException.class, () -> service.accept(acceptRequest(null)));

        assertEquals("邀请角色不合法", rejected.getMessage());
        verify(invitations, never()).claim(any());
        verify(identity, never()).createUser(any(), any(), any());
    }

    @Test
    void expiredRevokedUsedAndUnknownTokensCannotBeAccepted() {
        when(identities.findTenantByCode("reg-example")).thenReturn(Optional.of(tenant("reg-example")));
        when(invitations.findByTokenHash(any())).thenReturn(Optional.empty());
        when(invitations.findByTokenHash(InvitationTokens.sha256(TOKEN)))
                .thenReturn(Optional.of(row("pending", "approver", NOW.minus(Duration.ofSeconds(1)), null, null)))
                .thenReturn(Optional.of(row("revoked", "approver", NOW.plus(Duration.ofDays(1)), null, NOW)))
                .thenReturn(Optional.of(row("accepted", "approver", NOW.plus(Duration.ofDays(1)), NOW, null)));

        assertEquals("邀请已过期", assertThrows(IdentityException.class, () -> service.accept(acceptRequest(null))).getMessage());
        assertEquals("邀请已撤销", assertThrows(IdentityException.class, () -> service.accept(acceptRequest(null))).getMessage());
        assertEquals("邀请已使用", assertThrows(IdentityException.class, () -> service.accept(acceptRequest(null))).getMessage());
        assertEquals("邀请无效", assertThrows(IdentityException.class, () -> service.accept(acceptRequest(
                "0123456789abcdef0123456789abcdef0123456789A"))).getMessage());
        verify(identity, never()).createUser(any(), any(), any());
        verify(invitations, never()).claim(any());
    }

    @Test
    void anotherTenantCannotReadOrRevokeTheInvitation() {
        authenticate(admin());
        when(identity.hasPermission(ADMIN_ID, InvitationService.MANAGE)).thenReturn(true);
        when(invitations.findById(INVITATION_ID)).thenReturn(Optional.empty());
        when(identities.findTenantByCode("other-tenant")).thenReturn(Optional.of(
                new TenantView(OTHER_TENANT_ID, "other-tenant", "其他企业", "active")));
        when(invitations.findByTokenHash(any())).thenReturn(Optional.of(pending("approver")));

        assertEquals("邀请不存在", assertThrows(IdentityException.class, () -> service.revoke(admin(), INVITATION_ID)).getMessage());
        assertEquals("邀请无效", assertThrows(IdentityException.class,
                () -> service.preview(new PreviewInvitationRequest("other-tenant", TOKEN))).getMessage());
        verify(invitations, never()).revoke(any());
        verify(identity, never()).createUser(any(), any(), any());
    }

    @Test
    void userCreationFailureDoesNotAuditOrBind() {
        when(identities.findTenantByCode("reg-example")).thenReturn(Optional.of(tenant("reg-example")));
        when(invitations.findByTokenHash(any())).thenReturn(Optional.of(pending("contract_manager")));
        when(invitations.claim(INVITATION_ID)).thenReturn(1);
        when(identity.createUser(any(), any(), any())).thenThrow(new IdentityException(org.springframework.http.HttpStatus.CONFLICT, "同一租户内登录名已存在"));

        IdentityException rejected = assertThrows(IdentityException.class, () -> service.accept(acceptRequest(null)));

        assertEquals("同一租户内登录名已存在", rejected.getMessage());
        verify(invitations, never()).bindAcceptedUser(any(), any());
        verify(invitations, never()).insertAudit(any(), any(), any(), any(), any(), any());
        verify(identity, never()).assignRole(any(), any());
    }

    @Test
    void roleAssignmentFailureDoesNotBindOrAudit() {
        when(identities.findTenantByCode("reg-example")).thenReturn(Optional.of(tenant("reg-example")));
        when(invitations.findByTokenHash(any())).thenReturn(Optional.of(pending("approver")));
        when(invitations.claim(INVITATION_ID)).thenReturn(1);
        when(identity.createUser(any(), any(), any())).thenReturn(new UserView(NEW_USER_ID, "invited.user", "李四", "active"));
        when(identities.findRoleByCode("approver")).thenReturn(Optional.of(new RoleView(ROLE_ID, "approver", "审批人")));
        org.mockito.Mockito.doThrow(new IdentityException(org.springframework.http.HttpStatus.CONFLICT, "不能跨租户分配角色"))
                .when(identity).assignRole(NEW_USER_ID, ROLE_ID);

        assertEquals("不能跨租户分配角色", assertThrows(IdentityException.class, () -> service.accept(acceptRequest(null))).getMessage());
        verify(invitations, never()).bindAcceptedUser(any(), any());
        verify(invitations, never()).insertAudit(any(), any(), any(), any(), any(), any());
    }

    @Test
    void concurrentAcceptClaimsTheInvitationOnce() throws Exception {
        when(identities.findTenantByCode("reg-example")).thenReturn(Optional.of(tenant("reg-example")));
        when(invitations.findByTokenHash(any())).thenReturn(Optional.of(pending("approver")));
        when(invitations.findById(INVITATION_ID)).thenReturn(Optional.of(
                row("accepted", "approver", NOW.plus(Duration.ofDays(1)), NOW, null)));
        AtomicInteger claims = new AtomicInteger();
        when(invitations.claim(INVITATION_ID)).thenAnswer(invocation -> claims.incrementAndGet() == 1 ? 1 : 0);
        when(invitations.bindAcceptedUser(INVITATION_ID, NEW_USER_ID)).thenReturn(1);
        when(identities.findRoleByCode("approver")).thenReturn(Optional.of(new RoleView(ROLE_ID, "approver", "审批人")));
        when(identity.createUser(any(), any(), any())).thenReturn(new UserView(NEW_USER_ID, "invited.user", "李四", "active"));
        ExecutorService pool = Executors.newFixedThreadPool(2);
        CountDownLatch start = new CountDownLatch(1);
        try {
            Future<Object> first = pool.submit(() -> acceptAfter(start));
            Future<Object> second = pool.submit(() -> acceptAfter(start));
            start.countDown();
            int successes = 0;
            successes += outcome(first);
            successes += outcome(second);
            assertEquals(1, successes);
        } finally {
            pool.shutdownNow();
        }
        verify(identity, times(1)).createUser(any(), any(), any());
        verify(identity, times(1)).assignRole(NEW_USER_ID, ROLE_ID);
        verify(invitations, times(1)).insertAudit(eq(INVITATION_ID), eq(TENANT_ID), eq(NEW_USER_ID), eq("invitation.accept"), any(), any());
    }

    @Test
    void listShowsExpiryWithoutReturningAToken() {
        authenticate(admin());
        when(identity.hasPermission(ADMIN_ID, InvitationService.MANAGE)).thenReturn(true);
        when(invitations.list()).thenReturn(java.util.List.of(
                row("pending", "approver", NOW.minusSeconds(5), null, null)));

        var items = service.list(admin());

        assertEquals(1, items.size());
        assertEquals("expired", items.getFirst().status());
        assertEquals("approver", items.getFirst().roleCode());
        assertFalse(InvitationRepository.LIST_SQL.contains("token_hash"));
        assertTrue(InvitationRepository.CLAIM_SQL.contains("status = 'pending'"));
        assertTrue(InvitationRepository.CLAIM_SQL.contains("expires_at > now()"));
    }

    @Test
    void acceptanceAndAdminMethodsShareOneTransactionBoundary() throws Exception {
        assertNotNull(InvitationService.class.getMethod("create", AuthenticatedUser.class, CreateInvitationRequest.class).getAnnotation(Transactional.class));
        assertNotNull(InvitationService.class.getMethod("revoke", AuthenticatedUser.class, UUID.class).getAnnotation(Transactional.class));
        assertNotNull(InvitationService.class.getMethod("accept", AcceptInvitationRequest.class).getAnnotation(Transactional.class));
    }

    @Test
    void migrationKeepsTheDigestForceRlsAndEmployeeRolesOnly() throws Exception {
        Path path = Path.of("src/main/resources/db/migration/V10__create_employee_invitation.sql");
        if (!Files.exists(path)) {
            path = Path.of("backend-java").resolve(path);
        }
        String sql = Files.readString(path).toLowerCase();
        assertTrue(sql.contains("token_hash char(64)"));
        assertFalse(sql.contains("token text"));
        assertTrue(sql.contains("force row level security"));
        assertTrue(sql.contains("grant select, insert, update on business.employee_invitation to business_app"));
        assertTrue(sql.contains("revoke delete on business.employee_invitation from business_app"));
        assertTrue(sql.contains("grant select, insert on business.employee_invitation_audit to business_app"));
        assertTrue(sql.contains("revoke update, delete on business.employee_invitation_audit from business_app"));
        assertTrue(sql.contains("employee_invitation_one_pending"));
        assertTrue(sql.contains("deferrable initially deferred"));
        assertTrue(sql.contains("check (role_code in ('contract_manager', 'approver'))"));
        assertTrue(sql.contains("'invitation.create', 'invitation.revoke', 'invitation.accept'"));
        assertFalse(sql.contains("tenant_admin"));
    }

    @Test
    void createRequestRejectsAClientTenantId() {
        ObjectMapper mapper = new ObjectMapper();
        assertThrows(JsonMappingException.class, () -> mapper.readValue("""
                {"loginName":"new.user","roleCode":"approver","tenantId":"aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}
                """, CreateInvitationRequest.class));
    }

    @Test
    void randomTokenIsNotTheStoredDigest() {
        String token = InvitationTokens.randomToken();
        String digest = InvitationTokens.sha256(token);
        assertEquals(43, token.length());
        assertEquals(64, digest.length());
        assertFalse(digest.equals(token));
        assertTrue(digest.matches("[0-9a-f]{64}"));
    }

    private Object acceptAfter(CountDownLatch start) throws Exception {
        start.await();
        try {
            return service.accept(acceptRequest(null));
        } catch (IdentityException exception) {
            return exception;
        }
    }

    private static int outcome(Future<Object> future) throws Exception {
        Object value = future.get();
        if (value instanceof InvitationAccepted) {
            return 1;
        }
        if (value instanceof IdentityException exception && "邀请已使用".equals(exception.getMessage())) {
            return 0;
        }
        throw new AssertionError(value);
    }

    private void authenticate(AuthenticatedUser user) {
        SecurityContextHolder.getContext().setAuthentication(new UsernamePasswordAuthenticationToken(user, null));
    }

    private static AuthenticatedUser admin() {
        return new AuthenticatedUser(ADMIN_ID, TENANT_ID, "admin", 0);
    }

    private static AuthenticatedUser employee() {
        return new AuthenticatedUser(EMPLOYEE_ID, TENANT_ID, "employee", 0);
    }

    private static TenantView tenant(String code) {
        return new TenantView(TENANT_ID, code, "示例企业", "active");
    }

    private static InvitationRow pending(String roleCode) {
        return row(roleCode.equals("tenant_admin") ? "pending" : "pending", roleCode, NOW.plus(Duration.ofDays(1)), null, null);
    }

    private static InvitationRow row(String status, String roleCode, Instant expiresAt, Instant usedAt, Instant revokedAt) {
        return new InvitationRow(INVITATION_ID, TENANT_ID, "invited.user", roleCode, status, expiresAt, usedAt, revokedAt, NOW);
    }

    private static AcceptInvitationRequest acceptRequest(String token) {
        return new AcceptInvitationRequest("reg-example", token == null ? TOKEN : token, "李四", PASSWORD, null);
    }
}
