package com.example.enterprise.config;

/**
 * Explicit memory authorization mode.
 *
 * legacy keeps the pre-grant GUC ticket path and is the committed production
 * selection until a deployment sets grant. grant never falls back to legacy.
 */
public enum MemoryAuthorizationMode {
    LEGACY,
    GRANT
}
