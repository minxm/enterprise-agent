package com.example.enterprise.agentgateway;

import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Pattern;
import java.util.UUID;

@JsonIgnoreProperties(ignoreUnknown = false)
public record ExtractMemoryRequest(
        @NotNull UUID conversationId,
        @NotNull @Pattern(regexp = "user|tenant") String scope) {
}
