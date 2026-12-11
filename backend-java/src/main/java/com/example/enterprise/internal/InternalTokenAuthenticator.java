package com.example.enterprise.internal;

import com.example.enterprise.config.AgentServiceProperties;
import com.example.enterprise.integration.agent.AgentServiceException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Clock;
import java.time.DateTimeException;
import java.time.Duration;
import java.time.Instant;
import java.time.LocalDateTime;
import java.time.OffsetDateTime;
import org.springframework.http.HttpStatus;

/**
 * One comparison for every internal entrance. The previous token is inbound-only
 * and stops matching at its absolute UTC instant.
 */
public final class InternalTokenAuthenticator {

    private static final Duration MAX_PREVIOUS_AGE = Duration.ofHours(24);
    private static final int MAX_TOKEN_LENGTH = 256;

    private final String current;
    private final byte[] currentBytes;
    private final String previous;
    private final byte[] previousBytes;
    private final Instant previousUntil;
    private final Clock clock;

    private InternalTokenAuthenticator(String current, String previous, Instant previousUntil, Clock clock) {
        this.current = current;
        this.currentBytes = utf8(current);
        this.previous = previous;
        this.previousBytes = utf8(previous);
        this.previousUntil = previousUntil;
        this.clock = clock;
    }

    public static InternalTokenAuthenticator load(AgentServiceProperties properties, Clock clock, boolean production) {
        String current = raw(properties.getInternalToken());
        String previous = raw(properties.getInternalTokenPrevious());
        String untilText = raw(properties.getInternalTokenPreviousUntil());
        return load(current, previous, untilText, clock, production);
    }

    public static InternalTokenAuthenticator load(
            String current, String previous, String untilText, Clock clock, boolean production) {
        if (production && current.isEmpty()) {
            throw new IllegalStateException("AGENT_INTERNAL_TOKEN 不能为空");
        }
        String currentToken = tokenMaterial(current, "AGENT_INTERNAL_TOKEN", !production);
        String previousToken = tokenMaterial(previous, "AGENT_INTERNAL_TOKEN_PREVIOUS", true);
        Instant until = null;
        if (previousToken.isEmpty() && untilText.isEmpty()) {
            return new InternalTokenAuthenticator(currentToken, "", null, clock);
        }
        if (previousToken.isEmpty() || untilText.isEmpty()) {
            throw new IllegalStateException("AGENT_INTERNAL_TOKEN_PREVIOUS 必须同时配置截止时间");
        }
        if (currentToken.isEmpty()) {
            throw new IllegalStateException("AGENT_INTERNAL_TOKEN 不能为空");
        }
        if (currentToken.equals(previousToken)) {
            throw new IllegalStateException("AGENT_INTERNAL_TOKEN_PREVIOUS 不能与当前 Token 相同");
        }
        until = parseUntil(untilText);
        Instant now = clock.instant();
        if (!until.isAfter(now)) {
            throw new IllegalStateException("AGENT_INTERNAL_TOKEN_PREVIOUS_UNTIL 必须晚于当前时间");
        }
        if (Duration.between(now, until).compareTo(MAX_PREVIOUS_AGE) > 0) {
            throw new IllegalStateException("AGENT_INTERNAL_TOKEN_PREVIOUS_UNTIL 不能超过当前时间 24 小时");
        }
        return new InternalTokenAuthenticator(currentToken, previousToken, until, clock);
    }

    /**
     * Token placed on calls to the other process. The previous value is not read.
     */
    public static String outboundCurrent(AgentServiceProperties properties) {
        String token = raw(properties.getInternalToken());
        if (token.isEmpty() || !legalToken(token) || token.length() > MAX_TOKEN_LENGTH) {
            throw new AgentServiceException(HttpStatus.SERVICE_UNAVAILABLE, "Agent 服务认证未配置");
        }
        return token;
    }

    public String outboundToken() {
        if (current.isEmpty()) {
            throw new AgentServiceException(HttpStatus.SERVICE_UNAVAILABLE, "Agent 服务认证未配置");
        }
        return current;
    }

    public boolean accepts(String provided) {
        byte[] given = utf8(provided == null ? "" : provided);
        boolean currentMatch = constantEquals(currentBytes, given);
        boolean previousMatch = false;
        if (!previous.isEmpty() && previousUntil != null && clock.instant().isBefore(previousUntil)) {
            previousMatch = constantEquals(previousBytes, given);
        }
        return currentMatch || previousMatch;
    }

    private static String tokenMaterial(String value, String name, boolean allowEmpty) {
        if (value.isEmpty()) {
            if (allowEmpty) {
                return "";
            }
            throw new IllegalStateException(name + " 不能为空");
        }
        if (!legalToken(value)) {
            throw new IllegalStateException(name + " 格式不合法");
        }
        if (value.length() > MAX_TOKEN_LENGTH) {
            throw new IllegalStateException(name + " 过长");
        }
        return value;
    }

    private static boolean legalToken(String value) {
        if (!value.equals(value.trim())) {
            return false;
        }
        for (int index = 0; index < value.length(); index++) {
            char current = value.charAt(index);
            if (current == '\r' || current == '\n' || current < 32 || current == 127) {
                return false;
            }
        }
        return true;
    }

    static Instant parseUntil(String value) {
        if (value.isEmpty()
                || value.indexOf('\r') >= 0
                || value.indexOf('\n') >= 0
                || !value.equals(value.trim())
                || value.indexOf('T') < 0
                || value.length() > 64) {
            throw new IllegalStateException("AGENT_INTERNAL_TOKEN_PREVIOUS_UNTIL 格式不合法");
        }
        try {
            return OffsetDateTime.parse(value).toInstant();
        } catch (DateTimeException exception) {
            try {
                LocalDateTime.parse(value);
            } catch (DateTimeException ignored) {
                throw new IllegalStateException("AGENT_INTERNAL_TOKEN_PREVIOUS_UNTIL 格式不合法");
            }
            throw new IllegalStateException("AGENT_INTERNAL_TOKEN_PREVIOUS_UNTIL 必须带时区");
        }
    }

    private static boolean constantEquals(byte[] expected, byte[] given) {
        if (expected.length == 0) {
            return false;
        }
        if (expected.length != given.length) {
            MessageDigest.isEqual(expected, expected);
            return false;
        }
        return MessageDigest.isEqual(expected, given);
    }

    private static String raw(String value) {
        return value == null ? "" : value;
    }

    private static byte[] utf8(String value) {
        return value.getBytes(StandardCharsets.UTF_8);
    }
}
