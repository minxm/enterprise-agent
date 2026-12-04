package com.example.enterprise.approval;

import org.springframework.http.HttpStatus;

public class ApprovalException extends RuntimeException {

    private final HttpStatus status;

    public ApprovalException(HttpStatus status, String message) {
        super(message);
        this.status = status;
    }

    public HttpStatus status() {
        return status;
    }
}
