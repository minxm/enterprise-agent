package com.example.enterprise.approval;

import com.example.enterprise.approval.ApprovalViews.ApprovalView;
import com.example.enterprise.common.request.RequestIds;
import com.example.enterprise.common.response.ApiResponse;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;

@RestControllerAdvice
@Order(Ordered.HIGHEST_PRECEDENCE)
public class ApprovalExceptionHandler {

    private static final Logger log = LoggerFactory.getLogger(ApprovalExceptionHandler.class);

    @ExceptionHandler(ApprovalException.class)
    public ResponseEntity<ApiResponse<Void>> handle(ApprovalException exception) {
        log.warn("Approval request rejected: {}", exception.getMessage());
        return ResponseEntity.status(exception.status())
                .body(ApiResponse.failure(exception.status().value(), exception.getMessage()));
    }

    @ExceptionHandler(SavedDecisionResumeException.class)
    public ResponseEntity<ApiResponse<ApprovalView>> savedDecision(SavedDecisionResumeException exception) {
        log.warn("Approval saved but workflow resume failed");
        ApiResponse<ApprovalView> body = new ApiResponse<>(
                HttpStatus.BAD_GATEWAY.value(),
                exception.getMessage(),
                exception.view(),
                RequestIds.current().orElse(null));
        return ResponseEntity.status(HttpStatus.BAD_GATEWAY).body(body);
    }
}
