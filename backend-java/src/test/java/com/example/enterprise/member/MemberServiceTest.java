package com.example.enterprise.member;

import com.example.enterprise.auth.AuthenticatedUser;
import com.example.enterprise.identity.IdentityException;
import com.example.enterprise.identity.IdentityRepository;
import com.example.enterprise.identity.IdentityService;
import com.example.enterprise.identity.TenantContext;
import com.example.enterprise.member.MemberRepository.MemberRow;
import com.example.enterprise.member.MemberRequests.ChangeMemberRoleRequest;
import com.example.enterprise.member.MemberViews.MemberRoleView;
import com.example.enterprise.member.MemberViews.MemberView;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpStatus;

import java.time.Instant;
import java.util.List;
import java.util.Optional;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class MemberServiceTest {

    private static final UUID TENANT_ID = UUID.fromString("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa");
    private static final UUID OTHER_TENANT_ID = UUID.fromString("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb");
    private static final UUID ADMIN_ID = UUID.fromString("cccccccc-cccc-4ccc-8ccc-cccccccccccc");
    private static final UUID EMPLOYEE_ID = UUID.fromString("dddddddd-dddd-4ddd-8ddd-dddddddddddd");
    private static final UUID ROLE_ID = UUID.fromString("eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee");
    private static final Instant CREATED = Instant.parse("2026-12-24T05:00:00Z");

    private final MemberRepository members = mock(MemberRepository.class);
    private final IdentityRepository identities = mock(IdentityRepository.class);
    private final IdentityService identity = mock(IdentityService.class);
    private final MemberService service = new MemberService(members, identities, identity);

    @AfterEach
    void clearTenant() {
        TenantContext.clear();
    }

    @Test
    void unauthenticatedCallerIsRejected() {
        IdentityException exception = assertThrows(IdentityException.class, () -> service.list(null));
        assertEquals(HttpStatus.UNAUTHORIZED, exception.status());
        verify(members, never()).listMembers();
    }

    @Test
    void employeeCannotManageMembers() {
        TenantContext.set(TENANT_ID);
        when(identity.hasPermission(EMPLOYEE_ID, MemberService.MANAGE)).thenReturn(false);

        IdentityException exception = assertThrows(IdentityException.class, () -> service.list(employee()));
        assertEquals(HttpStatus.FORBIDDEN, exception.status());
        assertEquals("无权管理成员", exception.getMessage());
        verify(members, never()).listMembers();
    }

    @Test
    void mismatchedTenantContextIsRejected() {
        TenantContext.set(OTHER_TENANT_ID);
        IdentityException exception = assertThrows(IdentityException.class, () -> service.list(admin()));
        assertEquals(HttpStatus.FORBIDDEN, exception.status());
        verify(identities, never()).applyTenant(any());
    }

    @Test
    void adminListsCurrentTenantMembers() {
        TenantContext.set(TENANT_ID);
        when(identity.hasPermission(ADMIN_ID, MemberService.MANAGE)).thenReturn(true);
        when(members.listMembers()).thenReturn(List.of(employeeRow("active")));
        when(members.listRoles(EMPLOYEE_ID)).thenReturn(List.of(role("approver", "审批人")));

        List<MemberView> listed = service.list(admin());

        verify(identities).applyTenant(TENANT_ID);
        assertEquals(1, listed.size());
        assertEquals("clerk", listed.getFirst().loginName());
        assertEquals("approver", listed.getFirst().roles().getFirst().code());
    }

    @Test
    void missingMemberIsNotFound() {
        TenantContext.set(TENANT_ID);
        when(identity.hasPermission(ADMIN_ID, MemberService.MANAGE)).thenReturn(true);
        when(members.findMember(EMPLOYEE_ID)).thenReturn(Optional.empty());

        IdentityException exception = assertThrows(IdentityException.class, () -> service.get(admin(), EMPLOYEE_ID));
        assertEquals(HttpStatus.NOT_FOUND, exception.status());
    }

    @Test
    void tenantAdminRoleCannotBeGranted() {
        TenantContext.set(TENANT_ID);
        when(identity.hasPermission(ADMIN_ID, MemberService.MANAGE)).thenReturn(true);

        IdentityException exception = assertThrows(IdentityException.class, () ->
                service.changeRole(admin(), EMPLOYEE_ID, new ChangeMemberRoleRequest("tenant_admin")));
        assertEquals(HttpStatus.BAD_REQUEST, exception.status());
        verify(members, never()).deleteEmployeeRoles(any());
    }

    @Test
    void adminRoleCannotBeChanged() {
        TenantContext.set(TENANT_ID);
        when(identity.hasPermission(ADMIN_ID, MemberService.MANAGE)).thenReturn(true);
        when(members.findMember(ADMIN_ID)).thenReturn(Optional.of(adminRow()));
        when(members.listRoles(ADMIN_ID)).thenReturn(List.of(role("tenant_admin", "租户管理员")));

        IdentityException exception = assertThrows(IdentityException.class, () ->
                service.changeRole(admin(), ADMIN_ID, new ChangeMemberRoleRequest("approver")));
        assertEquals(HttpStatus.CONFLICT, exception.status());
        verify(members, never()).deleteEmployeeRoles(any());
    }

    @Test
    void employeeRoleIsReplacedNotAdded() {
        TenantContext.set(TENANT_ID);
        when(identity.hasPermission(ADMIN_ID, MemberService.MANAGE)).thenReturn(true);
        when(members.findMember(EMPLOYEE_ID)).thenReturn(Optional.of(employeeRow("active")));
        when(members.listRoles(EMPLOYEE_ID))
                .thenReturn(List.of(role("contract_manager", "合同管理员")))
                .thenReturn(List.of(role("approver", "审批人")));
        when(members.findRoleIdByCode("approver")).thenReturn(Optional.of(ROLE_ID));

        MemberView updated = service.changeRole(admin(), EMPLOYEE_ID, new ChangeMemberRoleRequest("approver"));

        verify(members).deleteEmployeeRoles(EMPLOYEE_ID);
        verify(members).insertUserRole(EMPLOYEE_ID, ROLE_ID, TENANT_ID);
        assertEquals("approver", updated.roles().getFirst().code());
    }

    @Test
    void adminCannotDisableSelf() {
        TenantContext.set(TENANT_ID);
        when(identity.hasPermission(ADMIN_ID, MemberService.MANAGE)).thenReturn(true);

        IdentityException exception = assertThrows(IdentityException.class, () -> service.disable(admin(), ADMIN_ID));
        assertEquals(HttpStatus.CONFLICT, exception.status());
        assertEquals("不能停用当前账号", exception.getMessage());
        verify(members, never()).disableMember(any(), any());
    }

    @Test
    void adminAccountCannotBeDisabled() {
        UUID otherAdmin = UUID.fromString("ffffffff-ffff-4fff-8fff-ffffffffffff");
        TenantContext.set(TENANT_ID);
        when(identity.hasPermission(ADMIN_ID, MemberService.MANAGE)).thenReturn(true);
        when(members.findMember(otherAdmin)).thenReturn(Optional.of(
                new MemberRow(otherAdmin, "owner2", "Owner2", "active", CREATED)));
        when(members.listRoles(otherAdmin)).thenReturn(List.of(role("tenant_admin", "租户管理员")));

        IdentityException exception = assertThrows(IdentityException.class, () -> service.disable(admin(), otherAdmin));
        assertEquals(HttpStatus.CONFLICT, exception.status());
        verify(members, never()).disableMember(any(), any());
    }

    @Test
    void alreadyDisabledMemberCannotBeDisabledAgain() {
        TenantContext.set(TENANT_ID);
        when(identity.hasPermission(ADMIN_ID, MemberService.MANAGE)).thenReturn(true);
        when(members.findMember(EMPLOYEE_ID)).thenReturn(Optional.of(employeeRow("disabled")));
        when(members.listRoles(EMPLOYEE_ID)).thenReturn(List.of(role("approver", "审批人")));
        when(members.countActiveTenantAdmins()).thenReturn(1);

        IdentityException exception = assertThrows(IdentityException.class, () -> service.disable(admin(), EMPLOYEE_ID));
        assertEquals(HttpStatus.CONFLICT, exception.status());
        assertEquals("成员已停用", exception.getMessage());
        verify(members, never()).disableMember(any(), any());
    }

    @Test
    void disableUsesSingleRepositoryUpdate() {
        TenantContext.set(TENANT_ID);
        when(identity.hasPermission(ADMIN_ID, MemberService.MANAGE)).thenReturn(true);
        when(members.findMember(EMPLOYEE_ID))
                .thenReturn(Optional.of(employeeRow("active")))
                .thenReturn(Optional.of(employeeRow("disabled")));
        when(members.listRoles(EMPLOYEE_ID)).thenReturn(List.of(role("approver", "审批人")));
        when(members.countActiveTenantAdmins()).thenReturn(1);
        when(members.disableMember(EMPLOYEE_ID, TENANT_ID)).thenReturn(1);

        MemberView disabled = service.disable(admin(), EMPLOYEE_ID);

        verify(members).disableMember(eq(EMPLOYEE_ID), eq(TENANT_ID));
        assertEquals("disabled", disabled.status());
    }

    private static AuthenticatedUser admin() {
        return new AuthenticatedUser(ADMIN_ID, TENANT_ID, "admin", 0);
    }

    private static AuthenticatedUser employee() {
        return new AuthenticatedUser(EMPLOYEE_ID, TENANT_ID, "clerk", 0);
    }

    private static MemberRow employeeRow(String status) {
        return new MemberRow(EMPLOYEE_ID, "clerk", "Clerk", status, CREATED);
    }

    private static MemberRow adminRow() {
        return new MemberRow(ADMIN_ID, "admin", "Admin", "active", CREATED);
    }

    private static MemberRoleView role(String code, String name) {
        return new MemberRoleView(code, name);
    }
}
