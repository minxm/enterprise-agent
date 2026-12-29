package com.example.enterprise.internal;

import com.example.enterprise.internal.ActorTicketStore.TicketCommands;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.security.SecureRandom;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.Base64;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.dao.DataAccessException;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.stereotype.Component;

/**
 * One-time grant for a memory operation.
 *
 * The ticket is a random value. Redis stores only its SHA-256 and the identity
 * Java already verified. The key prefix is separate from Knowledge QA tickets.
 * The embedded expiry and the Redis TTL are the same duration. GETDEL removes
 * the key before the expiry check, so a consumed ticket is never restored.
 */
@Component
public class MemoryTicketStore {

    public static final String ACTION_CREATE_USER = "memory_create_user";
    public static final String ACTION_CREATE_TENANT = "memory_create_tenant";
    public static final String ACTION_CANDIDATE_CREATE_USER = "memory_candidate_create_user";
    public static final String ACTION_CANDIDATE_CREATE_TENANT = "memory_candidate_create_tenant";
    public static final String ACTION_CONFIRM_USER = "memory_confirm_user";
    public static final String ACTION_CONFIRM_TENANT = "memory_confirm_tenant";
    public static final String ACTION_LIST_USER = "memory_list_user";
    public static final String ACTION_LIST_TENANT = "memory_list_tenant";
    public static final String ACTION_LIST_VISIBLE = "memory_list_visible";
    public static final String ACTION_GET = "memory_get";
    public static final String ACTION_UPDATE = "memory_update";
    public static final String ACTION_ARCHIVE = "memory_archive";
    public static final String ACTION_DELETE = "memory_delete";
    public static final Duration TTL = Duration.ofSeconds(180);
    static final String KEY_PREFIX = "memory-ticket:v1:";
    static final String BOUND_PREFIX = "memory-ticket:v2:";
    static final String ISSUER_PREFIX = "memory-grant-secret:v1:";
    static final Duration ISSUER_TTL = Duration.ofMinutes(15);

    private static final Set<String> ACTIONS = Set.of(
            ACTION_CREATE_USER,
            ACTION_CREATE_TENANT,
            ACTION_CANDIDATE_CREATE_USER,
            ACTION_CANDIDATE_CREATE_TENANT,
            ACTION_CONFIRM_USER,
            ACTION_CONFIRM_TENANT,
            ACTION_LIST_USER,
            ACTION_LIST_TENANT,
            ACTION_LIST_VISIBLE,
            ACTION_GET,
            ACTION_UPDATE,
            ACTION_ARCHIVE,
            ACTION_DELETE);
    private static final int ISSUE_ATTEMPTS = 3;
    private static final SecureRandom RANDOM = new SecureRandom();
    private static final Logger log = LoggerFactory.getLogger(MemoryTicketStore.class);

    public record BoundClaim(
            Claim claim,
            String requestId,
            UUID grantId,
            String callerProof) {
    }

    public record BoundRedeem(Kind kind, BoundClaim value) {
        public enum Kind { MISSING, REJECTED, READY }

        public static BoundRedeem missing() {
            return new BoundRedeem(Kind.MISSING, null);
        }

        public static BoundRedeem rejected() {
            return new BoundRedeem(Kind.REJECTED, null);
        }

        public static BoundRedeem ready(BoundClaim value) {
            return new BoundRedeem(Kind.READY, value);
        }
    }

    public record Claim(
            UUID tenantId,
            UUID actorId,
            String action,
            String scope,
            boolean allowTenantRead,
            boolean allowTenantWrite,
            UUID memoryId,
            Integer expectedVersion,
            Instant expiresAt) {
    }

    private final TicketCommands commands;
    private final Duration ttl;
    private final String keyPrefix;
    private final Clock clock;

    @Autowired
    public MemoryTicketStore(ObjectProvider<StringRedisTemplate> redis) {
        this(commandsFor(redis), TTL, KEY_PREFIX, Clock.systemUTC());
    }

