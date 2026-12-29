package com.example.enterprise.internal;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.example.enterprise.internal.MemoryTicketStore.BoundRedeem;
import com.example.enterprise.internal.MemoryTicketStore.Claim;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.springframework.dao.QueryTimeoutException;

class MemoryTicketStoreTest {

    private static final UUID TENANT = UUID.fromString("00000000-0000-4000-8000-0000000000a1");
    private static final UUID ACTOR = UUID.fromString("00000000-0000-4000-8000-0000000000b1");
    private static final UUID MEMORY = UUID.fromString("00000000-0000-4000-8000-0000000000d1");

    @Test
    void issuesEachActionOnceAndBindsTheVerifiedIdentity() {
        MutableClock clock = new MutableClock(Instant.parse("2026-11-25T08:00:00Z"));
        MemoryTicketCommands commands = new MemoryTicketCommands(clock);
        MemoryTicketStore store = store(commands, clock);

        String created = store.issue(TENANT, ACTOR, MemoryTicketStore.ACTION_CREATE_USER, "user", false, false, null, null);
        Claim claim = store.consume(created).orElseThrow();

        assertEquals(TENANT, claim.tenantId());
        assertEquals(ACTOR, claim.actorId());
        assertEquals(MemoryTicketStore.ACTION_CREATE_USER, claim.action());
        assertEquals("user", claim.scope());
        assertFalse(claim.allowTenantRead());
        assertFalse(claim.allowTenantWrite());
        assertEquals(clock.instant().plus(MemoryTicketStore.TTL), claim.expiresAt());
        assertTrue(store.consume(created).isEmpty());
        assertFalse(commands.lastKey().contains(created));
        assertTrue(commands.lastKey().startsWith(MemoryTicketStore.KEY_PREFIX));
        assertEquals(Duration.ofSeconds(180), commands.lastTtl());
    }

    @Test
    void distinctActionsStayBoundToTheirResource() {
        MemoryTicketStore store = MemoryTicketStores.memory();
        String listed = store.issue(TENANT, ACTOR, MemoryTicketStore.ACTION_LIST_VISIBLE, null, true, false, null, null);
        String loaded = store.issue(TENANT, ACTOR, MemoryTicketStore.ACTION_GET, null, true, false, MEMORY, null);
        String updated = store.issue(TENANT, ACTOR, MemoryTicketStore.ACTION_UPDATE, null, false, true, MEMORY, 4);

        assertEquals(MemoryTicketStore.ACTION_LIST_VISIBLE, store.consume(listed).orElseThrow().action());
        Claim get = store.consume(loaded).orElseThrow();
        assertEquals(MEMORY, get.memoryId());
        assertEquals(null, get.expectedVersion());
        Claim update = store.consume(updated).orElseThrow();
        assertEquals(MemoryTicketStore.ACTION_UPDATE, update.action());
        assertEquals(4, update.expectedVersion());
        assertTrue(update.allowTenantWrite());
        assertFalse(update.allowTenantRead());
    }

    @Test
    void rejectsAUserCreateThatCarriesTenantPermission() {
        MemoryTicketStore store = MemoryTicketStores.memory();
        assertThrows(IllegalArgumentException.class, () -> store.issue(
                TENANT, ACTOR, MemoryTicketStore.ACTION_CREATE_USER, "user", false, true, null, null));
        assertThrows(IllegalArgumentException.class, () -> store.issue(
                TENANT, ACTOR, MemoryTicketStore.ACTION_CREATE_TENANT, "tenant", true, false, null, null));
    }

