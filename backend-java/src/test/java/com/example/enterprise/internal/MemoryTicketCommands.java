package com.example.enterprise.internal;

import com.example.enterprise.internal.ActorTicketStore.TicketCommands;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.concurrent.ConcurrentHashMap;

/**
 * Atomic stand-in for the Redis commands. Production code never uses it.
 */
public final class MemoryTicketCommands implements TicketCommands {

    private final Clock clock;
    private final ConcurrentHashMap<String, Stored> data = new ConcurrentHashMap<>();
    private String lastKey;
    private Duration lastTtl;

    public MemoryTicketCommands(Clock clock) {
        this.clock = clock;
    }

    @Override
    public boolean setIfAbsent(String key, String value, Duration ttl) {
        lastKey = key;
        lastTtl = ttl;
        Stored created = new Stored(value, clock.instant().plus(ttl));
        return data.putIfAbsent(key, created) == null;
    }

    @Override
    public String getAndDelete(String key) {
        Stored[] removed = new Stored[1];
        data.compute(key, (ignored, existing) -> {
            removed[0] = existing;
            return null;
        });
        if (removed[0] == null || !clock.instant().isBefore(removed[0].expiresAt())) {
            return null;
        }
        return removed[0].value();
    }

    @Override
    public void delete(String key) {
        data.remove(key);
    }

    @Override
    public String get(String key) {
        Stored stored = data.get(key);
        if (stored == null || !clock.instant().isBefore(stored.expiresAt())) {
            return null;
        }
        return stored.value();
    }

    @Override
    public void set(String key, String value, Duration ttl) {
        data.put(key, new Stored(value, clock.instant().plus(ttl)));
    }

    @Override
    public int size() {
        Instant now = clock.instant();
        int live = 0;
        for (Stored stored : data.values()) {
            if (now.isBefore(stored.expiresAt())) {
                live++;
            }
        }
        return live;
    }

    String lastKey() {
        return lastKey;
    }

    String lastValue() {
        Stored stored = data.get(lastKey);
        return stored == null ? null : stored.value();
    }

    Duration lastTtl() {
        return lastTtl;
    }

    void replaceLast(String value) {
        data.computeIfPresent(lastKey, (key, stored) -> new Stored(value, stored.expiresAt()));
    }

    private record Stored(String value, Instant expiresAt) {
    }
}
