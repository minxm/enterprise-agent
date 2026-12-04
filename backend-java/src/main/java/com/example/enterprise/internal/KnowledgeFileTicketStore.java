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
import java.util.UUID;
import java.util.regex.Pattern;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.dao.DataAccessException;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.stereotype.Component;

/**
 * One-time grant for Python to read exactly one stored file.
 * The actor ticket cannot carry a file id, so this key is separate from it
 * and from knowledge-qa tickets.
 */
@Component
public class KnowledgeFileTicketStore {

    public record FileGrant(
            UUID tenantId,
            UUID actorId,
            UUID fileId,
            UUID contractId,
            String checksum) {
    }

    public static final Duration TTL = Duration.ofMinutes(3);
    static final String KEY_PREFIX = "knowledge-file-ticket:v1:";
    private static final Pattern CHECKSUM = Pattern.compile("^[0-9a-f]{64}$");
    private static final int ISSUE_ATTEMPTS = 3;
    private static final SecureRandom RANDOM = new SecureRandom();
    private static final Logger log = LoggerFactory.getLogger(KnowledgeFileTicketStore.class);

    private final TicketCommands commands;
    private final Duration ttl;
    private final Clock clock;

    @Autowired
    public KnowledgeFileTicketStore(ObjectProvider<StringRedisTemplate> redis) {
        this(commandsFor(redis), TTL, Clock.systemUTC());
    }

    KnowledgeFileTicketStore(TicketCommands commands, Duration ttl, Clock clock) {
        if (ttl == null || ttl.isZero() || ttl.isNegative() || clock == null) {
            throw new IllegalArgumentException("ticket ttl must be positive");
        }
        this.commands = commands;
        this.ttl = ttl;
        this.clock = clock;
    }

    public String issue(UUID tenantId, UUID actorId, UUID fileId, UUID contractId, String checksum) {
        if (tenantId == null || actorId == null || fileId == null || contractId == null
                || checksum == null || !CHECKSUM.matcher(checksum).matches()) {
            throw new IllegalArgumentException("knowledge file ticket claim is incomplete");
        }
        TicketCommands store = ready();
        Instant expiresAt = clock.instant().plus(ttl);
        String value = "v1|" + tenantId + "|" + actorId + "|" + fileId + "|" + contractId + "|"
                + checksum + "|" + expiresAt.toEpochMilli();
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

    public Optional<FileGrant> consume(String ticket) {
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

    public void revoke(String ticket) {
        if (ticket == null || ticket.isBlank()) {
            return;
        }
        try {
            ready().delete(storageKey(ticket));
        } catch (DataAccessException exception) {
            throw unavailable(exception);
        }
    }

    String storageKey(String ticket) {
        return KEY_PREFIX + sha256(ticket);
    }

    static Optional<FileGrant> parse(String stored, Instant now) {
        if (stored == null || stored.isBlank()) {
            return Optional.empty();
        }
        String[] parts = stored.split("\\|", -1);
        if (parts.length != 7 || !"v1".equals(parts[0]) || !CHECKSUM.matcher(parts[5]).matches()) {
            return Optional.empty();
        }
        try {
            Instant expiresAt = Instant.ofEpochMilli(Long.parseLong(parts[6]));
            if (!expiresAt.isAfter(now)) {
                return Optional.empty();
            }
            return Optional.of(new FileGrant(
                    UUID.fromString(parts[1]),
                    UUID.fromString(parts[2]),
                    UUID.fromString(parts[3]),
                    UUID.fromString(parts[4]),
                    parts[5]));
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
        StringRedisTemplate template = redis == null ? null : redis.getIfAvailable();
        if (template == null) {
            return null;
        }
        return new ActorTicketStore.RedisTicketCommands(template);
    }

    private static String newTicket() {
        byte[] bytes = new byte[32];
        RANDOM.nextBytes(bytes);
        return Base64.getUrlEncoder().withoutPadding().encodeToString(bytes);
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
        log.warn("knowledge file ticket store unavailable error={}", reason);
        return new ActorTicketException();
    }
}
