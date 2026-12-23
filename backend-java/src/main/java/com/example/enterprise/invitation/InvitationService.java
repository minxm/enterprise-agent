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
import com.example.enterprise.invitation.InvitationViews.InvitationListItem;
import com.example.enterprise.invitation.InvitationViews.InvitationPreview;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.context.annotation.Profile;
import org.springframework.http.HttpStatus;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import java.util.regex.Pattern;

/**
 * Invitation acceptance claims the row, then creates the user, then assigns the stored role.
 * Those writes share this transaction. A later failure rolls the claim back.
 * Accept clears any caller authentication so {@link IdentityService#createUser} uses the invitation tenant.
 */
@Service
@Profile({"dev", "prod"})
public class InvitationService {

    static final Duration VALID_FOR = Duration.ofDays(7);
    static final String MANAGE = "tenant:manage";
    private static final Set<String> ROLES = Set.of("contract_manager", "approver");
    private static final Pattern LOGIN = Pattern.compile("^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$");
    private static final Pattern PASSWORD = Pattern.compile("^(?=.*[a-z])(?=.*[A-Z])(?=.*\\d)(?=.*[^A-Za-z0-9])[!-~]+$");
    private static final String INVALID = "邀请无效";

    private final InvitationRepository invitations;
    private final IdentityRepository identities;
    private final IdentityService identity;
    private final Clock clock;

    @Autowired
    public InvitationService(InvitationRepository invitations, IdentityRepository identities, IdentityService identity) {
        this(invitations, identities, identity, Clock.systemUTC());
    }

    InvitationService(InvitationRepository invitations, IdentityRepository identities, IdentityService identity, Clock clock) {
        this.invitations = invitations;
        this.identities = identities;
        this.identity = identity;
        this.clock = clock;
    }

    @Transactional
    public InvitationCreated create(AuthenticatedUser user, CreateInvitationRequest request) {
        UUID tenantId = openManagedTenant(user);
        String loginName = requireLogin(request.loginName());
        String roleCode = requireRole(request.roleCode());
        if (identities.loginNameExists(loginName)) {
            throw new IdentityException(HttpStatus.CONFLICT, "同一租户内登录名已存在");
        }
        invitations.expireStale(loginName);
        if (invitations.countOpenPending(loginName) > 0) {
            throw new IdentityException(HttpStatus.CONFLICT, "该登录名已有未过期的邀请");
        }
        String token = InvitationTokens.randomToken();
        String tokenHash = InvitationTokens.sha256(token);
        UUID id = UUID.randomUUID();
        Instant createdAt = clock.instant();
        Instant expiresAt = createdAt.plus(VALID_FOR);
        invitations.insert(id, tenantId, loginName, roleCode, tokenHash, user.userId(), expiresAt);
        invitations.insertAudit(id, tenantId, user.userId(), "invitation.create", loginName, roleCode);
        TenantView tenant = identities.findTenant(tenantId)
                .orElseThrow(() -> new IdentityException(HttpStatus.NOT_FOUND, "租户不存在"));
        return new InvitationCreated(
                id,
                loginName,
                roleCode,
                "pending",
                expiresAt,
                createdAt,
                InvitationTokens.invitePath(tenant.code(), token));
    }

    @Transactional
    public List<InvitationListItem> list(AuthenticatedUser user) {
        openManagedTenant(user);
        return invitations.list().stream().map(row -> new InvitationListItem(
                row.id(),
                row.loginName(),
                row.roleCode(),
                displayStatus(row),
                row.expiresAt(),
                row.usedAt(),
                row.revokedAt(),
                row.createdAt())).toList();
    }

    @Transactional
    public void revoke(AuthenticatedUser user, UUID invitationId) {
        UUID tenantId = openManagedTenant(user);
        InvitationRow row = invitations.findById(invitationId)
                .orElseThrow(() -> new IdentityException(HttpStatus.NOT_FOUND, "邀请不存在"));
        if (!tenantId.equals(row.tenantId())) {
            throw new IdentityException(HttpStatus.NOT_FOUND, "邀请不存在");
        }
        rejectClosed(row);
        if (invitations.revoke(invitationId) != 1) {
            throw rejection(reload(invitationId));
        }
        invitations.insertAudit(invitationId, tenantId, user.userId(), "invitation.revoke", row.loginName(), row.roleCode());
    }

    @Transactional
    public InvitationPreview preview(PreviewInvitationRequest request) {
        Resolved resolved = resolve(request.tenantCode(), request.token());
        return new InvitationPreview(
                resolved.tenant().name(),
                resolved.row().loginName(),
                roleName(resolved.row().roleCode()),
                resolved.row().expiresAt());
    }

    @Transactional
    public InvitationAccepted accept(AcceptInvitationRequest request) {
        requireAcceptPassword(request.password());
        requireDisplayName(request.displayName());
        Resolved resolved = resolve(request.tenantCode(), request.token());
        InvitationRow row = resolved.row();
        if (request.loginName() != null && !request.loginName().isBlank() && !row.loginName().equals(request.loginName().trim())) {
            throw new IdentityException(HttpStatus.BAD_REQUEST, "邀请对象不一致");
        }
        if (invitations.claim(row.id()) != 1) {
            throw rejection(reload(row.id()));
        }
        Authentication previous = SecurityContextHolder.getContext().getAuthentication();
        try {
            SecurityContextHolder.clearContext();
            TenantContext.set(resolved.tenant().id());
            UserView created = identity.createUser(row.loginName(), request.password(), request.displayName().trim());
            RoleView role = identities.findRoleByCode(row.roleCode())
                    .filter(candidate -> row.roleCode().equals(candidate.code()) && ROLES.contains(candidate.code()))
                    .orElseThrow(() -> new IdentityException(HttpStatus.CONFLICT, "邀请角色不可用"));
            identity.assignRole(created.id(), role.id());
            if (invitations.bindAcceptedUser(row.id(), created.id()) != 1) {
                throw new IdentityException(HttpStatus.CONFLICT, "邀请已使用");
            }
            invitations.insertAudit(
                    row.id(), resolved.tenant().id(), created.id(), "invitation.accept", row.loginName(), row.roleCode());
            return new InvitationAccepted(resolved.tenant().code(), created.loginName());
        } finally {
            TenantContext.clear();
            SecurityContextHolder.getContext().setAuthentication(previous);
        }
    }

