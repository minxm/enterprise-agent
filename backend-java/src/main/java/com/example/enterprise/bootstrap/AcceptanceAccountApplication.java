package com.example.enterprise.bootstrap;

import com.example.enterprise.identity.IdentityRepository;
import com.example.enterprise.identity.IdentityService;
import com.example.enterprise.identity.PasswordHasher;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.WebApplicationType;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.boot.autoconfigure.data.redis.RedisAutoConfiguration;
import org.springframework.boot.autoconfigure.data.redis.RedisRepositoriesAutoConfiguration;
import org.springframework.boot.autoconfigure.flyway.FlywayAutoConfiguration;
import org.springframework.boot.autoconfigure.jdbc.DataSourceAutoConfiguration;
import org.springframework.boot.autoconfigure.jdbc.DataSourceTransactionManagerAutoConfiguration;
import org.springframework.boot.autoconfigure.security.servlet.SecurityAutoConfiguration;
import org.springframework.boot.autoconfigure.security.servlet.SecurityFilterAutoConfiguration;
import org.springframework.boot.autoconfigure.security.servlet.UserDetailsServiceAutoConfiguration;
import org.springframework.context.annotation.Import;

@SpringBootApplication(
        scanBasePackageClasses = AcceptanceAccountApplication.class,
        exclude = {
                DataSourceAutoConfiguration.class,
                DataSourceTransactionManagerAutoConfiguration.class,
                FlywayAutoConfiguration.class,
                RedisAutoConfiguration.class,
                RedisRepositoriesAutoConfiguration.class,
                SecurityAutoConfiguration.class,
                SecurityFilterAutoConfiguration.class,
                UserDetailsServiceAutoConfiguration.class
        })
@Import({IdentityService.class, IdentityRepository.class, PasswordHasher.class})
public class AcceptanceAccountApplication {

    public static void main(String[] args) {
        if (BootstrapProfileGuard.foreignProfile(args, System.getenv("SPRING_PROFILES_ACTIVE"))) {
            System.err.println("只能使用 bootstrap-account，不能同时使用 dev、prod 或 migrate");
            System.exit(2);
        }
        SpringApplication application = new SpringApplication(AcceptanceAccountApplication.class);
        application.setWebApplicationType(WebApplicationType.NONE);
        application.setAdditionalProfiles(BootstrapProfileGuard.PROFILE);
        application.run(args);
    }
}
