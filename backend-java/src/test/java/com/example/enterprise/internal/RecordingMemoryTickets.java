package com.example.enterprise.internal;

import java.time.Clock;
import java.time.Duration;
import java.util.concurrent.atomic.AtomicReference;
import org.springframework.dao.QueryTimeoutException;

/** Test helper that records a claim without exposing the Redis command interface. */
public final class RecordingMemoryTickets {

    private MemoryTicketCommands commands = new MemoryTicketCommands(Clock.systemUTC());
    private final AtomicReference<String> issued = new AtomicReference<>();

    public void reset() {
        commands = new MemoryTicketCommands(Clock.systemUTC());
        issued.set(null);
    }

    public MemoryTicketStore store() {
        return MemoryTicketStores.memory(new Remembering(commands, issued), Clock.systemUTC());
    }

    public MemoryTicketStore unavailable() {
        return MemoryTicketStores.memory(new Failing(), Clock.systemUTC());
    }

    public int size() {
        return commands.size();
    }

    public String issuedClaim() {
        return issued.get();
    }

    private static final class Remembering implements ActorTicketStore.TicketCommands {
        private final MemoryTicketCommands commands;
        private final AtomicReference<String> issued;

        Remembering(MemoryTicketCommands commands, AtomicReference<String> issued) {
            this.commands = commands;
            this.issued = issued;
        }

        @Override
        public boolean setIfAbsent(String key, String value, Duration ttl) {
            issued.set(value);
            return commands.setIfAbsent(key, value, ttl);
        }

        @Override
        public String getAndDelete(String key) {
            return commands.getAndDelete(key);
        }

        @Override
        public void delete(String key) {
            commands.delete(key);
        }

        @Override
        public int size() {
            return commands.size();
        }
    }

    private static final class Failing implements ActorTicketStore.TicketCommands {
        @Override
        public boolean setIfAbsent(String key, String value, Duration ttl) {
            throw new QueryTimeoutException("down");
        }

        @Override
        public String getAndDelete(String key) {
            return null;
        }

        @Override
        public void delete(String key) {
        }

        @Override
        public int size() {
            return 0;
        }
    }
}