    MemoryTicketStore(TicketCommands commands, Duration ttl, String keyPrefix, Clock clock) {
        if (ttl == null || ttl.isZero() || ttl.isNegative()) {
            throw new IllegalArgumentException("ticket ttl must be positive");
        }
        if (keyPrefix == null || keyPrefix.isBlank()) {
            throw new IllegalArgumentException("ticket key prefix is required");
        }
        this.commands = commands;
        this.ttl = ttl;
        this.keyPrefix = keyPrefix;
        this.clock = clock == null ? Clock.systemUTC() : clock;
    }

    public String issue(
            UUID tenantId,
            UUID actorId,
            String action,
            String scope,
            boolean allowTenantRead,
            boolean allowTenantWrite,
            UUID memoryId,
            Integer expectedVersion) {
        requireClaim(tenantId, actorId, action, scope, allowTenantRead, allowTenantWrite, memoryId, expectedVersion);
        TicketCommands store = ready();
        Instant expiresAt = clock.instant().plus(ttl);
        String value = encode(
                tenantId, actorId, action, scope, allowTenantRead, allowTenantWrite, memoryId, expectedVersion, expiresAt);
        for (int attempt = 0; attempt < ISSUE_ATTEMPTS; attempt++) {
            String ticket = newTicket();
            try {
                if (store.setIfAbsent(storageKey(ticket), value, ttl)) {
                    return ticket;
                }
            } catch (DataAccessException exception) {
                throw unavailable(exception);
            }
        }
        throw unavailable("set-nx-rejected");
    }

    public Optional<String> storedProof(String requestId) {
        if (requestId == null || requestId.isBlank()) {
            return Optional.empty();
        }
        String stored;
        try {
            stored = ready().get(issuerKey(requestId));
        } catch (DataAccessException exception) {
            throw unavailable(exception);
        }
        return proofFromRecord(stored);
    }

    public String bind(Claim claim, String requestId, UUID grantId, String callerProof) {
        requireClaim(
                claim.tenantId(), claim.actorId(), claim.action(), claim.scope(),
                claim.allowTenantRead(), claim.allowTenantWrite(), claim.memoryId(), claim.expectedVersion());
        if (requestId == null || requestId.isBlank() || grantId == null || !validProof(callerProof)) {
            throw new IllegalArgumentException("memory ticket binding is incomplete");
        }
        TicketCommands store = ready();
        String digest = digest(claim, grantId);
        String record = "v1|" + grantId + "|" + callerProof + "|" + digest;
        try {
            store.set(issuerKey(requestId), record, ISSUER_TTL);
        } catch (DataAccessException exception) {
            throw unavailable(exception);
        }
        Instant ticketExpiresAt = ticketExpiry(claim.expiresAt());
        Duration ticketTtl = Duration.between(clock.instant(), ticketExpiresAt);
        String body = encodeBound(claim, requestId, grantId, digest, ticketExpiresAt);
        for (int attempt = 0; attempt < ISSUE_ATTEMPTS; attempt++) {
            String ticket = newTicket();
            try {
                if (store.setIfAbsent(boundKey(ticket), body, ticketTtl)) {
                    return ticket;
                }
            } catch (DataAccessException exception) {
                throw unavailable(exception);
            }
        }
        throw unavailable("set-nx-rejected");
    }

    public BoundRedeem redeemBound(String ticket) {
        if (ticket == null || ticket.isBlank()) {
            return BoundRedeem.missing();
        }
        String stored;
        try {
            stored = ready().getAndDelete(boundKey(ticket));
        } catch (DataAccessException exception) {
            throw unavailable(exception);
        }
        if (stored == null) {
            return BoundRedeem.missing();
        }
        ParsedBound parsed = parseBound(stored, clock.instant());
        if (parsed == null) {
            return BoundRedeem.rejected();
        }
        String record;
        try {
            record = ready().get(issuerKey(parsed.requestId()));
        } catch (DataAccessException exception) {
            throw unavailable(exception);
        }
        Optional<String> proof = proofFromRecord(record);
        String actual = digest(parsed.claim(), parsed.grantId());
        if (proof.isEmpty() || !actual.equals(parsed.digest())
                || !record.equals("v1|" + parsed.grantId() + "|" + proof.get() + "|" + actual)) {
            return BoundRedeem.rejected();
        }
        return BoundRedeem.ready(new BoundClaim(parsed.claim(), parsed.requestId(), parsed.grantId(), proof.get()));
    }

