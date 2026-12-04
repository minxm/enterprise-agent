package com.example.enterprise.internal.auth;

/**
 * The authorizer did not return issued, reused, or consumed.
 * Callers retry the original request id and the original claims.
 * A new request id must not be created while the outcome is unknown.
 */
public final class AuthorizationGrantException extends RuntimeException {

    private final String sqlState;

    public AuthorizationGrantException(String sqlState, Throwable cause) {
        super(message(sqlState), cause);
        this.sqlState = sqlState;
    }

    public String sqlState() {
        return sqlState;
    }

    private static String message(String sqlState) {
        if ("23505".equals(sqlState)) {
            return "authorization claims differ; the request was not issued again";
        }
        return "authorization outcome is unknown; retry the same request id and the same claims";
    }
}
