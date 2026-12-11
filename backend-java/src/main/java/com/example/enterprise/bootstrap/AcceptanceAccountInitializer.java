package com.example.enterprise.bootstrap;

import com.example.enterprise.identity.IdentityRepository;
import com.example.enterprise.identity.IdentityService;
import com.example.enterprise.identity.IdentityViews.RoleView;
import com.example.enterprise.identity.IdentityViews.TenantView;
import com.example.enterprise.identity.IdentityViews.UserView;
import com.example.enterprise.identity.TenantContext;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Component;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.interceptor.TransactionAspectSupport;
import org.springframework.transaction.support.TransactionSynchronizationManager;

import java.util.List;

@Component
@Profile("bootstrap-account & !dev & !prod & !migrate")
public class AcceptanceAccountInitializer {

    static final String ROLE = "tenant_admin";

    private final DatabaseSession session;
    private final IdentityRepository repository;
    private final IdentityService identity;

    public AcceptanceAccountInitializer(
            DatabaseSession session,
            IdentityRepository repository,
            IdentityService identity) {
        this.session = session;
        this.repository = repository;
        this.identity = identity;
    }

    @Transactional
    public BootstrapResult initialize(AccountRequest request) {
        FailureDiagnostics.enter(FailureDiagnostics.UNKNOWN);
        requireText(request.tenantCode(), "租户编码不能为空");
        requireText(request.tenantName(), "租户名称不能为空");
        requireText(request.loginName(), "登录用户名不能为空");
        if (request.password().length == 0) {
            throw new BootstrapRejectedException("密码不能为空");
        }
        FailureDiagnostics.enter(FailureDiagnostics.DATABASE_CONNECTION);
        DatabaseIdentity.requireAccepted(session.current());
        String tenantCode = request.tenantCode().trim();
        String tenantName = request.tenantName().trim();
        String loginName = request.loginName().trim();
        boolean tenantExists = repository.findTenantByCode(tenantCode).isPresent();
        boolean loginExists = repository.loginNameExists(loginName);
        if (tenantExists || loginExists) {
            FailureDiagnostics.enter(FailureDiagnostics.TRANSACTION);
            markRollbackOnly();
            return BootstrapResult.existing();
        }
        String rawPassword = new String(request.password());
        try {
            FailureDiagnostics.enter(FailureDiagnostics.TENANT_CREATION);
            TenantView tenant = identity.createTenant(tenantCode, tenantName);
            if (!tenantCode.equals(tenant.code()) || tenant.id() == null) {
                throw new BootstrapRejectedException("新建租户与输入不一致");
            }
            FailureDiagnostics.enter(FailureDiagnostics.USER_CREATION);
            TenantContext.set(tenant.id());
            UserView user = identity.createUser(loginName, rawPassword, tenantName);
            if (!loginName.equals(user.loginName()) || user.id() == null) {
                throw new BootstrapRejectedException("新建用户与输入不一致");
            }
            FailureDiagnostics.enter(FailureDiagnostics.ROLE_ASSIGNMENT);
            RoleView role = repository.findRoleByCode(ROLE)
                    .filter(found -> ROLE.equals(found.code()))
                    .orElseThrow(() -> new BootstrapRejectedException("租户中没有 tenant_admin 角色"));
            identity.assignRole(user.id(), role.id());
            List<RoleView> assigned = identity.listRoles(user.id());
            if (assigned.size() != 1 || !role.id().equals(assigned.get(0).id()) || !ROLE.equals(assigned.get(0).code())) {
                throw new BootstrapRejectedException("用户角色不是 tenant_admin");
            }
            TenantView current = identity.currentTenant();
            if (!tenant.id().equals(current.id()) || !tenantCode.equals(current.code())) {
                throw new BootstrapRejectedException("提交前租户上下文与新建租户不一致");
            }
            FailureDiagnostics.enter(FailureDiagnostics.TRANSACTION);
            return BootstrapResult.created(user.id(), tenantCode, loginName);
        } finally {
            TenantContext.clear();
        }
    }

    private static void requireText(String value, String message) {
        if (value == null || value.isBlank()) {
            throw new BootstrapRejectedException(message);
        }
    }

    private static void markRollbackOnly() {
        if (TransactionSynchronizationManager.isActualTransactionActive()) {
            TransactionAspectSupport.currentTransactionStatus().setRollbackOnly();
        }
    }
}