    public Optional<Claim> consume(String ticket) {
        if (ticket == null || ticket.isBlank()) {
            return Optional.empty();
        }
        String stored;
        try {
            stored = ready().getAndDelete(storageKey(ticket));
        } catch (DataAccessException exception) {
            throw unavailable(exception);
        }
        return parse(stored, clock.instant());
    }

    public void forgetIssuer(String requestId) {
        if (requestId == null || requestId.isBlank()) {
            return;
        }
        try {
            ready().delete(issuerKey(requestId));
        } catch (DataAccessException exception) {
            throw unavailable(exception);
        }
    }

    public void revoke(String ticket) {
        if (ticket == null || ticket.isBlank()) {
            return;
        }
        try {
            TicketCommands store = ready();
            store.delete(storageKey(ticket));
            store.delete(boundKey(ticket));
        } catch (DataAccessException exception) {
            throw unavailable(exception);
        }
    }

    String storageKey(String ticket) {
        return keyPrefix + sha256(ticket);
    }

    static void requireClaim(
            UUID tenantId,
            UUID actorId,
            String action,
            String scope,
            boolean allowTenantRead,
            boolean allowTenantWrite,
            UUID memoryId,
            Integer expectedVersion) {
        if (tenantId == null || actorId == null || !ACTIONS.contains(action)) {
            throw new IllegalArgumentException("memory ticket claim is incomplete");
        }
        boolean userScope = "user".equals(scope);
        boolean tenantScope = "tenant".equals(scope);
        boolean noScope = scope == null;
        boolean noMemory = memoryId == null;
        boolean noVersion = expectedVersion == null;
        boolean versionOk = expectedVersion != null && expectedVersion >= 1;
        boolean valid = switch (action) {
            case ACTION_CREATE_USER, ACTION_CANDIDATE_CREATE_USER, ACTION_LIST_USER ->
                    userScope && !allowTenantRead && !allowTenantWrite && noMemory && noVersion;
            case ACTION_CREATE_TENANT, ACTION_CANDIDATE_CREATE_TENANT ->
                    tenantScope && allowTenantWrite && noMemory && noVersion;
            case ACTION_CONFIRM_USER ->
                    userScope && !allowTenantRead && !allowTenantWrite && memoryId != null && versionOk;
            case ACTION_CONFIRM_TENANT -> tenantScope && allowTenantWrite && memoryId != null && versionOk;
            case ACTION_LIST_TENANT -> tenantScope && allowTenantRead && !allowTenantWrite && noMemory && noVersion;
            case ACTION_LIST_VISIBLE -> noScope && allowTenantRead && !allowTenantWrite && noMemory && noVersion;
            case ACTION_GET -> noScope && memoryId != null && noVersion;
            case ACTION_UPDATE, ACTION_ARCHIVE, ACTION_DELETE -> noScope && memoryId != null && versionOk;
            default -> false;
        };
        if (!valid || (scope != null && !userScope && !tenantScope)) {
            throw new IllegalArgumentException("memory ticket claim is incomplete");
        }
    }

    static String encode(
            UUID tenantId,
            UUID actorId,
            String action,
            String scope,
            boolean allowTenantRead,
            boolean allowTenantWrite,
            UUID memoryId,
            Integer expectedVersion,
            Instant expiresAt) {
        return "v1|" + tenantId
                + "|" + actorId
                + "|" + action
                + "|" + (scope == null ? "-" : scope)
                + "|" + allowTenantRead
                + "|" + allowTenantWrite
                + "|" + (memoryId == null ? "-" : memoryId)
                + "|" + (expectedVersion == null ? "0" : expectedVersion)
                + "|" + expiresAt.toEpochMilli();
    }

