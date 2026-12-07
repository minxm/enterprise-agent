package com.example.enterprise.approval;

/**
 * Python answered, refused, or could not be reached. This is not an approval
 * decision failure. The caller decides how to present a decision that is
 * already stored.
 */
public class AgentResumeException extends RuntimeException {

    public AgentResumeException(String detail) {
        super(detail);
    }

    public String detail() {
        return getMessage();
    }
}
