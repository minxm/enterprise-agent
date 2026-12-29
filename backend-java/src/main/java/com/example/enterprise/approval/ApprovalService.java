package com.example.enterprise.approval;

import com.example.enterprise.approval.ApprovalViews.ApprovalView;
import com.example.enterprise.approval.ApprovalViews.ApprovalCenterView;
import com.example.enterprise.approval.ApprovalViews.AuditView;
import com.example.enterprise.approval.ApprovalViews.InternalApproval;
import com.example.enterprise.auth.AuthenticatedUser;
import com.example.enterprise.knowledge.ContractKnowledgeService;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.time.Instant;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.context.annotation.Profile;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

@Service
@Profile({"dev", "prod"})
public class ApprovalService {

    static final String SUBMIT = "contract:submit";
    static final String DECIDE = "approval:decide";
    static final String SINGLE = "single";
    /** Stored in the insert-only approval.create audit detail, written in the same transaction. */
    static final String MULTI_AGENT = "multi_agent";

    private final ApprovalStore store;
    private final TransactionTemplate transactions;
    private final KnowledgeGate knowledge;
    private final ObjectMapper json = new ObjectMapper();

    public ApprovalService(JdbcTemplate jdbc, PlatformTransactionManager transactions) {
        this(new JdbcApprovalStore(jdbc), transactions, null);
    }

    @org.springframework.beans.factory.annotation.Autowired
    public ApprovalService(
            JdbcTemplate jdbc,
            PlatformTransactionManager transactions,
            ContractKnowledgeService knowledge) {
        this(new JdbcApprovalStore(jdbc), transactions, (user, contractId, fileId) -> {
            if (!"ready".equals(knowledge.status(user, contractId, fileId).knowledgeStatus())) {
                throw new ApprovalException(HttpStatus.CONFLICT, "知识入库尚未完成");
            }
        });
    }

    ApprovalService(ApprovalStore store, PlatformTransactionManager transactions) {
        this(store, transactions, null);
    }

    ApprovalService(ApprovalStore store, PlatformTransactionManager transactions, KnowledgeGate knowledge) {
        this.store = store;
        this.transactions = new TransactionTemplate(transactions);
        this.knowledge = knowledge;
    }

    public ApprovalView create(AuthenticatedUser user, UUID contractId, UUID conversationId) {
        if (contractId == null) {
            throw new ApprovalException(HttpStatus.BAD_REQUEST, "合同不能为空");
        }
        return inTenant(user, () -> {
            require(user, SUBMIT);
            if (conversationId != null && !store.conversationOwned(conversationId, user.userId())) {
                throw new ApprovalException(HttpStatus.NOT_FOUND, "会话不存在");
            }
            String status = store.contractStatus(contractId)
                    .orElseThrow(() -> new ApprovalException(HttpStatus.NOT_FOUND, "合同不存在"));
            if (!"draft".equals(status) && !"rejected".equals(status)) {
                throw new ApprovalException(HttpStatus.CONFLICT, "合同当前不能提交审批");
            }
            ApprovalTask task = new ApprovalTask(
                    UUID.randomUUID(),
                    user.tenantId(),
                    contractId,
                    conversationId,
                    UUID.randomUUID(),
                    "pending",
                    null,
                    null,
                    user.userId(),
                    null,
                    0,
                    Instant.now(),
                    null,
                    null,
                    null,
                    null);
            store.insertPending(task);
            if (!store.transitionContract(contractId, status, "pending_review", user.userId())) {
                throw new ApprovalException(HttpStatus.CONFLICT, "合同状态已变化");
            }
            audit(task.id(), user.userId(), "approval.create", detail(task, null));
            return store.find(task.id()).orElseThrow().view();
        });
    }

    public ApprovalView createBound(AuthenticatedUser user, UUID contractId, UUID fileId, UUID versionId) {
        return createBound(user, contractId, fileId, versionId, SINGLE);
    }