    static Optional<Claim> parse(String stored, Instant now) {
        if (stored == null || stored.isBlank()) {
            return Optional.empty();
        }
        String[] parts = stored.split("\\|", -1);
        if (parts.length != 10 || !"v1".equals(parts[0]) || !ACTIONS.contains(parts[3])) {
            return Optional.empty();
        }
        if (!"true".equals(parts[5]) && !"false".equals(parts[5])) {
            return Optional.empty();
        }
        if (!"true".equals(parts[6]) && !"false".equals(parts[6])) {
            return Optional.empty();
        }
        try {
            String scope = "-".equals(parts[4]) ? null : parts[4];
            UUID memoryId = "-".equals(parts[7]) ? null : UUID.fromString(parts[7]);
            int version = Integer.parseInt(parts[8]);
            Integer expectedVersion = version == 0 ? null : version;
            Instant expiresAt = Instant.ofEpochMilli(Long.parseLong(parts[9]));
            if (!now.isBefore(expiresAt)) {
                return Optional.empty();
            }
            requireClaim(
                    UUID.fromString(parts[1]),
                    UUID.fromString(parts[2]),
                    parts[3],
                    scope,
                    "true".equals(parts[5]),
                    "true".equals(parts[6]),
                    memoryId,
                    expectedVersion);
            return Optional.of(new Claim(
                    UUID.fromString(parts[1]),
                    UUID.fromString(parts[2]),
                    parts[3],
                    scope,
                    "true".equals(parts[5]),
                    "true".equals(parts[6]),
                    memoryId,
                    expectedVersion,
                    expiresAt));
        } catch (IllegalArgumentException exception) {
            return Optional.empty();
        }
    }

    private TicketCommands ready() {
        if (commands == null) {
            throw unavailable("redis-not-configured");
        }
        return commands;
    }

    private static TicketCommands commandsFor(ObjectProvider<StringRedisTemplate> redis) {
        StringRedisTemplate template = redis.getIfAvailable();
        if (template == null) {
            return null;
        }
        return new RedisTicketCommands(template);
    }

    private static String newTicket() {
        byte[] bytes = new byte[32];
        RANDOM.nextBytes(bytes);
        return Base64.getUrlEncoder().withoutPadding().encodeToString(bytes);
    }

    private Instant ticketExpiry(Instant grantExpiresAt) {
        Instant limit = clock.instant().plus(ttl);
        if (grantExpiresAt == null || !grantExpiresAt.isAfter(clock.instant())) {
            throw new IllegalArgumentException("memory ticket binding is expired");
        }
        return grantExpiresAt.isBefore(limit) ? grantExpiresAt : limit;
    }

    private String boundKey(String ticket) {
        return BOUND_PREFIX + sha256(ticket);
    }

    private static String issuerKey(String requestId) {
        return ISSUER_PREFIX + requestId;
    }

    private static boolean validProof(String proof) {
        return proof != null && proof.matches("[A-Za-z0-9_-]{43,128}");
    }

    private static String digest(Claim claim, UUID grantId) {
        String scope = claim.scope() == null ? "-" : claim.scope();
        String memory = claim.memoryId() == null ? "-" : claim.memoryId().toString();
        String version = claim.expectedVersion() == null ? "0" : claim.expectedVersion().toString();
        return sha256(claim.tenantId() + "|" + claim.actorId() + "|" + claim.action() + "|" + scope + "|"
                + claim.allowTenantRead() + "|" + claim.allowTenantWrite() + "|" + memory + "|" + version + "|" + grantId);
    }

    private static String encodeBound(Claim claim, String requestId, UUID grantId, String digest, Instant expiresAt) {
        String scope = claim.scope() == null ? "-" : claim.scope();
        String memory = claim.memoryId() == null ? "-" : claim.memoryId().toString();
        String version = claim.expectedVersion() == null ? "0" : claim.expectedVersion().toString();
        return "v2|" + claim.tenantId()
                + "|" + claim.actorId()
                + "|" + claim.action()
                + "|" + scope
                + "|" + claim.allowTenantRead()
                + "|" + claim.allowTenantWrite()
                + "|" + memory
                + "|" + version
                + "|" + expiresAt.toEpochMilli()
                + "|" + requestId
                + "|" + grantId
                + "|" + digest;
    }