    @Test
    void candidateCreateDoesNotBindAMemoryAndConfirmMustBindTheCandidate() {
        MemoryTicketStore store = MemoryTicketStores.memory();
        String created = store.issue(
                TENANT, ACTOR, MemoryTicketStore.ACTION_CANDIDATE_CREATE_USER, "user", false, false, null, null);
        Claim create = store.consume(created).orElseThrow();
        assertEquals(MemoryTicketStore.ACTION_CANDIDATE_CREATE_USER, create.action());
        assertEquals(null, create.memoryId());
        String confirmed = store.issue(
                TENANT, ACTOR, MemoryTicketStore.ACTION_CONFIRM_USER, "user", false, false, MEMORY, 1);
        Claim confirm = store.consume(confirmed).orElseThrow();
        assertEquals(MEMORY, confirm.memoryId());
        assertEquals(1, confirm.expectedVersion());
        assertThrows(IllegalArgumentException.class, () -> store.issue(
                TENANT, ACTOR, MemoryTicketStore.ACTION_CONFIRM_USER, "user", false, false, null, null));
        assertThrows(IllegalArgumentException.class, () -> store.issue(
                TENANT, ACTOR, MemoryTicketStore.ACTION_CANDIDATE_CREATE_USER, "user", false, false, MEMORY, 1));
    }

    @Test
    void expiredAndMalformedTicketsAreEmpty() {
        MutableClock clock = new MutableClock(Instant.parse("2026-11-25T08:00:00Z"));
        MemoryTicketCommands commands = new MemoryTicketCommands(clock);
        MemoryTicketStore store = store(commands, clock);
        String ticket = store.issue(TENANT, ACTOR, MemoryTicketStore.ACTION_LIST_USER, "user", false, false, null, null);

        clock.advance(Duration.ofSeconds(181));
        assertTrue(store.consume(ticket).isEmpty());

        clock.advance(Duration.ofSeconds(-181));
        String live = store.issue(TENANT, ACTOR, MemoryTicketStore.ACTION_LIST_TENANT, "tenant", true, false, null, null);
        commands.replaceLast("not-a-claim");
        assertTrue(store.consume(live).isEmpty());
        assertTrue(store.consume(" ").isEmpty());
    }

    @Test
    void revokeRemovesAnUnusedTicket() {
        MemoryTicketStore store = MemoryTicketStores.memory();
        String ticket = store.issue(TENANT, ACTOR, MemoryTicketStore.ACTION_ARCHIVE, null, false, false, MEMORY, 2);
        store.revoke(ticket);
        assertTrue(store.consume(ticket).isEmpty());
    }

    @Test
    void redisFailureFailsClosedOnIssueConsumeAndRevoke() {
        MemoryTicketStore issuing = store(failing(true, false, false), Clock.systemUTC());
        assertThrows(ActorTicketException.class, () -> issuing.issue(
                TENANT, ACTOR, MemoryTicketStore.ACTION_DELETE, null, false, false, MEMORY, 1));

        MemoryTicketCommands commands = new MemoryTicketCommands(Clock.systemUTC());
        MemoryTicketStore issued = store(commands, Clock.systemUTC());
        String ticket = issued.issue(TENANT, ACTOR, MemoryTicketStore.ACTION_GET, null, false, false, MEMORY, null);
        assertThrows(ActorTicketException.class, () -> store(failing(false, true, false), Clock.systemUTC()).consume(ticket));
        assertThrows(ActorTicketException.class, () -> store(failing(false, false, true), Clock.systemUTC()).revoke(ticket));
        assertEquals(ACTOR, issued.consume(ticket).orElseThrow().actorId());
    }

    @Test
    void anotherPrefixCannotRedeemThisTicket() {
        MutableClock clock = new MutableClock(Instant.parse("2026-11-25T08:00:00Z"));
        MemoryTicketCommands commands = new MemoryTicketCommands(clock);
        MemoryTicketStore memory = store(commands, clock);
        MemoryTicketStore other = new MemoryTicketStore(commands, MemoryTicketStore.TTL, "other-ticket:v1:", clock);
        String ticket = memory.issue(TENANT, ACTOR, MemoryTicketStore.ACTION_CREATE_USER, "user", false, false, null, null);
        assertTrue(other.consume(ticket).isEmpty());
        assertEquals(TENANT, memory.consume(ticket).orElseThrow().tenantId());
    }

