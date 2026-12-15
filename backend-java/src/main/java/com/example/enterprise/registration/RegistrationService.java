package com.example.enterprise.registration;

import com.example.enterprise.identity.IdentityRepository;
import com.example.enterprise.identity.IdentityService;
import com.example.enterprise.identity.IdentityViews.RoleView;
import com.example.enterprise.identity.IdentityViews.TenantView;
import com.example.enterprise.identity.IdentityViews.UserView;
import com.example.enterprise.identity.TenantContext;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.List;
import java.util.UUID;

@Service
@Profile({"dev", "prod"})
public class RegistrationService {

    private static final String ADMIN_ROLE = "tenant_admin";

    private final IdentityService identity;
    private final IdentityRepository repository;

    public RegistrationService(IdentityService identity, IdentityRepository repository) {
        this.identity = identity;
        this.repository = repository;
    }

    @Transactional
    public RegistrationView register(RegistrationRequest request) {
        String tenantCode = "reg-" + UUID.randomUUID().toString().replace("-", "");
        try {
            TenantView tenant = identity.createTenant(tenantCode, request.enterpriseName().trim());
            TenantContext.set(tenant.id());
            UserView user = identity.createUser(
                    request.loginName().trim(), request.password(), request.adminName().trim());
            RoleView adminRole = repository.findRoleByCode(ADMIN_ROLE)
                    .filter(role -> ADMIN_ROLE.equals(role.code()))
                    .orElseThrow(() -> new IllegalStateException("tenant_admin role unavailable"));
            identity.assignRole(user.id(), adminRole.id());
            List<RoleView> roles = identity.listRoles(user.id());
            if (roles.size() != 1 || !adminRole.id().equals(roles.getFirst().id())) {
                throw new IllegalStateException("tenant_admin role assignment failed");
            }
            return new RegistrationView(tenant.code(), user.loginName());
        } finally {
            TenantContext.clear();
        }
    }
}
