package com.example.enterprise.approval;

import com.example.enterprise.auth.AuthenticatedUser;
import com.example.enterprise.config.AgentServiceProperties;
import com.example.enterprise.config.RestClientConfig;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.sun.net.httpserver.HttpServer;
import java.io.OutputStream;
import java.math.BigDecimal;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.springframework.transaction.support.TransactionTemplate;
import org.springframework.web.client.RestClient;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * Java persists the decision, then a separate Python process resumes the same checkpoint.
 */
@EnabledIfEnvironmentVariable(named = "APPROVAL_IT_JDBC_URL", matches = "jdbc:postgresql://127\\.0\\.0\\.1:55630/it_day108_approval")
class ApprovalLoopTest {

    private static final int PYTHON_PORT = 18188;
    private static final String TOKEN = "day108-loop-internal-token";

    @Test
    void javaDecisionResumesTheSameGraphAcrossAPythonRestart() throws Exception {
        String dsn = System.getenv("APPROVAL_IT_CHECKPOINT_DSN");
        if (dsn == null || !dsn.contains("@127.0.0.1:55630/") || !dsn.contains("/it_day108_approval")
                || dsn.contains(":5432") || dsn.contains("enterprise")) {
            throw new IllegalStateException("审批闭环测试拒绝非隔离检查点");
        }
        DriverManagerDataSource dataSource = new DriverManagerDataSource(
                System.getenv("APPROVAL_IT_JDBC_URL"),
                System.getenv("APPROVAL_IT_USER"),
                System.getenv("APPROVAL_IT_PASSWORD"));
        dataSource.setDriverClassName("org.postgresql.Driver");
        JdbcTemplate jdbc = new JdbcTemplate(dataSource);
        ApprovalService service = new ApprovalService(jdbc, new DataSourceTransactionManager(dataSource));

        UUID tenant = UUID.randomUUID();
        UUID submitter = UUID.randomUUID();
        UUID approver = UUID.randomUUID();
        UUID approvedContract = UUID.randomUUID();
        UUID rejectedContract = UUID.randomUUID();
        ApprovalPersistenceTestSupport.seed(jdbc, tenant, submitter, approver, approvedContract, rejectedContract);

        Set<String> tickets = ConcurrentHashMap.newKeySet();
        AtomicInteger sequence = new AtomicInteger();
        HttpServer javaApi = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        javaApi.createContext("/internal/v1/approval-tasks/", exchange -> {
            String ticket = exchange.getRequestHeaders().getFirst("X-Actor-Ticket");
            String presented = exchange.getRequestHeaders().getFirst("X-Agent-Token");
            if (!TOKEN.equals(presented) || ticket == null || !tickets.remove(ticket)) {
                byte[] denied = "{\"code\":401,\"message\":\"未认证\",\"data\":null}".getBytes(StandardCharsets.UTF_8);
                exchange.sendResponseHeaders(401, denied.length);
                try (OutputStream output = exchange.getResponseBody()) {
                    output.write(denied);
                }
                return;
            }
            String path = exchange.getRequestURI().getPath();
            UUID approvalId = UUID.fromString(path.substring(path.lastIndexOf('/') + 1));
            ApprovalViews.InternalApproval task = service.internal(tenant, approvalId);
            ObjectNode data = new ObjectMapper().createObjectNode();
            data.put("approvalId", task.approvalId().toString());
            data.put("tenantId", task.tenantId().toString());
            data.put("contractId", task.contractId().toString());
            data.put("threadId", task.threadId().toString());
            data.put("status", task.status());
            if (task.decision() == null) {
                data.putNull("decision");
            } else {
                data.put("decision", task.decision());
            }
            data.put("version", task.version());
            data.put("requestedBy", task.requestedBy().toString());
            byte[] payload = ("{\"code\":200,\"message\":\"success\",\"data\":" + data + "}").getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().add("Content-Type", "application/json");
            exchange.sendResponseHeaders(200, payload.length);
            try (OutputStream output = exchange.getResponseBody()) {
                output.write(payload);
            }
        });
        javaApi.start();
        Process python = null;
        Path log = Files.createTempFile("day108-review-", ".log");
        try {
            AuthenticatedUser owner = new AuthenticatedUser(submitter, tenant, "owner");
            AuthenticatedUser decider = new AuthenticatedUser(approver, tenant, "approver");
            ApprovalViews.ApprovalView pending = service.create(owner, approvedContract, null);
            String threadId = threadId(jdbc, tenant, pending.approvalId());
            HttpApprovalNotifier notifier = notifier(javaApi.getAddress().getPort(), tickets, sequence);

            python = startPython(dsn, javaApi.getAddress().getPort(), log);
            String started = notifier.start(tenant, submitter, pending.approvalId());
            assertTrue(started.contains("event: approval_required"));
            assertFalse(started.contains(threadId));
            stopPython(python);
            python = null;

            ApprovalViews.ApprovalView approved = service.approve(decider, pending.approvalId(), 0, "同意");
            assertEquals("approved", approved.status());
            python = startPython(dsn, javaApi.getAddress().getPort(), log);
            String resumed = notifier.resume(tenant, submitter, pending.approvalId());
            String replayed = notifier.resume(tenant, submitter, pending.approvalId());
            assertTrue(resumed.contains("\"outcome\":\"approval_approved\""));
            assertTrue(resumed.contains("\"applied\":1"));
            assertTrue(replayed.contains("\"applied\":1"));
            assertFalse(resumed.contains(threadId));
            assertEquals("approved", ApprovalPersistenceTestSupport.status(jdbc, tenant, approvedContract));

            ApprovalViews.ApprovalView rejection = service.create(owner, rejectedContract, null);
            String rejectionStart = notifier.start(tenant, submitter, rejection.approvalId());
            assertTrue(rejectionStart.contains("event: approval_required"));
            service.reject(decider, rejection.approvalId(), 0, "账期过长");
            String rejected = notifier.resume(tenant, submitter, rejection.approvalId());
            assertTrue(rejected.contains("\"outcome\":\"approval_rejected\""));
            assertTrue(rejected.contains("\"branch\":\"rejected\""));
            assertEquals("rejected", ApprovalPersistenceTestSupport.status(jdbc, tenant, rejectedContract));
        } catch (RuntimeException | AssertionError exception) {
            String detail = Files.exists(log)
                    ? Files.readString(log).replaceAll("postgres(?:ql)?://\\S+", "postgresql://redacted")
                    : "";
            throw new AssertionError(exception.getMessage() + "\n" + detail, exception);
        } finally {
            stopPython(python);
            javaApi.stop(0);
        }
    }

