package com.example.enterprise.member;

import com.example.enterprise.auth.AuthenticatedUser;
import com.example.enterprise.common.response.GlobalExceptionHandler;
import com.example.enterprise.identity.IdentityExceptionHandler;
import com.example.enterprise.member.MemberViews.MemberRoleView;
import com.example.enterprise.member.MemberViews.MemberView;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.http.MediaType;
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
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

class MemberControllerTest {

    private static final UUID TENANT_ID = UUID.fromString("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa");
    private static final UUID ADMIN_ID = UUID.fromString("cccccccc-cccc-4ccc-8ccc-cccccccccccc");
    private static final UUID EMPLOYEE_ID = UUID.fromString("dddddddd-dddd-4ddd-8ddd-dddddddddddd");

    private final MemberService members = mock(MemberService.class);
    private MockMvc mockMvc;

    @BeforeEach
    void setUp() {
        mockMvc = MockMvcBuilders.standaloneSetup(new MemberController(members))
                .setControllerAdvice(new IdentityExceptionHandler(), new GlobalExceptionHandler())
                .build();
    }

    @AfterEach
    void clearAuth() {
        SecurityContextHolder.clearContext();
    }

    @Test
    void unauthenticatedListReturnsUnauthorized() throws Exception {
        mockMvc.perform(get("/api/v1/members"))
                .andExpect(status().isUnauthorized())
                .andExpect(jsonPath("$.message").value("未认证"));
    }

    @Test
    void forgedTenantIdDoesNotChangeTheAuthenticatedTenant() throws Exception {
        authenticate();
        when(members.changeRole(any(), eq(EMPLOYEE_ID), any())).thenReturn(employeeView());

        var result = mockMvc.perform(post("/api/v1/members/{userId}/role", EMPLOYEE_ID)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"roleCode\":\"approver\",\"tenantId\":\"" + UUID.randomUUID() + "\"}")
                        .param("tenantId", UUID.randomUUID().toString()))
                .andReturn();
        int status = result.getResponse().getStatus();
        if (status == 400) {
            verify(members, never()).changeRole(any(), any(), any());
            return;
        }
        if (status != 200) {
            throw new AssertionError("unexpected status " + status);
        }
        verify(members).changeRole(
                org.mockito.ArgumentMatchers.argThat(user -> TENANT_ID.equals(user.tenantId()) && ADMIN_ID.equals(user.userId())),
                eq(EMPLOYEE_ID),
                any());
    }

    @Test
    void listDoesNotExposeSecrets() throws Exception {
        authenticate();
        when(members.list(any())).thenReturn(List.of(employeeView()));

        mockMvc.perform(get("/api/v1/members").param("tenantId", UUID.randomUUID().toString()))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data[0].loginName").value("clerk"))
                .andExpect(jsonPath("$.data[0].passwordHash").doesNotExist())
                .andExpect(jsonPath("$.data[0].tokenVersion").doesNotExist())
                .andExpect(jsonPath("$.data[0].token_version").doesNotExist());
    }

    private static void authenticate() {
        AuthenticatedUser user = new AuthenticatedUser(ADMIN_ID, TENANT_ID, "admin", 0);
        SecurityContextHolder.getContext().setAuthentication(
                UsernamePasswordAuthenticationToken.authenticated(user, null, List.of()));
    }

    private static MemberView employeeView() {
        return new MemberView(
                EMPLOYEE_ID,
                "clerk",
                "Clerk",
                "active",
                List.of(new MemberRoleView("approver", "审批人")),
                Instant.parse("2026-12-24T05:00:00Z"));
    }
}
