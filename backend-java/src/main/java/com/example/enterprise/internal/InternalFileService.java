package com.example.enterprise.internal;

import com.example.enterprise.contract.ContractRepository;
import com.example.enterprise.file.FileException;
import com.example.enterprise.file.ObjectStorage;
import com.example.enterprise.file.StoredFileRepository;
import com.example.enterprise.file.StoredFileRepository.StoredFileRow;
import com.example.enterprise.internal.KnowledgeFileTicketStore.FileGrant;
import java.io.IOException;
import java.io.InputStream;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;
import java.util.Set;
import java.util.UUID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.context.annotation.Profile;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
@Profile({"dev", "prod"})
public class InternalFileService {

    private static final Logger log = LoggerFactory.getLogger(InternalFileService.class);
    private static final Set<String> KNOWLEDGE_TYPES = Set.of("pdf", "docx");

    private final ContractRepository contracts;
    private final StoredFileRepository files;
    private final ObjectStorage storage;

    public InternalFileService(ContractRepository contracts, StoredFileRepository files, ObjectStorage storage) {
        this.contracts = contracts;
        this.files = files;
        this.storage = storage;
    }

    @Transactional(readOnly = true)
    public SharedFile read(FileGrant grant, UUID fileId) {
        if (grant == null || fileId == null || !fileId.equals(grant.fileId())) {
            throw new FileException(HttpStatus.NOT_FOUND, "文件不存在");
        }
        Located located = locate(grant);
        byte[] content = download(located.row());
        if (!sha256(content).equals(located.row().checksumSha256())
                || !located.row().checksumSha256().equals(grant.checksum())) {
            throw new FileException(HttpStatus.CONFLICT, "文件已变化");
        }
        return new SharedFile(
                grant.tenantId(),
                grant.fileId(),
                grant.contractId(),
                located.row().filename(),
                located.row().extension(),
                located.row().mediaType(),
                located.row().checksumSha256(),
                content);
    }

    private Located locate(FileGrant grant) {
        contracts.applyTenant(grant.tenantId());
        files.applyTenant(grant.tenantId());
        if (contracts.find(grant.tenantId(), grant.contractId()).isEmpty()) {
            throw new FileException(HttpStatus.NOT_FOUND, "文件不存在");
        }
        boolean linked = contracts.listFiles(grant.tenantId(), grant.contractId()).stream()
                .anyMatch(file -> grant.fileId().equals(file.fileId()));
        if (!linked) {
            throw new FileException(HttpStatus.NOT_FOUND, "文件不存在");
        }
        StoredFileRow row = files.find(grant.tenantId(), grant.fileId())
                .filter(file -> "ready".equals(file.status()))
                .filter(file -> KNOWLEDGE_TYPES.contains(file.extension()))
                .orElseThrow(() -> new FileException(HttpStatus.NOT_FOUND, "文件不存在"));
        return new Located(row);
    }

    private byte[] download(StoredFileRow row) {
        try (InputStream input = storage.download(row.bucketName(), row.objectKey())) {
            return input.readAllBytes();
        } catch (IOException exception) {
            throw new FileException(HttpStatus.BAD_GATEWAY, "文件读取失败");
        } catch (RuntimeException exception) {
            log.warn("Object download failed: {}", exception.getClass().getSimpleName());
            throw new FileException(HttpStatus.BAD_GATEWAY, "文件读取失败");
        }
    }

    private static String sha256(byte[] content) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(content));
        } catch (NoSuchAlgorithmException exception) {
            throw new IllegalStateException("SHA-256 不可用");
        }
    }

    public record SharedFile(
            UUID tenantId,
            UUID fileId,
            UUID contractId,
            String filename,
            String extension,
            String mediaType,
            String checksumSha256,
            byte[] content) {
    }

    private record Located(StoredFileRow row) {
    }
}
