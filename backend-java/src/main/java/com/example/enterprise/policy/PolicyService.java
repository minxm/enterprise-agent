package com.example.enterprise.policy;

import com.example.enterprise.auth.AuthenticatedUser;
import com.example.enterprise.file.FileException;
import com.example.enterprise.file.FileViews.PendingDownload;
import com.example.enterprise.file.FileViews.FileView;
import com.example.enterprise.file.StoredFileService;
import com.example.enterprise.identity.IdentityException;
import com.example.enterprise.identity.IdentityRepository;
import com.example.enterprise.identity.IdentityService;
import com.example.enterprise.identity.TenantContext;
import com.example.enterprise.policy.PolicyRepository.PolicyRow;
import com.example.enterprise.policy.PolicyViews.PolicyView;
import java.io.OutputStream;
import java.util.List;
import java.util.UUID;
import org.springframework.context.annotation.Profile;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
@Profile({"dev", "prod"})
public class PolicyService {

    static final String MANAGE = "policy:manage";

    private final PolicyRepository policies;
    private final IdentityRepository identities;
    private final IdentityService identity;
    private final StoredFileService files;

    public PolicyService(
            PolicyRepository policies,
            IdentityRepository identities,
            IdentityService identity,
            StoredFileService files) {
        this.policies = policies;
        this.identities = identities;
        this.identity = identity;
        this.files = files;
    }

    @Transactional
    public List<PolicyView> list(AuthenticatedUser user) {
        openManagedTenant(user);
        return policies.list();
    }

    @Transactional
    public PolicyView get(AuthenticatedUser user, UUID policyId) {
        openManagedTenant(user);
        return require(policyId);
    }

    @Transactional
    public PolicyView create(AuthenticatedUser user, String title, String originalName, byte[] content) {
        UUID tenantId = openManagedTenant(user);
        String cleaned = requireTitle(title);
        FileView uploaded = files.upload(user, originalName, content);
        UUID policyId = UUID.randomUUID();
        try {
            policies.insert(new PolicyRow(
                    policyId, tenantId, cleaned, uploaded.id(), "active", user.userId(), user.userId()));
        } catch (RuntimeException exception) {
            discardUpload(uploaded.id());
            throw new IdentityException(HttpStatus.INTERNAL_SERVER_ERROR, "条款保存失败");
        }
        return require(policyId);
    }

    @Transactional
    public PolicyView disable(AuthenticatedUser user, UUID policyId) {
        openManagedTenant(user);
        PolicyView current = require(policyId);
        if ("disabled".equals(current.status())) {
            return current;
        }
        if (!policies.disable(policyId, user.userId())) {
            throw new IdentityException(HttpStatus.CONFLICT, "停用未能完成");
        }
        return require(policyId);
    }

    @Transactional
    public PendingDownload download(AuthenticatedUser user, UUID policyId) {
        openManagedTenant(user);
        PolicyView current = require(policyId);
        try {
            return files.openPolicyFile(current.fileId());
        } catch (FileException exception) {
            throw new IdentityException(exception.status(), exception.getMessage());
        }
    }

    public void write(PendingDownload pending, OutputStream output) {
        try {
            files.write(pending, output);
        } catch (FileException exception) {
            throw new IdentityException(exception.status(), exception.getMessage());
        }
    }

    private UUID openManagedTenant(AuthenticatedUser user) {
        if (user == null || user.userId() == null || user.tenantId() == null) {
            throw new IdentityException(HttpStatus.UNAUTHORIZED, "未认证");
        }
        UUID tenantId = TenantContext.require();
        if (!tenantId.equals(user.tenantId())) {
            throw new IdentityException(HttpStatus.FORBIDDEN, "无权管理条款库");
        }
        identities.applyTenant(tenantId);
        policies.applyTenant(tenantId);
        if (!identity.hasPermission(user.userId(), MANAGE)) {
            throw new IdentityException(HttpStatus.FORBIDDEN, "无权管理条款库");
        }
        return tenantId;
    }

    private PolicyView require(UUID policyId) {
        if (policyId == null) {
            throw new IdentityException(HttpStatus.NOT_FOUND, "条款不存在");
        }
        return policies.find(policyId)
                .orElseThrow(() -> new IdentityException(HttpStatus.NOT_FOUND, "条款不存在"));
    }

    private void discardUpload(UUID fileId) {
        try {
            files.delete(fileId);
        } catch (RuntimeException ignored) {
            // The metadata insert already failed. A leftover file stays tenant-scoped.
        }
    }

    static String requireTitle(String title) {
        if (title == null) {
            throw new IdentityException(HttpStatus.BAD_REQUEST, "条款标题不能为空");
        }
        String cleaned = title.trim();
        if (cleaned.isEmpty() || cleaned.length() > 200) {
            throw new IdentityException(HttpStatus.BAD_REQUEST, "条款标题不合法");
        }
        return cleaned;
    }
}
