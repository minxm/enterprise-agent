package com.example.enterprise.knowledge;

import com.example.enterprise.auth.AuthenticatedUser;
import com.example.enterprise.contract.ContractException;
import com.example.enterprise.contract.ContractRepository;
import com.example.enterprise.contract.ContractViews.ContractFileView;
import com.example.enterprise.file.StoredFileRepository;
import com.example.enterprise.identity.IdentityService;
import com.example.enterprise.identity.TenantContext;
import com.example.enterprise.knowledge.KnowledgeViews.LinkedFile;
import java.util.Set;
import java.util.UUID;
import org.springframework.context.annotation.Profile;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
@Profile({"dev", "prod"})
public class ContractKnowledgeLookup {

    private static final Set<String> KNOWLEDGE_TYPES = Set.of("pdf", "docx");

    private final ContractRepository contracts;
    private final StoredFileRepository files;
    private final IdentityService identity;

    public ContractKnowledgeLookup(ContractRepository contracts, StoredFileRepository files, IdentityService identity) {
        this.contracts = contracts;
        this.files = files;
        this.identity = identity;
    }

    @Transactional(readOnly = true)
    public LinkedFile load(AuthenticatedUser user, UUID contractId, UUID fileId) {
        UUID tenantId = TenantContext.require();
        if (user == null || !tenantId.equals(user.tenantId()) || contractId == null || fileId == null) {
            throw new ContractException(HttpStatus.FORBIDDEN, "租户上下文未建立");
        }
        contracts.applyTenant(tenantId);
        files.applyTenant(tenantId);
        if (!identity.hasPermission(user.userId(), "contract:read")) {
            throw new ContractException(HttpStatus.FORBIDDEN, "无权查询合同");
        }
        if (contracts.find(tenantId, contractId).isEmpty()) {
            throw new ContractException(HttpStatus.NOT_FOUND, "合同不存在");
        }
        ContractFileView link = contracts.listFiles(tenantId, contractId).stream()
                .filter(file -> fileId.equals(file.fileId()))
                .findFirst()
                .orElseThrow(() -> new ContractException(HttpStatus.NOT_FOUND, "文件不存在"));
        if (!"ready".equals(link.fileStatus())) {
            throw new ContractException(HttpStatus.NOT_FOUND, "文件不存在");
        }
        if (!KNOWLEDGE_TYPES.contains(link.extension())) {
            throw new ContractException(HttpStatus.BAD_REQUEST, "不支持的文件类型");
        }
        return new LinkedFile(
                tenantId, contractId, link.fileId(), link.filename(), link.extension(),
                link.checksumSha256(), link.fileStatus());
    }
}
