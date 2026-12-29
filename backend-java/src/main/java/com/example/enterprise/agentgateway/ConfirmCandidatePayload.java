package com.example.enterprise.agentgateway;

import com.fasterxml.jackson.annotation.JsonInclude;
import com.fasterxml.jackson.annotation.JsonProperty;

@JsonInclude(JsonInclude.Include.NON_NULL)
public record ConfirmCandidatePayload(
        @JsonProperty("expected_version") int expectedVersion,
        String content) {
}