    @Test
    void boundTicketIsOneTimeAndKeepsTheProofOutOfTheTicket() {
        MutableClock clock = new MutableClock(Instant.parse("2026-11-25T08:00:00Z"));
        MemoryTicketCommands commands = new MemoryTicketCommands(clock);
        MemoryTicketStore store = store(commands, clock);
        String proof = "p".repeat(43);
        UUID grantId = UUID.fromString("00000000-0000-4000-8000-0000000000c1");
        Claim claim = new Claim(
                TENANT, ACTOR, MemoryTicketStore.ACTION_CREATE_USER, "user", false, false, null, null,
                clock.instant().plusSeconds(120));

        String ticket = store.bind(claim, "req-bind", grantId, proof);
        String stored = commands.lastValue();

        assertTrue(stored.startsWith("v2|"));
        assertFalse(stored.contains(proof));
        assertEquals(Duration.ofSeconds(120), commands.lastTtl());
        assertTrue(commands.lastKey().startsWith(MemoryTicketStore.BOUND_PREFIX));
        BoundRedeem first = store.redeemBound(ticket);
        assertEquals(BoundRedeem.Kind.READY, first.kind());
        assertEquals(proof, first.value().callerProof());
        assertEquals(grantId, first.value().grantId());
        assertEquals(TENANT, first.value().claim().tenantId());
        assertEquals(BoundRedeem.Kind.MISSING, store.redeemBound(ticket).kind());
    }

    @Test
    void boundTicketRejectsTamperingAndExpiryWithoutReturningTheProof() {
        MutableClock clock = new MutableClock(Instant.parse("2026-11-25T08:00:00Z"));
        MemoryTicketCommands commands = new MemoryTicketCommands(clock);
        MemoryTicketStore store = store(commands, clock);
        String proof = "q".repeat(43);
        UUID grantId = UUID.fromString("00000000-0000-4000-8000-0000000000c2");
        Claim claim = new Claim(
                TENANT, ACTOR, MemoryTicketStore.ACTION_CREATE_USER, "user", false, false, null, null,
                clock.instant().plusSeconds(120));
        String ticket = store.bind(claim, "req-tamper", grantId, proof);
        String tampered = commands.lastValue().replace(TENANT.toString(), "99999999-9999-4999-8999-999999999999");
        commands.replaceLast(tampered);
        assertEquals(BoundRedeem.Kind.REJECTED, store.redeemBound(ticket).kind());

        String second = store.bind(claim, "req-expire", grantId, proof);
        long liveExpiry = clock.instant().plusSeconds(120).toEpochMilli();
        String expired = commands.lastValue().replace("|" + liveExpiry + "|", "|1|");
        assertFalse(expired.equals(commands.lastValue()));
        commands.replaceLast(expired);
        assertEquals(BoundRedeem.Kind.REJECTED, store.redeemBound(second).kind());
    }

    @Test
    void boundTicketFollowsTheSameWindowAsTheGrant() {
        Instant start = Instant.parse("2026-11-25T08:00:00Z");
        String proof = "r".repeat(43);
        UUID grantId = UUID.fromString("00000000-0000-4000-8000-0000000000c3");
        for (int elapsed : new int[] {119, 120, 121, 179}) {
            MutableClock clock = new MutableClock(start);
            MemoryTicketCommands commands = new MemoryTicketCommands(clock);
            MemoryTicketStore store = store(commands, clock);
            Claim claim = new Claim(
                    TENANT, ACTOR, MemoryTicketStore.ACTION_CREATE_USER, "user", false, false, null, null,
                    start.plus(MemoryTicketStore.TTL));
            String ticket = store.bind(claim, "req-window-" + elapsed, grantId, proof);
            assertEquals(Duration.ofSeconds(180), commands.lastTtl());
            assertFalse(commands.lastValue().contains(proof));
            clock.advance(Duration.ofSeconds(elapsed));
            BoundRedeem redeemed = store.redeemBound(ticket);
            assertEquals(BoundRedeem.Kind.READY, redeemed.kind(), "elapsed=" + elapsed);
            assertEquals(proof, redeemed.value().callerProof());
        }
        for (int elapsed : new int[] {180, 181}) {
            MutableClock clock = new MutableClock(start);
            MemoryTicketStore store = store(new MemoryTicketCommands(clock), clock);
            Claim claim = new Claim(
                    TENANT, ACTOR, MemoryTicketStore.ACTION_CREATE_USER, "user", false, false, null, null,
                    start.plus(MemoryTicketStore.TTL));
            String ticket = store.bind(claim, "req-window-" + elapsed, grantId, proof);
            clock.advance(Duration.ofSeconds(elapsed));
            assertEquals(BoundRedeem.Kind.MISSING, store.redeemBound(ticket).kind(), "elapsed=" + elapsed);
        }
    }

