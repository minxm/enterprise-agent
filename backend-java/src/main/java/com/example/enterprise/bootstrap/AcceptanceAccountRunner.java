package com.example.enterprise.bootstrap;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.boot.ApplicationArguments;
import org.springframework.boot.ApplicationRunner;
import org.springframework.boot.SpringApplication;
import org.springframework.context.ConfigurableApplicationContext;
import org.springframework.context.annotation.Profile;
import org.springframework.core.env.Environment;
import org.springframework.stereotype.Component;

import java.io.Console;

@Component
@Profile("bootstrap-account & !dev & !prod & !migrate")
public class AcceptanceAccountRunner implements ApplicationRunner {

    private static final Logger log = LoggerFactory.getLogger(AcceptanceAccountRunner.class);

    private final AcceptanceAccountInitializer initializer;
    private final Environment environment;
    private final ConfigurableApplicationContext context;

    public AcceptanceAccountRunner(
            AcceptanceAccountInitializer initializer,
            Environment environment,
            ConfigurableApplicationContext context) {
        this.initializer = initializer;
        this.environment = environment;
        this.context = context;
    }

    @Override
    public void run(ApplicationArguments args) {
        int code = execute(environment, args, System.console());
        int status = SpringApplication.exit(context, () -> code);
        System.exit(status);
    }

    public int execute(Environment environment, ApplicationArguments arguments, Console console) {
        FailureDiagnostics.reset();
        try {
            BootstrapProfileGuard.requireExclusive(environment);
            BootstrapProfileGuard.rejectPasswordArguments(arguments);
            FailureDiagnostics.enter(FailureDiagnostics.CONSOLE_INPUT);
            AccountRequest request = AcceptanceAccountConsole.read(AcceptanceAccountConsole.require(console));
            try {
                return executeRequest(environment, arguments, request);
            } finally {
                request.wipe();
            }
        } catch (RuntimeException exception) {
            logFailure(exception);
            return 1;
        } finally {
            FailureDiagnostics.reset();
        }
    }

    public int executeRequest(Environment environment, ApplicationArguments arguments, AccountRequest request) {
        FailureDiagnostics.reset();
        try {
            BootstrapProfileGuard.requireExclusive(environment);
            BootstrapProfileGuard.rejectPasswordArguments(arguments);
            FailureDiagnostics.enter(FailureDiagnostics.TRANSACTION);
            BootstrapResult result = initializer.initialize(request);
            if (result.created()) {
                log.info(
                        "验收账号已创建 tenantCode={} loginName={} userId={} role=tenant_admin",
                        result.tenantCode(),
                        result.loginName(),
                        result.userId());
            } else {
                log.info("租户编码或登录名已存在，未写入数据，未修改密码");
            }
            return 0;
        } catch (RuntimeException exception) {
            logFailure(exception);
            return 1;
        } finally {
            request.wipe();
        }
    }

    static String safeMessage(RuntimeException exception) {
        return FailureDiagnostics.safeMessage(exception);
    }

    private void logFailure(RuntimeException exception) {
        log.error(FailureDiagnostics.line(exception));
    }
}
