package com.example.enterprise.knowledge;

import com.example.enterprise.contract.ContractException;
import jakarta.servlet.http.HttpServletRequest;
import java.util.Set;
import org.springframework.http.HttpStatus;

final class KnowledgeRequestGuard {

    private static final Set<String> REJECTED = Set.of(
            "tenantId", "tenant_id", "objectKey", "object_key", "knowledgeStatus", "checksum");

    private KnowledgeRequestGuard() {
    }

    static void rejectClientIdentity(HttpServletRequest request) {
        if (request == null) {
            throw new ContractException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        for (String name : REJECTED) {
            if (request.getParameter(name) != null) {
                throw new ContractException(HttpStatus.BAD_REQUEST, "请求参数不合法");
            }
        }
    }
}
