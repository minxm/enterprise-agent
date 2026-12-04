package com.example.enterprise.integration.agent;

import com.fasterxml.jackson.annotation.JsonInclude;
import com.fasterxml.jackson.annotation.JsonProperty;
import java.time.Instant;
import java.util.UUID;

@JsonInclude(JsonInclude.Include.NON_NULL)
record MemoryCreatePayload(
        String scope,
        @JsonProperty("memory_type") String memoryType,
        String content,
        @JsonProperty("expires_at") Instant expiresAt,
        @JsonProperty("source_conversation_id") UUID sourceConversationId) {
}

@JsonInclude(JsonInclude.Include.NON_NULL)
record MemoryUpdatePayload(
        @JsonProperty("expected_version") int expectedVersion,
        String content,
        @JsonProperty("expires_at") Instant expiresAt) {
}

record MemoryVersionPayload(@JsonProperty("expected_version") int expectedVersion) {
}
