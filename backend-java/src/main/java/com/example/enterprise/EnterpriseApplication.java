package com.example.enterprise;

import com.example.enterprise.bootstrap.BootstrapProfileGuard;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.boot.autoconfigure.security.servlet.UserDetailsServiceAutoConfiguration;

@SpringBootApplication(exclude = UserDetailsServiceAutoConfiguration.class)
public class EnterpriseApplication {
    public static void main(String[] args) {
        if (BootstrapProfileGuard.requestedOnBusinessEntry(args, System.getenv("SPRING_PROFILES_ACTIVE"))) {
            System.err.println("验收账号初始化不能从业务应用入口启动");
            System.exit(2);
        }
        SpringApplication.run(EnterpriseApplication.class, args);
    }
}
