package com.example.enterprise.registration;

import com.example.enterprise.identity.TenantContext;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.http.MediaType;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.transaction.annotation.Transactional;

import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

@SpringBootTest
@ActiveProfiles("dev")
@AutoConfigureMockMvc
@Transactional
@EnabledIfEnvironmentVariable(named = "BUSINESS_APP_PASSWORD", matches = ".+")
class RegistrationIntegrationTest {

    private static final String PASSWORD = "Register-Strong-2026!";

    @Autowired
    private MockMvc mockMvc;

    @AfterEach
    void clearTenantContext() {
        TenantContext.clear();
    }

    @Test
    void publicRegistrationCreatesTenantAdminAndCanLogin() throws Exception {
        String response = mockMvc.perform(post("/api/auth/register")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {"enterpriseName":"注册验收企业","adminName":"Ada","loginName":"registration-admin","password":"%s"}
                                """.formatted(PASSWORD)))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.tenantCode").isString())
                .andExpect(jsonPath("$.data.loginName").value("registration-admin"))
                .andReturn().getResponse().getContentAsString();

        String tenantCode = com.jayway.jsonpath.JsonPath.read(response, "$.data.tenantCode");
        String login = "{\"tenantCode\":\"" + tenantCode + "\",\"username\":\"registration-admin\",\"password\":\"" + PASSWORD + "\"}";
        String loginResponse = mockMvc.perform(post("/api/auth/login")
                        .contentType(MediaType.APPLICATION_JSON).content(login))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.token").isString())
                .andReturn().getResponse().getContentAsString();
        String token = com.jayway.jsonpath.JsonPath.read(loginResponse, "$.data.token");
        String userId = com.jayway.jsonpath.JsonPath.read(loginResponse, "$.data.user.id");

        mockMvc.perform(get("/api/v1/identity/users/{userId}/roles", userId)
                        .header("Authorization", "Bearer " + token))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data[0].code").value("tenant_admin"));
        mockMvc.perform(get("/api/v1/identity/tenant").header("Authorization", "Bearer " + token))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.code").value(tenantCode));
    }

    @Test
    void registrationRejectsInvalidInputAndClientSuppliedAuthorizationFields() throws Exception {
        mockMvc.perform(post("/api/auth/register").contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {"enterpriseName":" ","adminName":"Ada","loginName":"valid-name","password":"Register-Strong-2026!"}
                                """))
                .andExpect(status().isBadRequest());

        mockMvc.perform(post("/api/auth/register").contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {"enterpriseName":"Acme","adminName":"Ada","loginName":"valid-name","password":"Register-Strong-2026!","tenant_id":"external","role_code":"tenant_admin"}
                                """))
                .andExpect(status().isBadRequest());
    }
}
