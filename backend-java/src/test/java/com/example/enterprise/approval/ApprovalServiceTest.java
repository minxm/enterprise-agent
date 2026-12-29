package com.example.enterprise.approval;

import com.example.enterprise.approval.ApprovalViews.AuditView;
import com.example.enterprise.auth.AuthenticatedUser;
import java.time.Instant;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpStatus;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.TransactionStatus;
import org.springframework.transaction.support.SimpleTransactionStatus;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class ApprovalServiceTest {

    private final UUID tenant = UUID.randomUUID();
    private final UUID otherTenant = UUID.randomUUID();
    private final UUID submitter = UUID.randomUUID();
    private final UUID approver = UUID.randomUUID();
    private final UUID stranger = UUID.randomUUID();
    private final UUID contract = UUID.randomUUID();

    @Test
    void createApproveRejectPermissionsAndDuplicateDecision() {
        MemoryStore store = memory();
        ApprovalService service = service(store);
        ApprovalViews.ApprovalView created = service.create(user(submitter, tenant), contract, null);
        assertEquals("pending", created.status());
        assertEquals(0, created.version());
        assertEquals(1, store.audits(created.approvalId()).size());
        assertEquals("pending_review", store.contracts.get(contract));

        ApprovalException duplicate = assertThrows(ApprovalException.class,
                () -> service.create(user(submitter, tenant), contract, null));
        assertEquals(HttpStatus.CONFLICT, duplicate.status());
        assertEquals(HttpStatus.FORBIDDEN, assertThrows(ApprovalException.class,
                () -> service.approve(user(submitter, tenant), created.approvalId(), 0, null)).status());
        assertEquals(HttpStatus.FORBIDDEN, assertThrows(ApprovalException.class,
                () -> service.get(user(stranger, tenant), created.approvalId())).status());
    }

    @Test
    void boundReviewRequiresReadyKnowledgeAndStoresTheResultOnce() {
        MemoryStore store = memory();
        UUID fileId = UUID.randomUUID();
        UUID versionId = UUID.randomUUID();
        ApprovalService service = new ApprovalService(store, new ImmediateTransactions(), (user, contractId, boundFile) -> {
            if (!fileId.equals(boundFile)) {
                throw new ApprovalException(HttpStatus.CONFLICT, "知识入库尚未完成");
            }
        });
        assertEquals(HttpStatus.CONFLICT, assertThrows(ApprovalException.class,
                () -> service.createBound(user(submitter, tenant), contract, UUID.randomUUID(), versionId)).status());
        ApprovalViews.ApprovalView created = service.createBound(user(submitter, tenant), contract, fileId, versionId);
        assertEquals(fileId, created.fileId());
        assertEquals(versionId, created.versionId());
        String review = "{\"source\":\"ingested_document\",\"contractId\":\"" + contract
                + "\",\"fileId\":\"" + fileId + "\",\"versionId\":\"" + versionId + "\"}";
        String events = "event: review_ready\ndata: " + review + "\n\n";
        service.recordExecutionStarted(user(submitter, tenant), created.approvalId());
        service.recordReviewEvent(user(submitter, tenant), created.approvalId(), events);
        service.recordReviewEvent(user(submitter, tenant), created.approvalId(), events);
        assertEquals(review, service.get(user(submitter, tenant), created.approvalId()).reviewResult());
        assertEquals(List.of("run_started", "review_ready", "review_ready"), store.executionEvents.get(created.approvalId()));
        assertEquals(HttpStatus.NOT_FOUND, assertThrows(ApprovalException.class, () -> service.get(
                user(approver, otherTenant), created.approvalId())).status());
    }

    @Test
    void storedReviewKeepsBatchDiagnosticsAndOlderSummaries() {
        MemoryStore store = memory();
        UUID fileId = UUID.randomUUID();
        UUID versionId = UUID.randomUUID();
        UUID olderContract = UUID.randomUUID();
        store.contracts.put(olderContract, "draft");
        store.contractTenants.put(olderContract, tenant);
        ApprovalService service = new ApprovalService(store, new ImmediateTransactions(), (user, contractId, boundFile) -> {
            if (!fileId.equals(boundFile)) {
                throw new ApprovalException(HttpStatus.CONFLICT, "知识入库尚未完成");
            }
        });
        ApprovalViews.ApprovalView created = service.createBound(user(submitter, tenant), contract, fileId, versionId);
        String review = "{\"source\":\"ingested_document\",\"contractId\":\"" + contract
                + "\",\"fileId\":\"" + fileId + "\",\"versionId\":\"" + versionId
                + "\",\"method\":\"keyword_fallback\",\"modelReviewStatus\":\"failed\","
                + "\"modelBatchSummary\":{\"total\":2,\"succeeded\":1,\"failed\":1,\"batches\":["
                + "{\"batch_index\":1,\"status\":\"success\",\"parsed_risk_count\":3,\"verified_risk_count\":0,\"rejected_risk_count\":3,\"structure_retry_count\":0,\"reject_reasons\":{\"chunk_not_found\":1,\"chunk_index_mismatch\":0,\"excerpt_not_contiguous\":2,\"other\":0}},"
                + "{\"batch_index\":2,\"status\":\"failed\",\"parsed_risk_count\":null,\"verified_risk_count\":null,\"rejected_risk_count\":null,\"structure_retry_count\":1,\"reject_reasons\":null}"
                + "]}}";
        service.recordExecutionStarted(user(submitter, tenant), created.approvalId());
        service.recordReviewEvent(user(submitter, tenant), created.approvalId(), "event: review_ready\ndata: " + review + "\n\n");
        assertEquals(review, service.get(user(submitter, tenant), created.approvalId()).reviewResult());

        ApprovalViews.ApprovalView older = service.createBound(user(submitter, tenant), olderContract, fileId, versionId);
        String olderReview = "{\"source\":\"ingested_document\",\"contractId\":\"" + olderContract
                + "\",\"fileId\":\"" + fileId + "\",\"versionId\":\"" + versionId
                + "\",\"method\":\"model_structured\",\"modelReviewStatus\":\"complete\","
                + "\"modelBatchSummary\":{\"total\":1,\"succeeded\":1,\"failed\":0}}";
        service.recordReviewEvent(user(submitter, tenant), older.approvalId(), "event: review_ready\ndata: " + olderReview + "\n\n");
        assertEquals(olderReview, service.get(user(submitter, tenant), older.approvalId()).reviewResult());
    }

    @Test
    void multiAgentModeIsFixedAtCreationAndStaysInsideTheTenant() throws Exception {
        MemoryStore store = memory();
        ApprovalService service = service(store);
        UUID fileId = UUID.randomUUID();
        UUID versionId = UUID.randomUUID();
        AuthenticatedUser owner = user(submitter, tenant);
        assertEquals(HttpStatus.BAD_REQUEST, assertThrows(ApprovalException.class,
                () -> service.createBound(owner, contract, fileId, versionId, "swarm")).status());
        assertEquals(HttpStatus.FORBIDDEN, assertThrows(ApprovalException.class,
                () -> service.createBound(user(stranger, tenant), contract, fileId, versionId, "multi_agent")).status());
        assertEquals(HttpStatus.NOT_FOUND, assertThrows(ApprovalException.class,
                () -> service.createBound(user(submitter, otherTenant), contract, fileId, versionId, "multi_agent")).status());

        UUID id = service.createBound(owner, contract, fileId, versionId, "multi_agent").approvalId();
        assertTrue(service.audits(owner, id).get(0).detail().contains("\"reviewMode\":\"multi_agent\""));
        assertTrue(service.isMultiAgent(owner, id));
        assertEquals("multi_agent", service.internal(tenant, id).reviewMode());
        assertEquals(HttpStatus.NOT_FOUND, assertThrows(ApprovalException.class,
                () -> service.internal(otherTenant, id)).status());
        assertEquals(HttpStatus.NOT_FOUND, assertThrows(ApprovalException.class,
                () -> service.isMultiAgent(user(submitter, otherTenant), id)).status());

        String review = "{\"source\":\"ingested_document\",\"contractId\":\"" + contract + "\",\"fileId\":\"" + fileId
                + "\",\"versionId\":\"" + versionId + "\",\"collaboration\":{\"mode\":\"multi_agent\",\"status\":\"partial\"}}";
        service.recordReviewEvent(owner, id, "event: review_ready\ndata: " + review + "\n\n");
        service.recordReviewEvent(owner, id, "event: review_ready\ndata: " + review.replace("partial", "complete") + "\n\n");
        assertEquals("approved", service.approve(user(approver, tenant), id, 0, null).status());
        assertEquals(review, service.get(owner, id).reviewResult());

        UUID second = UUID.randomUUID();
        store.contracts.put(second, "draft");
        store.contractTenants.put(second, tenant);
        UUID legacy = service.createBound(owner, second, fileId, versionId).approvalId();
        assertEquals(false, service.isMultiAgent(owner, legacy));
        assertEquals(false, store.audits(legacy).get(0).detail().contains("reviewMode"));
        assertEquals(null, service.internal(tenant, legacy).reviewMode());
        var mapper = new com.fasterxml.jackson.databind.ObjectMapper();
        assertEquals(false, mapper.writeValueAsString(service.internal(tenant, legacy)).contains("reviewMode"));
    }

    @Test
    void agentExecutionMarkersAreSavedPerApprovalAndDoNotChangeApprovalStatus() {
        MemoryStore store = memory();
        ApprovalService service = service(store);
        ApprovalViews.ApprovalView created = service.create(user(submitter, tenant), contract, null);

        service.recordExecutionStarted(user(submitter, tenant), created.approvalId());
        service.recordExecutionFailed(user(submitter, tenant), created.approvalId());

        assertEquals(List.of("run_started", "run_failed"), store.executionEvents.get(created.approvalId()));
        assertEquals("failed", store.executionStates.get(created.approvalId()));
        assertEquals("pending", service.get(user(approver, tenant), created.approvalId()).status());
        assertEquals(HttpStatus.NOT_FOUND, assertThrows(ApprovalException.class,
                () -> service.recordExecutionFailed(user(submitter, otherTenant), created.approvalId())).status());
    }

    @Test
    void centerListRequiresApprovalPermission() {
        MemoryStore store = memory();
        ApprovalService service = service(store);
        assertEquals(List.of(), service.listCenter(user(approver, tenant)));
        assertEquals(HttpStatus.FORBIDDEN, assertThrows(ApprovalException.class,
                () -> service.listCenter(user(submitter, tenant))).status());
    }

    @Test
    void approverCanApproveOnceAndAuditIsWritten() {
        MemoryStore store = memory();
        ApprovalService service = service(store);
        ApprovalViews.ApprovalView created = service.create(user(submitter, tenant), contract, null);
        ApprovalViews.ApprovalView approved = service.approve(user(approver, tenant), created.approvalId(), 0, "同意");
        assertEquals("approved", approved.status());
        assertEquals("approved", approved.decision());
        assertEquals(1, approved.version());
        assertEquals("approved", store.contracts.get(contract));
        ApprovalException again = assertThrows(ApprovalException.class,
                () -> service.approve(user(approver, tenant), created.approvalId(), 0, null));
        assertEquals(HttpStatus.CONFLICT, again.status());
        List<AuditView> audits = service.audits(user(approver, tenant), created.approvalId());
        assertEquals(List.of("approval.create", "approval.approve"), audits.stream().map(AuditView::action).toList());
    }

    @Test
    void rejectionRequiresAReasonAndChangesTheContract() {
        MemoryStore store = memory();
        ApprovalService service = service(store);
        ApprovalViews.ApprovalView created = service.create(user(submitter, tenant), contract, null);
        assertThrows(ApprovalException.class,
                () -> service.reject(user(approver, tenant), created.approvalId(), 0, "  "));
        assertEquals("pending", service.get(user(approver, tenant), created.approvalId()).status());
        ApprovalViews.ApprovalView rejected = service.reject(user(approver, tenant), created.approvalId(), 0, "账期过长");
        assertEquals("rejected", rejected.status());
        assertEquals("rejected", store.contracts.get(contract));
        assertTrue(service.audits(user(submitter, tenant), created.approvalId()).stream()
                .anyMatch(item -> "approval.reject".equals(item.action()) && item.detail().contains("账期过长")));
    }

    @Test
    void crossTenantReadIsNotFoundAndOnlyOneConcurrentDecisionWins() throws Exception {
        MemoryStore store = memory();
        ApprovalService service = service(store);
        ApprovalViews.ApprovalView created = service.create(user(submitter, tenant), contract, null);
        ApprovalException missing = assertThrows(ApprovalException.class,
                () -> service.get(user(approver, otherTenant), created.approvalId()));
        assertEquals(HttpStatus.NOT_FOUND, missing.status());

        CountDownLatch start = new CountDownLatch(1);
        var pool = Executors.newFixedThreadPool(2);
        try {
            List<Future<Object>> results = new ArrayList<>();
            for (int i = 0; i < 2; i++) {
                results.add(pool.submit(() -> {
                    start.await();
                    try {
                        return service.approve(user(approver, tenant), created.approvalId(), 0, null);
                    } catch (ApprovalException exception) {
                        return exception;
                    }
                }));
            }
            start.countDown();
            int wins = 0;
            int conflicts = 0;
            for (Future<Object> result : results) {
                Object value = result.get();
                if (value instanceof ApprovalViews.ApprovalView) {
                    wins++;
                } else if (value instanceof ApprovalException exception && exception.status() == HttpStatus.CONFLICT) {
                    conflicts++;
                }
            }
            assertEquals(1, wins);
            assertEquals(1, conflicts);
        } finally {
            pool.shutdownNow();
        }
        assertEquals(1, service.audits(user(approver, tenant), created.approvalId()).stream()
                .filter(item -> "approval.approve".equals(item.action())).count());
    }

    private MemoryStore memory() {
        MemoryStore store = new MemoryStore();
        store.permissions.put(submitter, Set.of("contract:submit"));
        store.permissions.put(approver, Set.of("approval:decide"));
        store.permissions.put(stranger, Set.of());
        store.contracts.put(contract, "draft");
        store.contractTenants.put(contract, tenant);
        return store;
    }

    private static ApprovalService service(MemoryStore store) {
        return new ApprovalService(store, new ImmediateTransactions());
    }

    private static AuthenticatedUser user(UUID userId, UUID tenantId) {
        return new AuthenticatedUser(userId, tenantId, "user");
    }

    private static final class ImmediateTransactions implements PlatformTransactionManager {
        @Override
        public TransactionStatus getTransaction(TransactionDefinition definition) {
            return new SimpleTransactionStatus();
        }

        @Override
        public void commit(TransactionStatus status) {
        }

        @Override
        public void rollback(TransactionStatus status) {
        }
    }

    private static final class MemoryStore implements ApprovalStore {
        private final Object lock = new Object();
        private final Map<UUID, ApprovalTask> tasks = new HashMap<>();
        private final List<StoredAudit> auditRows = new ArrayList<>();
        private final Map<UUID, Set<String>> permissions = new HashMap<>();
        private final Map<UUID, String> contracts = new HashMap<>();
        private final Map<UUID, UUID> contractTenants = new HashMap<>();
        private final Map<UUID, List<String>> executionEvents = new HashMap<>();
        private final Map<UUID, String> executionStates = new HashMap<>();
        private UUID tenant;

        @Override
        public void applyTenant(UUID tenantId) {
            tenant = tenantId;
        }

        @Override
        public boolean hasPermission(UUID userId, String code) {
            return permissions.getOrDefault(userId, Set.of()).contains(code);
        }

        @Override
        public Optional<String> contractStatus(UUID contractId) {
            if (!tenant.equals(contractTenants.get(contractId))) {
                return Optional.empty();
            }
            return Optional.ofNullable(contracts.get(contractId));
        }

        @Override
        public boolean transitionContract(UUID contractId, String from, String to, UUID actor) {
            synchronized (lock) {
                if (!tenant.equals(contractTenants.get(contractId)) || !from.equals(contracts.get(contractId))) {
                    return false;
                }
                contracts.put(contractId, to);
                return true;
            }
        }

        @Override
        public boolean conversationOwned(UUID conversationId, UUID userId) {
            return false;
        }

        @Override
        public void insertPending(ApprovalTask task) {
            synchronized (lock) {
                boolean exists = tasks.values().stream().anyMatch(item ->
                        item.tenantId().equals(tenant) && item.contractId().equals(task.contractId())
                                && "pending".equals(item.status()));
                if (exists) {
                    throw new ApprovalException(HttpStatus.CONFLICT, "该合同已有待审批任务");
                }
                tasks.put(task.id(), task);
            }
        }

        @Override
        public Optional<ApprovalTask> find(UUID approvalId) {
            ApprovalTask task = tasks.get(approvalId);
            if (task == null || !task.tenantId().equals(tenant)) {
                return Optional.empty();
            }
            return Optional.of(task);
        }

        @Override
        public List<ApprovalTask> listPending() {
            return tasks.values().stream()
                    .filter(item -> item.tenantId().equals(tenant) && "pending".equals(item.status()))
                    .toList();
        }

        @Override
        public List<ApprovalViews.ApprovalCenterView> listCenter() {
            return List.of();
        }

        @Override
        public boolean decide(UUID approvalId, int version, String status, String decision, UUID actor, String reason) {
            synchronized (lock) {
                ApprovalTask current = tasks.get(approvalId);
                if (current == null || !current.tenantId().equals(tenant)
                        || !"pending".equals(current.status()) || current.version() != version) {
                    return false;
                }
                tasks.put(approvalId, new ApprovalTask(
                        current.id(), current.tenantId(), current.contractId(), current.conversationId(),
                        current.threadId(), status, decision, reason, current.requestedBy(), actor,
                        version + 1, current.createdAt(), Instant.now(),
                        current.fileId(), current.versionId(), current.reviewResult()));
                return true;
            }
        }

        @Override
        public boolean recordReview(UUID approvalId, String reviewJson) {
            ApprovalTask current = tasks.get(approvalId);
            if (current == null || !current.tenantId().equals(tenant)) {
                return false;
            }
            if (current.reviewResult() != null) {
                return true;
            }
            tasks.put(approvalId, new ApprovalTask(
                    current.id(), current.tenantId(), current.contractId(), current.conversationId(),
                    current.threadId(), current.status(), current.decision(), current.reason(),
                    current.requestedBy(), current.decidedBy(), current.version(), current.createdAt(),
                    current.decidedAt(), current.fileId(), current.versionId(), reviewJson));
            return true;
        }

        @Override
        public boolean appendExecutionEvent(UUID approvalId, String event, String state) {
            ApprovalTask task = tasks.get(approvalId);
            if (task == null || !task.tenantId().equals(tenant)) {
                return false;
            }
            executionEvents.computeIfAbsent(approvalId, ignored -> new ArrayList<>()).add(event);
            executionStates.put(approvalId, state);
            return true;
        }

        @Override
        public void audit(UUID auditId, UUID approvalId, UUID actor, String action, String detail) {
            auditRows.add(new StoredAudit(tenant, new AuditView(auditId, actor, action, detail, Instant.now()), approvalId));
        }

        @Override
        public List<AuditView> audits(UUID approvalId) {
            return auditRows.stream()
                    .filter(item -> item.tenant.equals(tenant) && item.approvalId.equals(approvalId))
                    .map(item -> item.view)
                    .toList();
        }
    }

    private record StoredAudit(UUID tenant, AuditView view, UUID approvalId) {
    }
}