    @Test
    void ticketCannotOutliveAShorterGrantOrBeRedeemedTwice() throws Exception {
        MutableClock clock = new MutableClock(Instant.parse("2026-11-25T08:00:00Z"));
        MemoryTicketCommands commands = new MemoryTicketCommands(clock);
        MemoryTicketStore store = store(commands, clock);
        String proof = "s".repeat(43);
        UUID grantId = UUID.fromString("00000000-0000-4000-8000-0000000000c4");
        Claim claim = new Claim(
                TENANT, ACTOR, MemoryTicketStore.ACTION_CREATE_USER, "user", false, false, null, null,
                clock.instant().plusSeconds(120));
        String ticket = store.bind(claim, "req-shorter", grantId, proof);
        assertEquals(Duration.ofSeconds(120), commands.lastTtl());
        clock.advance(Duration.ofSeconds(121));
        assertEquals(BoundRedeem.Kind.MISSING, store.redeemBound(ticket).kind());

        MutableClock live = new MutableClock(Instant.parse("2026-11-25T08:00:00Z"));
        MemoryTicketStore shared = store(new MemoryTicketCommands(live), live);
        Claim full = new Claim(
                TENANT, ACTOR, MemoryTicketStore.ACTION_CREATE_USER, "user", false, false, null, null,
                live.instant().plus(MemoryTicketStore.TTL));
        String once = shared.bind(full, "req-race", grantId, proof);
        int callers = 8;
        java.util.concurrent.ExecutorService pool = java.util.concurrent.Executors.newFixedThreadPool(callers);
        java.util.concurrent.CountDownLatch start = new java.util.concurrent.CountDownLatch(1);
        java.util.concurrent.atomic.AtomicInteger wins = new java.util.concurrent.atomic.AtomicInteger();
        try {
            java.util.List<java.util.concurrent.Future<?>> waits = new java.util.ArrayList<>();
            for (int i = 0; i < callers; i++) {
                waits.add(pool.submit(() -> {
                    start.await();
                    if (shared.redeemBound(once).kind() == BoundRedeem.Kind.READY) {
                        wins.incrementAndGet();
                    }
                    return null;
                }));
            }
            start.countDown();
            for (java.util.concurrent.Future<?> wait : waits) {
                wait.get(5, java.util.concurrent.TimeUnit.SECONDS);
            }
        } finally {
            pool.shutdownNow();
        }
        assertEquals(1, wins.get());
    }

    private static MemoryTicketStore store(ActorTicketStore.TicketCommands commands, Clock clock) {
        return new MemoryTicketStore(commands, MemoryTicketStore.TTL, MemoryTicketStore.KEY_PREFIX, clock);
    }

    private static ActorTicketStore.TicketCommands failing(boolean issue, boolean consume, boolean revoke) {
        return new ActorTicketStore.TicketCommands() {
            @Override
            public boolean setIfAbsent(String key, String value, Duration ttl) {
                if (issue) {
                    throw new QueryTimeoutException("down");
                }
                return true;
            }

            @Override
            public String getAndDelete(String key) {
                if (consume) {
                    throw new QueryTimeoutException("down");
                }
                return null;
            }

            @Override
            public void delete(String key) {
                if (revoke) {
                    throw new QueryTimeoutException("down");
                }
            }

            @Override
            public int size() {
                return 0;
            }
        };
    }

    private static final class MutableClock extends Clock {
        private Instant instant;

        MutableClock(Instant instant) {
            this.instant = instant;
        }

        void advance(Duration amount) {
            instant = instant.plus(amount);
        }

        @Override
        public ZoneOffset getZone() {
            return ZoneOffset.UTC;
        }

        @Override
        public Clock withZone(java.time.ZoneId zone) {
            return this;
        }

        @Override
        public Instant instant() {
            return instant;
        }
    }
}