    private record ParsedBound(Claim claim, String requestId, UUID grantId, String digest) {
    }

    private static ParsedBound parseBound(String stored, Instant now) {
        if (stored == null || stored.isBlank()) {
            return null;
        }
        String[] parts = stored.split("\\|", -1);
        if (parts.length != 13 || !"v2".equals(parts[0])) {
            return null;
        }
        try {
            Instant expiresAt = Instant.ofEpochMilli(Long.parseLong(parts[9]));
            if (!now.isBefore(expiresAt)) {
                return null;
            }
            String scope = "-".equals(parts[4]) ? null : parts[4];
            UUID memoryId = "-".equals(parts[7]) ? null : UUID.fromString(parts[7]);
            int version = Integer.parseInt(parts[8]);
            Integer expectedVersion = version == 0 ? null : version;
            Claim claim = new Claim(
                    UUID.fromString(parts[1]),
                    UUID.fromString(parts[2]),
                    parts[3],
                    scope,
                    Boolean.parseBoolean(parts[5]),
                    Boolean.parseBoolean(parts[6]),
                    memoryId,
                    expectedVersion,
                    expiresAt);
            requireClaim(
                    claim.tenantId(), claim.actorId(), claim.action(), claim.scope(),
                    claim.allowTenantRead(), claim.allowTenantWrite(), claim.memoryId(), claim.expectedVersion());
            return new ParsedBound(claim, parts[10], UUID.fromString(parts[11]), parts[12]);
        } catch (IllegalArgumentException exception) {
            return null;
        }
    }

    private static Optional<String> proofFromRecord(String stored) {
        if (stored == null || stored.isBlank()) {
            return Optional.empty();
        }
        String[] parts = stored.split("\\|", -1);
        if (parts.length != 4 || !"v1".equals(parts[0]) || !validProof(parts[2])) {
            return Optional.empty();
        }
        try {
            UUID.fromString(parts[1]);
        } catch (IllegalArgumentException exception) {
            return Optional.empty();
        }
        return Optional.of(parts[2]);
    }

    private static String sha256(String ticket) {
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256").digest(ticket.getBytes(StandardCharsets.UTF_8));
            StringBuilder hex = new StringBuilder(digest.length * 2);
            for (byte value : digest) {
                hex.append(Character.forDigit((value >> 4) & 0xf, 16));
                hex.append(Character.forDigit(value & 0xf, 16));
            }
            return hex.toString();
        } catch (NoSuchAlgorithmException exception) {
            throw new IllegalStateException("SHA-256 不可用");
        }
    }

    private static ActorTicketException unavailable(DataAccessException exception) {
        return unavailable(exception.getClass().getSimpleName());
    }

    private static ActorTicketException unavailable(String reason) {
        log.warn("memory ticket store unavailable error={}", reason);
        return new ActorTicketException();
    }

    static final class RedisTicketCommands implements TicketCommands {
        private final StringRedisTemplate redis;

        RedisTicketCommands(StringRedisTemplate redis) {
            this.redis = redis;
        }

        @Override
        public boolean setIfAbsent(String key, String value, Duration ttl) {
            return Boolean.TRUE.equals(redis.opsForValue().setIfAbsent(key, value, ttl));
        }

        @Override
        public String getAndDelete(String key) {
            return redis.opsForValue().getAndDelete(key);
        }

        @Override
        public void delete(String key) {
            redis.delete(key);
        }

        @Override
        public String get(String key) {
            return redis.opsForValue().get(key);
        }

        @Override
        public void set(String key, String value, Duration ttl) {
            redis.opsForValue().set(key, value, ttl);
        }

        @Override
        public int size() {
            throw new UnsupportedOperationException("ticket count is not scanned");
        }
    }
}