    private UUID openManagedTenant(AuthenticatedUser user) {
        if (user == null || user.userId() == null || user.tenantId() == null) {
            throw new IdentityException(HttpStatus.UNAUTHORIZED, "未认证");
        }
        UUID tenantId = TenantContext.require();
        if (!tenantId.equals(user.tenantId())) {
            throw new IdentityException(HttpStatus.FORBIDDEN, "无权管理邀请");
        }
        identities.applyTenant(tenantId);
        if (!identity.hasPermission(user.userId(), MANAGE)) {
            throw new IdentityException(HttpStatus.FORBIDDEN, "无权管理邀请");
        }
        return tenantId;
    }

    private Resolved resolve(String tenantCode, String token) {
        if (tenantCode == null || tenantCode.isBlank() || !usableToken(token)) {
            throw new IdentityException(HttpStatus.BAD_REQUEST, INVALID);
        }
        TenantView tenant = identities.findTenantByCode(tenantCode.trim())
                .filter(candidate -> "active".equals(candidate.status()))
                .orElseThrow(() -> new IdentityException(HttpStatus.BAD_REQUEST, INVALID));
        identities.applyTenant(tenant.id());
        InvitationRow row = invitations.findByTokenHash(InvitationTokens.sha256(token))
                .filter(candidate -> tenant.id().equals(candidate.tenantId()))
                .orElseThrow(() -> new IdentityException(HttpStatus.BAD_REQUEST, INVALID));
        rejectClosed(row);
        return new Resolved(tenant, row);
    }

    private void rejectClosed(InvitationRow row) {
        if (!"pending".equals(row.status()) || row.usedAt() != null || row.revokedAt() != null || !row.expiresAt().isAfter(clock.instant())) {
            throw rejection(row);
        }
        requireRole(row.roleCode());
    }

    private IdentityException rejection(InvitationRow row) {
        if (row == null) {
            return new IdentityException(HttpStatus.CONFLICT, "邀请已使用");
        }
        if ("revoked".equals(row.status()) || row.revokedAt() != null) {
            return new IdentityException(HttpStatus.CONFLICT, "邀请已撤销");
        }
        if ("accepted".equals(row.status()) || row.usedAt() != null) {
            return new IdentityException(HttpStatus.CONFLICT, "邀请已使用");
        }
        if ("expired".equals(row.status()) || "pending".equals(row.status())
                || row.expiresAt() == null || !row.expiresAt().isAfter(clock.instant())) {
            return new IdentityException(HttpStatus.CONFLICT, "邀请已过期");
        }
        return new IdentityException(HttpStatus.CONFLICT, "邀请已使用");
    }

    private InvitationRow reload(UUID id) {
        return invitations.findById(id).orElse(null);
    }

    private String displayStatus(InvitationRow row) {
        if ("pending".equals(row.status()) && (row.expiresAt() == null || !row.expiresAt().isAfter(clock.instant()))) {
            return "expired";
        }
        return row.status();
    }

    private String roleName(String roleCode) {
        return identities.findRoleByCode(roleCode).map(RoleView::name).orElse(roleCode);
    }

    private static String requireLogin(String loginName) {
        if (loginName == null || !LOGIN.matcher(loginName).matches()) {
            throw new IdentityException(HttpStatus.BAD_REQUEST, "登录账号不合法");
        }
        return loginName;
    }

    private static String requireRole(String roleCode) {
        if (roleCode == null || !ROLES.contains(roleCode)) {
            throw new IdentityException(HttpStatus.BAD_REQUEST, "邀请角色不合法");
        }
        return roleCode;
    }

    private static void requireDisplayName(String displayName) {
        if (displayName == null || displayName.isBlank()) {
            throw new IdentityException(HttpStatus.BAD_REQUEST, "姓名不能为空");
        }
        if (displayName.trim().length() > 80) {
            throw new IdentityException(HttpStatus.BAD_REQUEST, "姓名不能超过 80 个字符");
        }
    }

    private static void requireAcceptPassword(String password) {
        if (password == null || password.length() < 12 || password.length() > 72 || !PASSWORD.matcher(password).matches()) {
            throw new IdentityException(HttpStatus.BAD_REQUEST, "密码不合法");
        }
    }

    private static boolean usableToken(String token) {
        return token != null && token.length() == 43 && token.chars().allMatch(InvitationService::urlTokenChar);
    }

    private static boolean urlTokenChar(int value) {
        return (value >= 'A' && value <= 'Z')
                || (value >= 'a' && value <= 'z')
                || (value >= '0' && value <= '9')
                || value == '-'
                || value == '_';
    }

    private record Resolved(TenantView tenant, InvitationRow row) {
    }
}
