package com.example.enterprise.bootstrap;

public record DatabaseIdentity(String database, String user, boolean superuser) {

    public static void requireAccepted(DatabaseIdentity identity) {
        if (identity == null
                || !"day119_accept".equals(identity.database())
                || !"business_app".equals(identity.user())
                || identity.superuser()) {
            String database = identity == null ? "" : identity.database();
            String user = identity == null ? "" : identity.user();
            throw new BootstrapRejectedException(
                    "当前连接是 " + database + " / " + user + "，只允许 day119_accept / business_app");
        }
    }
}
