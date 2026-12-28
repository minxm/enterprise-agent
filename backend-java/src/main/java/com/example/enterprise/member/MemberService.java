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
import org.springframework.context.annotation.Profile;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.List;
import java.util.Set;
import java.util.UUID;

@Service
@Profile({"dev", "prod"})
public class MemberService {

    static final String MANAGE = "tenant:manage";
    private static final Set<String> EMPLOYEE_ROLES = Set.of("contract_manager", "approver");
    private static final String ADMIN_ROLE = "tenant_admin";

    private final MemberRepository members;
    private final IdentityRepository identities;
    private final IdentityService identity;

    public MemberService(MemberRepository members, IdentityRepository identities, IdentityService identity) {
        this.members = members;
        this.identities = identities;
        this.identity = identity;
    }

    @Transactional
    public List<MemberView> list(AuthenticatedUser user) {
        openManagedTenant(user);
        return members.listMembers().stream().map(this::toView).toList();
    }

    @Transactional
    public MemberView get(AuthenticatedUser user, UUID userId) {
        openManagedTenant(user);
        return toView(requireMember(userId));
    }

    @Transactional
    public MemberView changeRole(AuthenticatedUser user, UUID userId, ChangeMemberRoleRequest request) {
        UUID tenantId = openManagedTenant(user);
        String roleCode = requireEmployeeRole(request == null ? null : request.roleCode());
        MemberRow target = requireMember(userId);
        List<MemberRoleView> roles = members.listRoles(target.id());
        rejectAdminTarget(roles, "不能调整管理员角色");
        UUID roleId = members.findRoleIdByCode(roleCode)
                .orElseThrow(() -> new IdentityException(HttpStatus.CONFLICT, "成员角色不可用"));
        if (alreadySingleEmployeeRole(roles, roleCode)) {
            return toView(target);
        }
        members.deleteEmployeeRoles(target.id());
        members.insertUserRole(target.id(), roleId, tenantId);
        return toView(requireMember(target.id()));
    }

    @Transactional
    public MemberView disable(AuthenticatedUser user, UUID userId) {
        UUID tenantId = openManagedTenant(user);
        if (user.userId().equals(userId)) {
            throw new IdentityException(HttpStatus.CONFLICT, "不能停用当前账号");
        }
        MemberRow target = requireMember(userId);
        List<MemberRoleView> roles = members.listRoles(target.id());
        rejectAdminTarget(roles, "不能停用管理员账号");
        if (members.countActiveTenantAdmins() <= 1 && hasRole(roles, ADMIN_ROLE)) {
            throw new IdentityException(HttpStatus.CONFLICT, "不能停用当前租户唯一的管理员账号");
        }
        if (!"active".equals(target.status())) {
            throw new IdentityException(HttpStatus.CONFLICT, "成员已停用");
        }
        if (!isOrdinaryEmployee(roles)) {
            throw new IdentityException(HttpStatus.CONFLICT, "只能停用普通员工");
        }
        if (members.disableMember(target.id(), tenantId) != 1) {
            MemberRow latest = members.findMember(target.id()).orElse(null);
            if (latest != null && !"active".equals(latest.status())) {
                throw new IdentityException(HttpStatus.CONFLICT, "成员已停用");
            }
            throw new IdentityException(HttpStatus.CONFLICT, "停用未能完成");
        }
        return toView(requireMember(target.id()));
    }

    private UUID openManagedTenant(AuthenticatedUser user) {
        if (user == null || user.userId() == null || user.tenantId() == null) {
            throw new IdentityException(HttpStatus.UNAUTHORIZED, "未认证");
        }
        UUID tenantId = TenantContext.require();
        if (!tenantId.equals(user.tenantId())) {
            throw new IdentityException(HttpStatus.FORBIDDEN, "无权管理成员");
        }
        identities.applyTenant(tenantId);
        if (!identity.hasPermission(user.userId(), MANAGE)) {
            throw new IdentityException(HttpStatus.FORBIDDEN, "无权管理成员");
        }
        return tenantId;
    }

    private MemberRow requireMember(UUID userId) {
        if (userId == null) {
            throw new IdentityException(HttpStatus.NOT_FOUND, "用户不存在");
        }
        return members.findMember(userId)
                .orElseThrow(() -> new IdentityException(HttpStatus.NOT_FOUND, "用户不存在"));
    }

    private MemberView toView(MemberRow row) {
        return new MemberView(
                row.id(),
                row.loginName(),
                row.displayName(),
                row.status(),
                members.listRoles(row.id()),
                row.createdAt());
    }

    private static String requireEmployeeRole(String roleCode) {
        if (roleCode == null || !EMPLOYEE_ROLES.contains(roleCode)) {
            throw new IdentityException(HttpStatus.BAD_REQUEST, "成员角色不合法");
        }
        return roleCode;
    }

    private static void rejectAdminTarget(List<MemberRoleView> roles, String message) {
        if (hasRole(roles, ADMIN_ROLE)) {
            throw new IdentityException(HttpStatus.CONFLICT, message);
        }
    }

    private static boolean alreadySingleEmployeeRole(List<MemberRoleView> roles, String roleCode) {
        return roles.size() == 1 && roleCode.equals(roles.getFirst().code());
    }

    private static boolean isOrdinaryEmployee(List<MemberRoleView> roles) {
        return !roles.isEmpty()
                && roles.stream().allMatch(role -> EMPLOYEE_ROLES.contains(role.code()));
    }

    private static boolean hasRole(List<MemberRoleView> roles, String code) {
        return roles.stream().anyMatch(role -> code.equals(role.code()));
    }
}
