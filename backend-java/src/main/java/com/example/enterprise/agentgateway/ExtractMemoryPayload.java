package com.example.enterprise.agentgateway;

import com.fasterxml.jackson.annotation.JsonProperty;
import java.util.List;
import java.util.UUID;

public record ExtractMemoryPayload(
        String scope,
        @JsonProperty("conversation_id") UUID conversationId,
        List<ExtractTurn> messages) {
}