    public ApprovalView createBound(
            AuthenticatedUser user, UUID contractId, UUID fileId, UUID versionId, String reviewMode) {
        if (contractId == null || fileId == null || versionId == null) {
            throw new ApprovalException(HttpStatus.BAD_REQUEST, "合同文件版本不能为空");
        }
        if (!SINGLE.equals(reviewMode) && !MULTI_AGENT.equals(reviewMode)) {
            throw new ApprovalException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        return inTenant(user, () -> {
            require(user, SUBMIT);
            if (knowledge != null) {
                knowledge.requireReady(user, contractId, fileId);
            }
            String status = store.contractStatus(contractId)
                    .orElseThrow(() -> new ApprovalException(HttpStatus.NOT_FOUND, "合同不存在"));
            if (!"draft".equals(status) && !"rejected".equals(status)) {
                throw new ApprovalException(HttpStatus.CONFLICT, "合同当前不能提交审批");
            }
            ApprovalTask task = new ApprovalTask(
                    UUID.randomUUID(),
                    user.tenantId(),
                    contractId,
                    null,
                    UUID.randomUUID(),
                    "pending",
                    null,
                    null,
                    user.userId(),
                    null,
                    0,
                    Instant.now(),
                    null,
                    fileId,
                    versionId,
                    null);
            store.insertPending(task);
            if (!store.transitionContract(contractId, status, "pending_review", user.userId())) {
                throw new ApprovalException(HttpStatus.CONFLICT, "合同状态已变化");
            }
            audit(task.id(), user.userId(), "approval.create", detail(task, null, reviewMode));
            return store.find(task.id()).orElseThrow().view();
        });
    }

    public void recordReviewEvent(AuthenticatedUser user, UUID approvalId, String events) {
        persistAgentEvents(user, approvalId, events, true);
    }

    public void recordWorkflowEvents(AuthenticatedUser user, UUID approvalId, String events) {
        persistAgentEvents(user, approvalId, events, false);
    }

    private void persistAgentEvents(AuthenticatedUser user, UUID approvalId, String events, boolean requireReport) {
        String review = reviewEvent(events);
        List<String> names = eventNames(events);
        inTenant(user, () -> {
            ApprovalTask task = store.find(approvalId)
                    .orElseThrow(() -> new ApprovalException(HttpStatus.NOT_FOUND, "审批任务不存在"));
            if (review == null) {
                if (requireReport && task.fileId() != null && !hasPersistedReport(task.reviewResult())) {
                    throw new ApprovalException(HttpStatus.BAD_GATEWAY, "没有收到合同审查结果");
                }
            } else {
                if (!reviewMatches(task, review)) {
                    throw new ApprovalException(HttpStatus.CONFLICT, "审查结果与合同文件不一致");
                }
                if (!store.recordReview(approvalId, review)) {
                    throw new ApprovalException(HttpStatus.CONFLICT, "审查结果与合同文件不一致");
                }
            }
            for (String name : names) {
                if ("run_started".equals(name)) {
                    continue;
                }
                String state = executionState(name);
                if (state != null && !store.appendExecutionEvent(approvalId, name, state)) {
                    throw new ApprovalException(HttpStatus.CONFLICT, "审批任务不存在");
                }
            }
            return null;
        });
    }

    public void recordExecutionStarted(AuthenticatedUser user, UUID approvalId) {
        recordExecutionEvent(user, approvalId, "run_started", "running");
    }

    public void recordExecutionFailed(AuthenticatedUser user, UUID approvalId) {
        recordExecutionEvent(user, approvalId, "run_failed", "failed");
    }

    public void recordExecutionResumeFailed(AuthenticatedUser user, UUID approvalId) {
        recordExecutionEvent(user, approvalId, "resume_failed", "resume_failed");
    }

    private void recordExecutionEvent(AuthenticatedUser user, UUID approvalId, String event, String state) {
        inTenant(user, () -> {
            ApprovalTask task = visible(user, approvalId);
            if (!task.requestedBy().equals(user.userId())) {
                throw new ApprovalException(HttpStatus.FORBIDDEN, "无权更新该审批流程");
            }
            if ("run_started".equals(event) && !"pending".equals(task.status())) {
                throw new ApprovalException(HttpStatus.CONFLICT, "审批任务不在待处理状态");
            }
            if ("resume_failed".equals(event)
                    && !"approved".equals(task.status()) && !"rejected".equals(task.status())) {
                throw new ApprovalException(HttpStatus.CONFLICT, "审批尚未完成");
            }
            if (!store.appendExecutionEvent(approvalId, event, state)) {
                throw new ApprovalException(HttpStatus.NOT_FOUND, "审批任务不存在");
            }
            return null;
        });
    }

    public List<ApprovalView> listPending(AuthenticatedUser user) {
        return inTenant(user, () -> {
            require(user, DECIDE);
            return store.listPending().stream().map(ApprovalTask::view).toList();
        });
    }

    public List<ApprovalCenterView> listCenter(AuthenticatedUser user) {
        return inTenant(user, () -> {
            require(user, DECIDE);
            return store.listCenter();
        });
    }

    public ApprovalView get(AuthenticatedUser user, UUID approvalId) {
        return inTenant(user, () -> {
            requireReader(user);
            return visible(user, approvalId).view();
        });
    }

    public List<AuditView> audits(AuthenticatedUser user, UUID approvalId) {
        return inTenant(user, () -> {
            requireReader(user);
            visible(user, approvalId);
            return store.audits(approvalId);
        });
    }

    public ApprovalView approve(AuthenticatedUser user, UUID approvalId, int version, String reason) {
        return decide(user, approvalId, version, "approved", "approval.approve", cleanReason(reason, false));
    }

    public ApprovalView reject(AuthenticatedUser user, UUID approvalId, int version, String reason) {
        String text = cleanReason(reason, true);
        if (text == null) {
            throw new ApprovalException(HttpStatus.BAD_REQUEST, "驳回必须填写原因");
        }
        return decide(user, approvalId, version, "rejected", "approval.reject", text);
    }

    public ApprovalView requireRunnable(AuthenticatedUser user, UUID approvalId) {
        return inTenant(user, () -> {
            require(user, SUBMIT);
            ApprovalTask task = visible(user, approvalId);
            if (!task.requestedBy().equals(user.userId())) {
                throw new ApprovalException(HttpStatus.FORBIDDEN, "无权发起该审批流程");
            }
            if (!"pending".equals(task.status())) {
                throw new ApprovalException(HttpStatus.CONFLICT, "审批任务不在待处理状态");
            }
            if (task.fileId() != null && knowledge != null) {
                knowledge.requireReady(user, task.contractId(), task.fileId());
            }
            return task.view();
        });
    }

    public ApprovalView requireDecided(AuthenticatedUser user, UUID approvalId) {
        return inTenant(user, () -> {
            requireReader(user);
            ApprovalTask task = visible(user, approvalId);
            if (!"approved".equals(task.status()) && !"rejected".equals(task.status())) {
                throw new ApprovalException(HttpStatus.CONFLICT, "审批尚未完成");
            }
            return task.view();
        });
    }

    public InternalApproval internal(UUID tenantId, UUID approvalId) {
        if (tenantId == null || approvalId == null) {
            throw new ApprovalException(HttpStatus.NOT_FOUND, "审批任务不存在");
        }
        return transactions.execute(status -> {
            store.applyTenant(tenantId);
            ApprovalTask task = store.find(approvalId)
                    .orElseThrow(() -> new ApprovalException(HttpStatus.NOT_FOUND, "审批任务不存在"));
            InternalApproval view = task.internal();
            return multiAgent(task) ? view.withReviewMode(MULTI_AGENT) : view;
        });
    }

    public boolean isMultiAgent(AuthenticatedUser user, UUID approvalId) {
        return Boolean.TRUE.equals(inTenant(user, () -> multiAgent(visible(user, approvalId))));
    }

    private boolean multiAgent(ApprovalTask task) {
        if (task.fileId() == null) {
            return false;
        }
        for (AuditView entry : store.audits(task.id())) {
            if (!"approval.create".equals(entry.action()) || entry.detail() == null) {
                continue;
            }
            try {
                return MULTI_AGENT.equals(json.readTree(entry.detail()).path("reviewMode").asText());
            } catch (JsonProcessingException exception) {
                throw new ApprovalException(HttpStatus.INTERNAL_SERVER_ERROR, "审批审计读取失败");
            }
        }
        return false;
    }

    private ApprovalView decide(AuthenticatedUser user, UUID approvalId, int version, String target, String action, String reason) {
        if (version < 0) {
            throw new ApprovalException(HttpStatus.BAD_REQUEST, "请求参数不合法");
        }
        return inTenant(user, () -> {
            require(user, DECIDE);
            ApprovalTask current = store.find(approvalId)
                    .orElseThrow(() -> new ApprovalException(HttpStatus.NOT_FOUND, "审批任务不存在"));
            if (!"pending".equals(current.status()) || current.version() != version) {
                throw new ApprovalException(HttpStatus.CONFLICT, "审批任务已被处理");
            }
            String contractTarget = "approved".equals(target) ? "approved" : "rejected";
            if (!store.decide(approvalId, version, target, target, user.userId(), reason)) {
                throw new ApprovalException(HttpStatus.CONFLICT, "审批任务已被处理");
            }
            if (!store.transitionContract(current.contractId(), "pending_review", contractTarget, user.userId())) {
                throw new ApprovalException(HttpStatus.CONFLICT, "合同状态已变化");
            }
            audit(approvalId, user.userId(), action, detail(current, reason));
            return store.find(approvalId).orElseThrow().view();
        });
    }

    private ApprovalTask visible(AuthenticatedUser user, UUID approvalId) {
        ApprovalTask task = store.find(approvalId)
                .orElseThrow(() -> new ApprovalException(HttpStatus.NOT_FOUND, "审批任务不存在"));
        boolean decider = store.hasPermission(user.userId(), DECIDE);
        boolean owner = task.requestedBy().equals(user.userId()) && store.hasPermission(user.userId(), SUBMIT);
        if (!decider && !owner) {
            throw new ApprovalException(HttpStatus.FORBIDDEN, "无权查看审批任务");
        }
        return task;
    }

    private void require(AuthenticatedUser user, String permission) {
        if (!store.hasPermission(user.userId(), permission)) {
            throw new ApprovalException(HttpStatus.FORBIDDEN, "无权执行该操作");
        }
    }

    private void requireReader(AuthenticatedUser user) {
        if (!store.hasPermission(user.userId(), DECIDE) && !store.hasPermission(user.userId(), SUBMIT)) {
            throw new ApprovalException(HttpStatus.FORBIDDEN, "无权执行该操作");
        }
    }

    private void audit(UUID approvalId, UUID actor, String action, String detail) {
        store.audit(UUID.randomUUID(), approvalId, actor, action, detail);
    }

    private String detail(ApprovalTask task, String reason) {
        return detail(task, reason, SINGLE);
    }

    private String detail(ApprovalTask task, String reason, String reviewMode) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("contractId", task.contractId().toString());
        body.put("version", task.version());
        if (task.fileId() != null) {
            body.put("fileId", task.fileId().toString());
        }
        if (task.versionId() != null) {
            body.put("versionId", task.versionId().toString());
        }
        if (reason != null) {
            body.put("reason", reason);
        }
        if (MULTI_AGENT.equals(reviewMode)) {
            body.put("reviewMode", MULTI_AGENT);
        }
        try {
            return json.writeValueAsString(body);
        } catch (JsonProcessingException exception) {
            throw new ApprovalException(HttpStatus.INTERNAL_SERVER_ERROR, "审批审计写入失败");
        }
    }

