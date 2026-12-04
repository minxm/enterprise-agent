package com.example.enterprise.internal;

import java.time.Clock;

public final class MemoryTicketStores {

    private MemoryTicketStores() {
    }

    public static MemoryTicketStore memory() {
        return memory(Clock.systemUTC());
    }

    public static MemoryTicketStore memory(Clock clock) {
        return new MemoryTicketStore(
                new MemoryTicketCommands(clock),
                MemoryTicketStore.TTL,
                MemoryTicketStore.KEY_PREFIX,
                clock);
    }

    public static MemoryTicketStore memory(ActorTicketStore.TicketCommands commands, Clock clock) {
        return new MemoryTicketStore(commands, MemoryTicketStore.TTL, MemoryTicketStore.KEY_PREFIX, clock);
    }
}
