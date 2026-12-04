package com.example.enterprise.knowledge;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

import com.example.enterprise.contract.ContractException;
import jakarta.servlet.http.HttpServletRequest;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpStatus;

class KnowledgeRequestGuardTest {

    @Test
    void clientCannotSubmitTenantObjectKeyOrKnowledgeStatus() {
        for (String name : new String[] {"tenantId", "tenant_id", "objectKey", "object_key", "knowledgeStatus", "checksum"}) {
            HttpServletRequest request = mock(HttpServletRequest.class);
            when(request.getParameter(name)).thenReturn("client-value");

            ContractException failure = assertThrows(
                    ContractException.class, () -> KnowledgeRequestGuard.rejectClientIdentity(request));

            assertEquals(HttpStatus.BAD_REQUEST, failure.status());
            assertEquals("请求参数不合法", failure.getMessage());
        }
    }

    @Test
    void ordinaryRequestIsLeftToTheAuthenticatedService() {
        HttpServletRequest request = mock(HttpServletRequest.class);

        KnowledgeRequestGuard.rejectClientIdentity(request);
    }
}
