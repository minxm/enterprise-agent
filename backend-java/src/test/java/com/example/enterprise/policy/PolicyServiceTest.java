package com.example.enterprise.policy;

import com.example.enterprise.auth.AuthenticatedUser;
import com.example.enterprise.file.FileViews.FileView;
import com.example.enterprise.file.StoredFileService;
import com.example.enterprise.identity.IdentityException;
import com.example.enterprise.identity.IdentityRepository;
import com.example.enterprise.identity.IdentityService;
import com.example.enterprise.identity.TenantContext;
import com.example.enterprise.policy.PolicyViews.PolicyView;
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

class PolicyServiceTest {

    private static final UUID TENANT_ID = UUID.fromString("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa");
    private static final UUID OTHER_TENANT_ID = UUID.fromString("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb");
    private static final UUID ADMIN_ID = UUID.fromString("cccccccc-cccc-4ccc-8ccc-cccccccccccc");
    private static final UUID EMPLOYEE_ID = UUID.fromString("dddddddd-dddd-4ddd-8ddd-dddddddddddd");
    private static final UUID POLICY_ID = UUID.fromString("eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee");
    private static final UUID FILE_ID = UUID.fromString("ffffffff-ffff-4fff-8fff-ffffffffffff");
    private static final Instant CREATED = Instant.parse("2026-12-29T08:00:00Z");

    private final PolicyRepository policies = mock(PolicyRepository.class);
    private final IdentityRepository identities = mock(IdentityRepository.class);
    private final IdentityService identity = mock(IdentityService.class);
    private final StoredFileService files = mock(StoredFileService.class);
    private final PolicyService service = new PolicyService(policies, identities, identity, files);

    @AfterEach
    void clearTenant() {
        TenantContext.clear();
    }

    @Test
    void employeeCannotManagePolicies() {
        TenantContext.set(TENANT_ID);
        when(identity.hasPermission(EMPLOYEE_ID, PolicyService.MANAGE)).thenReturn(false);

        IdentityException exception = assertThrows(IdentityException.class, () -> service.list(employee()));
        assertEquals(HttpStatus.FORBIDDEN, exception.status());
        assertEquals("无权管理条款库", exception.getMessage());
        verify(policies, never()).list();
    }

    @Test
    void mismatchedTenantContextIsRejected() {
        TenantContext.set(OTHER_TENANT_ID);
        IdentityException exception = assertThrows(IdentityException.class, () -> service.list(admin()));
        assertEquals(HttpStatus.FORBIDDEN, exception.status());
        verify(identities, never()).applyTenant(any());
    }

    @Test
    void adminListsCurrentTenantPolicies() {
        TenantContext.set(TENANT_ID);
        when(identity.hasPermission(ADMIN_ID, PolicyService.MANAGE)).thenReturn(true);
        when(policies.list()).thenReturn(List.of(policy("active")));

        List<PolicyView> listed = service.list(admin());

        verify(identities).applyTenant(TENANT_ID);
        verify(policies).applyTenant(TENANT_ID);
        assertEquals(1, listed.size());
        assertEquals("账期制度", listed.getFirst().title());
    }

    @Test
    void blankTitleIsRejectedBeforeUpload() {
        TenantContext.set(TENANT_ID);
        when(identity.hasPermission(ADMIN_ID, PolicyService.MANAGE)).thenReturn(true);

        IdentityException exception = assertThrows(
                IdentityException.class,
                () -> service.create(admin(), "  ", "policy.txt", "条款".getBytes()));
        assertEquals(HttpStatus.BAD_REQUEST, exception.status());
        verify(files, never()).upload(any(), any(), any());
    }

    @Test
    void disableIsIdempotent() {
        TenantContext.set(TENANT_ID);
        when(identity.hasPermission(ADMIN_ID, PolicyService.MANAGE)).thenReturn(true);
        when(policies.find(POLICY_ID)).thenReturn(Optional.of(policy("disabled")));

        PolicyView disabled = service.disable(admin(), POLICY_ID);

        assertEquals("disabled", disabled.status());
        verify(policies, never()).disable(any(), any());
    }

    @Test
    void createStoresUploadedFile() {
        TenantContext.set(TENANT_ID);
        when(identity.hasPermission(ADMIN_ID, PolicyService.MANAGE)).thenReturn(true);
        when(files.upload(eq(admin()), eq("policy.txt"), any())).thenReturn(fileView());
        when(policies.find(any())).thenReturn(Optional.of(policy("active")));

        PolicyView created = service.create(admin(), "账期制度", "policy.txt", "条款正文".getBytes());

        verify(policies).insert(any());
        assertEquals("账期制度", created.title());
    }

    @Test
    void downloadOpensThePolicyFileWithoutTheGenericContractPath() {
        TenantContext.set(TENANT_ID);
        when(identity.hasPermission(ADMIN_ID, PolicyService.MANAGE)).thenReturn(true);
        when(policies.find(POLICY_ID)).thenReturn(Optional.of(policy("disabled")));
        when(files.openPolicyFile(FILE_ID)).thenReturn(
                new com.example.enterprise.file.FileViews.PendingDownload(fileView(), "enterprise-agent", "tenant/files/policy.txt"));

        var pending = service.download(admin(), POLICY_ID);

        verify(files).openPolicyFile(FILE_ID);
        verify(files, never()).open(FILE_ID);
        assertEquals(FILE_ID, pending.file().id());
    }

    private static AuthenticatedUser admin() {
        return new AuthenticatedUser(ADMIN_ID, TENANT_ID, "owner");
    }

    private static AuthenticatedUser employee() {
        return new AuthenticatedUser(EMPLOYEE_ID, TENANT_ID, "clerk");
    }

    private static PolicyView policy(String status) {
        return new PolicyView(
                POLICY_ID, "账期制度", status, FILE_ID, "policy.txt", "text/plain",
                12, "txt", "a".repeat(64), ADMIN_ID, CREATED, CREATED);
    }

    private static FileView fileView() {
        return new FileView(FILE_ID, "policy.txt", "text/plain", 12, "txt", "a".repeat(64), "ready", ADMIN_ID, CREATED);
    }
}
