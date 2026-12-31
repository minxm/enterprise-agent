package com.example.enterprise.policy;

import com.example.enterprise.auth.AuthenticatedUser;
import com.example.enterprise.common.response.GlobalExceptionHandler;
import com.example.enterprise.identity.IdentityExceptionHandler;
import com.example.enterprise.policy.PolicyViews.PolicyView;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.http.MediaType;
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.time.Instant;
import java.util.List;
import java.util.UUID;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.multipart;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

class PolicyControllerTest {

    private static final UUID TENANT_ID = UUID.fromString("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa");
    private static final UUID ADMIN_ID = UUID.fromString("cccccccc-cccc-4ccc-8ccc-cccccccccccc");
    private static final UUID POLICY_ID = UUID.fromString("eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee");
    private static final UUID FILE_ID = UUID.fromString("ffffffff-ffff-4fff-8fff-ffffffffffff");

    private final PolicyService policies = mock(PolicyService.class);
    private MockMvc mockMvc;

    @BeforeEach
    void setUp() {
        mockMvc = MockMvcBuilders.standaloneSetup(new PolicyController(policies))
                .setControllerAdvice(new IdentityExceptionHandler(), new GlobalExceptionHandler())
                .build();
    }

    @AfterEach
    void clearAuth() {
        SecurityContextHolder.clearContext();
    }

    @Test
    void unauthenticatedListReturnsUnauthorized() throws Exception {
        mockMvc.perform(get("/api/v1/policies"))
                .andExpect(status().isUnauthorized())
                .andExpect(jsonPath("$.message").value("未认证"));
    }

    @Test
    void authenticatedListReturnsPolicies() throws Exception {
        authenticate();
        when(policies.list(any())).thenReturn(List.of(policy()));

        mockMvc.perform(get("/api/v1/policies"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data[0].title").value("账期制度"));
    }

    @Test
    void createAcceptsTitleAndFile() throws Exception {
        authenticate();
        when(policies.create(any(), eq("账期制度"), eq("policy.txt"), any())).thenReturn(policy());
        MockMultipartFile file = new MockMultipartFile(
                "file", "policy.txt", MediaType.TEXT_PLAIN_VALUE, "条款正文".getBytes());

        mockMvc.perform(multipart("/api/v1/policies").file(file).param("title", "账期制度"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.id").value(POLICY_ID.toString()));
    }

    @Test
    void disableReturnsUpdatedPolicy() throws Exception {
        authenticate();
        when(policies.disable(any(), eq(POLICY_ID))).thenReturn(policy("disabled"));

        mockMvc.perform(post("/api/v1/policies/{policyId}/disable", POLICY_ID))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.status").value("disabled"));
    }

    private static void authenticate() {
        AuthenticatedUser user = new AuthenticatedUser(ADMIN_ID, TENANT_ID, "owner");
        SecurityContextHolder.getContext().setAuthentication(
                new UsernamePasswordAuthenticationToken(user, null, List.of()));
    }

    private static PolicyView policy() {
        return policy("active");
    }

    private static PolicyView policy(String status) {
        Instant created = Instant.parse("2026-12-29T08:00:00Z");
        return new PolicyView(
                POLICY_ID, "账期制度", status, FILE_ID, "policy.txt", "text/plain",
                12, "txt", "a".repeat(64), ADMIN_ID, created, created);
    }
}