    private static HttpApprovalNotifier notifier(int javaPort, Set<String> tickets, AtomicInteger sequence) {
        AgentServiceProperties properties = new AgentServiceProperties();
        properties.setBaseUrl("http://127.0.0.1:" + PYTHON_PORT);
        properties.setHealthPath("/api/v1/health");
        properties.setInternalToken(TOKEN);
        RestClient client = RestClientConfig.create(
                "http://127.0.0.1:" + PYTHON_PORT, Duration.ofSeconds(3), Duration.ofSeconds(20));
        return new HttpApprovalNotifier(client, properties, (tenantId, actorId) -> {
            String ticket = "day108-loop-ticket-" + sequence.incrementAndGet() + "-aaaa";
            tickets.add(ticket);
            return ticket;
        });
    }

    private static Process startPython(String dsn, int javaPort, Path log) throws Exception {
        Path module = Path.of("").toAbsolutePath();
        Path root = "backend-java".equals(module.getFileName().toString()) ? module.getParent() : module;
        Path pythonHome = root.resolve("agent-python");
        String executable = System.getenv("APPROVAL_IT_PYTHON");
        if (executable == null || executable.isBlank()) {
            executable = pythonHome.resolve(".venv").resolve("Scripts").resolve("python.exe").toString();
        }
        ProcessBuilder builder = new ProcessBuilder(
                executable, pythonHome.resolve("tests").resolve("day108_review_server.py").toString());
        builder.directory(pythonHome.toFile());
        builder.redirectErrorStream(true);
        builder.redirectOutput(log.toFile());
        var env = builder.environment();
        for (String key : List.of(
                "POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_DB", "POSTGRES_PASSWORD",
                "BUSINESS_APP_PASSWORD", "BUSINESS_MIGRATOR_PASSWORD", "AGENT_APP_PASSWORD",
                "AGENT_MIGRATOR_PASSWORD", "REDIS_HOST", "REDIS_PORT", "REDIS_PASSWORD",
                "INTEGRATION_ENV_FILE")) {
            env.remove(key);
        }
        env.put("AGENT_DISABLE_DOTENV", "1");
        env.put("APPROVAL_CHECKPOINT_DSN", dsn);
        env.put("JAVA_BASE_URL", "http://127.0.0.1:" + javaPort);
        env.put("AGENT_INTERNAL_TOKEN", TOKEN);
        env.put("APPROVAL_REVIEW_PORT", Integer.toString(PYTHON_PORT));
        Process process = builder.start();
        for (int attempt = 0; attempt < 50; attempt++) {
            if (!process.isAlive()) {
                throw new IllegalStateException("审批 Python 进程退出 code=" + process.exitValue());
            }
            try (Socket socket = new Socket()) {
                socket.connect(new InetSocketAddress("127.0.0.1", PYTHON_PORT), 200);
                return process;
            } catch (Exception ignored) {
                Thread.sleep(200);
            }
        }
        process.destroyForcibly();
        throw new IllegalStateException("审批 Python 进程未监听");
    }

    private static void stopPython(Process process) throws Exception {
        if (process == null) {
            return;
        }
        process.destroy();
        if (!process.waitFor(5, java.util.concurrent.TimeUnit.SECONDS)) {
            process.destroyForcibly();
            process.waitFor(5, java.util.concurrent.TimeUnit.SECONDS);
        }
        for (int attempt = 0; attempt < 25; attempt++) {
            try (Socket socket = new Socket()) {
                socket.connect(new InetSocketAddress("127.0.0.1", PYTHON_PORT), 100);
                Thread.sleep(100);
            } catch (Exception ignored) {
                return;
            }
        }
    }

    private static String threadId(JdbcTemplate jdbc, UUID tenant, UUID approvalId) {
        return new TransactionTemplate(new DataSourceTransactionManager(jdbc.getDataSource())).execute(tx -> {
            jdbc.queryForObject("select set_config('app.tenant_id', ?, true)", String.class, tenant.toString());
            return jdbc.queryForObject(
                    "select thread_id::text from business.approval_task where id = ?", String.class, approvalId);
        });
    }
}