    private static String cleanReason(String reason, boolean required) {
        if (reason == null || reason.isBlank()) {
            return required ? null : null;
        }
        String text = reason.trim();
        if (text.length() > 1000) {
            throw new ApprovalException(HttpStatus.BAD_REQUEST, "审批意见过长");
        }
        return text;
    }

    private boolean reviewMatches(ApprovalTask task, String review) {
        try {
            JsonNode node = json.readTree(review);
            if (!node.isObject() || !"ingested_document".equals(node.path("source").asText())) {
                return false;
            }
            if (task.fileId() != null && !task.fileId().toString().equals(node.path("fileId").asText())) {
                return false;
            }
            if (task.versionId() != null && !task.versionId().toString().equals(node.path("versionId").asText())) {
                return false;
            }
            return task.contractId().toString().equals(node.path("contractId").asText());
        } catch (JsonProcessingException exception) {
            return false;
        }
    }

    private boolean hasPersistedReport(String reviewResult) {
        if (reviewResult == null) {
            return false;
        }
        try {
            JsonNode node = json.readTree(reviewResult);
            return node != null && node.isObject() && "ingested_document".equals(node.path("source").asText());
        } catch (JsonProcessingException exception) {
            return false;
        }
    }

    private static String executionState(String event) {
        return switch (event) {
            case "review_ready" -> "review_ready";
            case "approval_required" -> "waiting_for_approval";
            case "run_resumed" -> "resuming";
            case "approval_completed" -> "decision_recorded";
            case "run_completed" -> "completed";
            default -> null;
        };
    }

