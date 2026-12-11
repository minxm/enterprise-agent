package com.example.enterprise.bootstrap;

/**
 * 初始化在写入之前停止。消息不得包含口令或密码 Hash。
 */
public class BootstrapRejectedException extends RuntimeException {

    public BootstrapRejectedException(String message) {
        super(message);
    }
}
