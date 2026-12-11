package com.example.enterprise.bootstrap;

import org.springframework.boot.ApplicationArguments;
import org.springframework.core.env.Environment;

import java.util.LinkedHashSet;
import java.util.Locale;
import java.util.Set;

public final class BootstrapProfileGuard {

    static final String PROFILE = "bootstrap-account";

    private BootstrapProfileGuard() {
    }

    public static boolean requestedOnBusinessEntry(String[] args, String envProfiles) {
        return profileNames(args, envProfiles).contains(PROFILE);
    }

    public static boolean foreignProfile(String[] args, String envProfiles) {
        Set<String> names = profileNames(args, envProfiles);
        names.remove(PROFILE);
        return !names.isEmpty();
    }

    public static void requireExclusive(Environment environment) {
        String[] active = environment.getActiveProfiles();
        if (active.length != 1 || !PROFILE.equals(active[0])) {
            throw new BootstrapRejectedException("只能在 bootstrap-account 下运行");
        }
    }

    public static void rejectPasswordArguments(ApplicationArguments arguments) {
        if (!arguments.getNonOptionArgs().isEmpty()) {
            throw new BootstrapRejectedException("不接受位置参数");
        }
        for (String name : arguments.getOptionNames()) {
            String lower = name.toLowerCase(Locale.ROOT);
            if ("password".equals(lower) || "passwd".equals(lower) || "pwd".equals(lower)) {
                throw new BootstrapRejectedException("不能通过参数传递密码");
            }
            if (lower.endsWith(".password") && !"spring.datasource.password".equals(lower)) {
                throw new BootstrapRejectedException("不能通过参数传递密码");
            }
        }
    }

    private static Set<String> profileNames(String[] args, String envProfiles) {
        Set<String> names = new LinkedHashSet<>();
        addProfiles(names, envProfiles);
        if (args == null) {
            return names;
        }
        for (String arg : args) {
            if (arg == null) {
                continue;
            }
            String prefix = "--spring.profiles.active=";
            if (arg.startsWith(prefix)) {
                addProfiles(names, arg.substring(prefix.length()));
            }
        }
        return names;
    }

    private static void addProfiles(Set<String> names, String raw) {
        if (raw == null || raw.isBlank()) {
            return;
        }
        for (String token : raw.split(",")) {
            String profile = token.trim();
            if (!profile.isEmpty()) {
                names.add(profile);
            }
        }
    }
}