    private static List<String> eventNames(String events) {
        if (events == null || events.isBlank()) {
            return List.of();
        }
        List<String> result = new java.util.ArrayList<>();
        String eventName = null;
        for (String raw : events.split("\\R", -1)) {
            if (raw.isEmpty()) {
                if (isPersistedAgentEvent(eventName)) {
                    result.add(eventName);
                }
                eventName = null;
            } else if (raw.startsWith("event:")) {
                eventName = raw.substring("event:".length()).trim();
            }
        }
        if (isPersistedAgentEvent(eventName)) {
            result.add(eventName);
        }
        return List.copyOf(result);
    }

    private static boolean isPersistedAgentEvent(String event) {
        return "run_started".equals(event)
                || "review_ready".equals(event)
                || "approval_required".equals(event)
                || "run_resumed".equals(event)
                || "approval_completed".equals(event)
                || "run_completed".equals(event)
                || "resume_failed".equals(event);
    }

    private static String reviewEvent(String events) {
        if (events == null || events.isBlank()) {
            return null;
        }
        String eventName = null;
        StringBuilder data = new StringBuilder();
        for (String raw : events.split("\\R", -1)) {
            if (raw.isEmpty()) {
                if ("review_ready".equals(eventName)) {
                    return data.isEmpty() ? null : data.toString();
                }
                eventName = null;
                data.setLength(0);
                continue;
            }
            if (raw.startsWith(":")) {
                continue;
            }
            if (raw.startsWith("event:")) {
                eventName = raw.substring("event:".length()).trim();
                data.setLength(0);
            } else if ("review_ready".equals(eventName) && raw.startsWith("data:")) {
                if (!data.isEmpty()) {
                    data.append('\n');
                }
                String value = raw.substring("data:".length());
                data.append(value.startsWith(" ") ? value.substring(1) : value);
            }
        }
        return "review_ready".equals(eventName) && !data.isEmpty() ? data.toString() : null;
    }

    private <T> T inTenant(AuthenticatedUser user, java.util.function.Supplier<T> work) {
        if (user == null || user.userId() == null || user.tenantId() == null) {
            throw new ApprovalException(HttpStatus.UNAUTHORIZED, "未认证");
        }
        return transactions.execute(status -> {
            store.applyTenant(user.tenantId());
            return work.get();
        });
    }

    @FunctionalInterface
    interface KnowledgeGate {
        void requireReady(AuthenticatedUser user, UUID contractId, UUID fileId);
    }
}
