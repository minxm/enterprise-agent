package com.example.enterprise.bootstrap;

import java.io.Console;
import java.util.Arrays;

public final class AcceptanceAccountConsole {

    static final String DEFAULT_TENANT_CODE = "phase62accept";
    static final String DEFAULT_TENANT_NAME = "Phase 6.2 acceptance";
    static final String DEFAULT_LOGIN_NAME = "phase62accept";

    private AcceptanceAccountConsole() {
    }

    public interface LineReader {
        String readLine(String prompt);

        char[] readPassword(String prompt);
    }

    public static LineReader require(Console console) {
        if (console == null) {
            throw new BootstrapRejectedException("控制台不可用，已停止");
        }
        return new LineReader() {
            @Override
            public String readLine(String prompt) {
                return console.readLine(prompt);
            }

            @Override
            public char[] readPassword(String prompt) {
                return console.readPassword(prompt);
            }
        };
    }

    public static AccountRequest read(LineReader reader) {
        String tenantCode = readText(reader, "租户编码", DEFAULT_TENANT_CODE);
        String tenantName = readText(reader, "租户名称", DEFAULT_TENANT_NAME);
        String loginName = readText(reader, "登录用户名", DEFAULT_LOGIN_NAME);
        char[] password = reader.readPassword("密码: ");
        char[] repeated = reader.readPassword("再次输入密码: ");
        try {
            if (password == null || repeated == null) {
                throw new BootstrapRejectedException("控制台输入已关闭");
            }
            if (password.length == 0 || isBlank(password)) {
                throw new BootstrapRejectedException("密码不能为空");
            }
            if (!Arrays.equals(password, repeated)) {
                throw new BootstrapRejectedException("两次输入的密码不一致");
            }
            char[] copy = Arrays.copyOf(password, password.length);
            return new AccountRequest(tenantCode, tenantName, loginName, copy);
        } finally {
            if (password != null) {
                Arrays.fill(password, '\0');
            }
            if (repeated != null) {
                Arrays.fill(repeated, '\0');
            }
        }
    }

    private static String readText(LineReader reader, String label, String fallback) {
        String entered = reader.readLine(label + " [" + fallback + "]: ");
        if (entered == null) {
            throw new BootstrapRejectedException("控制台输入已关闭");
        }
        String value = entered.isBlank() ? fallback : entered.trim();
        if (value.isBlank()) {
            throw new BootstrapRejectedException(label + "不能为空");
        }
        return value;
    }

    private static boolean isBlank(char[] value) {
        for (char character : value) {
            if (!Character.isWhitespace(character)) {
                return false;
            }
        }
        return true;
    }
}
