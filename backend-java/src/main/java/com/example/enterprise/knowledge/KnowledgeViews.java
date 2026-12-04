package com.example.enterprise.knowledge;

import java.util.UUID;

public final class KnowledgeViews {

    private KnowledgeViews() {
    }

    public record LinkedFile(
            UUID tenantId,
            UUID contractId,
            UUID fileId,
            String filename,
            String extension,
            String checksumSha256,
            String storageStatus) {
    }

    public record KnowledgeView(
            UUID fileId,
            UUID contractId,
            String storageStatus,
            String knowledgeStatus,
            String stage,
            String error,
            UUID documentId,
            int attempt) {
    }
}
