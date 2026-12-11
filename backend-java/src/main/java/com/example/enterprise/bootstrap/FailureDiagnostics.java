package com.example.enterprise.bootstrap;

final class FailureDiagnostics {

    static final String CONSOLE_INPUT = "CONSOLE_INPUT";
    static final String DATABASE_CONNECTION = "DATABASE_CONNECTION";
    static final String TENANT_CREATION = "TENANT_CREATION";
    static final String USER_CREATION = "USER_CREATION";
    static final String ROLE_ASSIGNMENT = "ROLE_ASSIGNMENT";
    static final String TRANSACTION = "TRANSACTION";
    static final String UNKNOWN = "UNKNOWN";
    static final String OMITTED = "异常消息已省略";

    private static final ThreadLocal<String> STAGE = ThreadLocal.withInitial(() -> UNKNOWN);

    private FailureDiagnostics() {
    }

    static void reset() {
        STAGE.remove();
    }

    static void enter(String stage) {
        STAGE.set(stage);
    }

    static String stage() {
        String current = STAGE.get();
        return current == null || current.isBlank() ? UNKNOWN : current;
    }

    static String line(RuntimeException exception) {
        return "验收账号初始化未执行 stage=" + stage()
                + " exception=" + exception.getClass().getName()
                + " message=" + safeMessage(exception);
    }

    static String safeMessage(RuntimeException exception) {
        return OMITTED;
    }
}
