package com.example.enterprise.auth;

import io.jsonwebtoken.Jwts;
import io.jsonwebtoken.security.Keys;
import org.junit.jupiter.api.Test;

import java.nio.charset.StandardCharsets;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.Date;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class JwtServiceTest {

    private static final String SECRET = "0123456789abcdef0123456789abcdef";
    private static final Clock CLOCK = Clock.fixed(Instant.parse("2026-11-10T08:00:00Z"), ZoneOffset.UTC);

    private final JwtService tokens = new JwtService(SECRET, "enterprise-agent", Duration.ofHours(2), CLOCK);

    @Test
    void validTokenCarriesUserAndTenant() {
        UUID userId = UUID.randomUUID();
        UUID tenantId = UUID.randomUUID();

        AuthenticatedUser parsed = tokens.parse(tokens.issue(userId, tenantId)).orElseThrow();

        assertEquals(userId, parsed.userId());
        assertEquals(tenantId, parsed.tenantId());
    }

    @Test
    void expiredTokenIsRejected() {
        String token = tokens.issue(
                UUID.randomUUID(),
                UUID.randomUUID(),
                CLOCK.instant().minus(Duration.ofHours(3)),
                CLOCK.instant().minus(Duration.ofHours(1)));

        assertTrue(tokens.parse(token).isEmpty());
    }

    @Test
    void wrongIssuerIsRejected() {
        JwtService other = new JwtService(SECRET, "other-issuer", Duration.ofHours(2), CLOCK);

        assertTrue(tokens.parse(other.issue(UUID.randomUUID(), UUID.randomUUID())).isEmpty());
    }

    @Test
    void wrongSignatureIsRejected() {
        JwtService other = new JwtService(
                "fedcba9876543210fedcba9876543210",
                "enterprise-agent",
                Duration.ofHours(2),
                CLOCK);

        assertTrue(tokens.parse(other.issue(UUID.randomUUID(), UUID.randomUUID())).isEmpty());
    }

    @Test
    void malformedTokenIsRejected() {
        assertTrue(tokens.parse("not-a-jwt").isEmpty());
        assertTrue(tokens.parse("a.b.c").isEmpty());
        assertTrue(tokens.parse("").isEmpty());
    }

    @Test
    void newTokenCarriesTheDatabaseVersion() {
        UUID userId = UUID.randomUUID();
        UUID tenantId = UUID.randomUUID();

        AuthenticatedUser parsed = tokens.parse(tokens.issue(userId, tenantId, 4)).orElseThrow();

        assertEquals(userId, parsed.userId());
        assertEquals(tenantId, parsed.tenantId());
        assertEquals(4, parsed.tokenVersion());
    }

    @Test
    void missingVersionClaimIsZero() {
        AuthenticatedUser parsed = tokens.parse(signed(null, false)).orElseThrow();

        assertEquals(0, parsed.tokenVersion());
    }

    @Test
    void longVersionInsideIntegerRangeIsAccepted() {
        assertEquals(7, tokens.parse(signed(7L, true)).orElseThrow().tokenVersion());
        assertEquals(Integer.MAX_VALUE, tokens.parse(signed(Integer.MAX_VALUE, true)).orElseThrow().tokenVersion());
    }

    @Test
    void malformedVersionClaimIsRejected() {
        assertTrue(tokens.parse(signed("1", true)).isEmpty());
        assertTrue(tokens.parse(signed(true, true)).isEmpty());
        assertTrue(tokens.parse(signed(-1, true)).isEmpty());
        assertTrue(tokens.parse(signed(1.5d, true)).isEmpty());
        assertTrue(tokens.parse(signed(2147483648L, true)).isEmpty());
        assertTrue(tokens.parse(signed(-1L, true)).isEmpty());
    }

    @Test
    void negativeVersionIsNotSigned() {
        assertThrows(IllegalArgumentException.class, () -> tokens.issue(UUID.randomUUID(), UUID.randomUUID(), -1));
    }

    private String signed(Object version, boolean includeVersion) {
        var builder = Jwts.builder()
                .subject(UUID.randomUUID().toString())
                .claim(JwtService.TENANT_CLAIM, UUID.randomUUID().toString())
                .issuer("enterprise-agent")
                .issuedAt(Date.from(CLOCK.instant()))
                .expiration(Date.from(CLOCK.instant().plus(Duration.ofHours(2))))
                .signWith(Keys.hmacShaKeyFor(SECRET.getBytes(StandardCharsets.UTF_8)));
        if (includeVersion) {
            builder.claim(JwtService.VERSION_CLAIM, version);
        }
        return builder.compact();
    }
}
