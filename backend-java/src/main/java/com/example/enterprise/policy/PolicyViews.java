package com.example.enterprise.policy;

import java.time.Instant;
import java.util.UUID;

public final class PolicyViews {

    private PolicyViews() {
    }

    public record PolicyView(
            UUID id,
            String title,
            String status,
            UUID fileId,
            String filename,
            String mediaType,
            long byteSize,
            String extension,
            String checksumSha256,
            UUID createdBy,
            Instant createdAt,
            Instant updatedAt) {
    }
}
