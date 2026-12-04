-- Day73 formal authorization draft.
-- Not applied by Flyway or by agent-python/migrations.
-- Refuses databases enterprise, day71_auth_shadow, and day72_auth_shadow.
-- Requires this session to set auth.migration_confirm = formal-authorization-draft.
-- Removing that refusal is a separate approval. It is not granted by this file.
-- Run tables are created here with the shared ledger. 008 does not create a second copy.

DO $guard$
BEGIN
    IF current_database() IN ('enterprise', 'day71_auth_shadow', 'day72_auth_shadow') THEN
        RAISE EXCEPTION 'formal authorization draft refuses database %', current_database();
    END IF;
    IF pg_catalog.current_setting('auth.migration_confirm', true) IS DISTINCT FROM 'formal-authorization-draft' THEN
        RAISE EXCEPTION 'set auth.migration_confirm = formal-authorization-draft for this session';
    END IF;
    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_roles
        WHERE rolname = current_user
          AND rolsuper
    ) THEN
        RAISE EXCEPTION 'formal authorization draft requires a superuser session';
    END IF;
END
$guard$;

DO $bundle$
BEGIN
    IF pg_catalog.current_setting('auth.phase1_bundle', true) IS DISTINCT FROM '002-005' THEN
        RAISE EXCEPTION '002, 003, 004, and 005 must run in one transaction';
    END IF;
END
$bundle$;
CREATE TABLE auth.schema_version (
    singleton pg_catalog.bool PRIMARY KEY DEFAULT true,
    version pg_catalog.int4 NOT NULL,
    CONSTRAINT schema_version_one_row CHECK (singleton),
    CONSTRAINT schema_version_positive CHECK (version >= 1)
);

CREATE TABLE auth.authorization_request (
    request_id pg_catalog.text PRIMARY KEY,
    kind pg_catalog.text NOT NULL,
    grant_id pg_catalog.uuid NOT NULL UNIQUE,
    tenant_id pg_catalog.uuid NOT NULL,
    actor_id pg_catalog.uuid NOT NULL,
    action pg_catalog.text NOT NULL,
    resource_type pg_catalog.text NOT NULL,
    resource_id pg_catalog.uuid,
    scope pg_catalog.text,
    allow_tenant_read pg_catalog.bool NOT NULL,
    allow_tenant_write pg_catalog.bool NOT NULL,
    thread_id pg_catalog.text,
    memory_id pg_catalog.uuid,
    expected_version pg_catalog.int4,
    batch_limit pg_catalog.int4,
    caller_proof_sha256 pg_catalog.text NOT NULL,
    run_id pg_catalog.uuid,
    created_at pg_catalog.timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
    status pg_catalog.text NOT NULL DEFAULT 'issued',
    terminated_at pg_catalog.timestamptz,
    revoked_at pg_catalog.timestamptz,
    CONSTRAINT authorization_request_kind CHECK (kind IN ('memory', 'run', 'expire')),
    CONSTRAINT authorization_request_status CHECK (status IN ('issued', 'consumed', 'revoked', 'terminated')),
    CONSTRAINT authorization_request_status_time CHECK (
        (status = 'issued' AND terminated_at IS NULL AND revoked_at IS NULL)
        OR (status = 'consumed' AND terminated_at IS NULL AND revoked_at IS NULL)
        OR (status = 'terminated' AND terminated_at IS NOT NULL AND revoked_at IS NULL)
        OR (status = 'revoked' AND revoked_at IS NOT NULL AND terminated_at IS NULL)
    ),
    CONSTRAINT authorization_request_batch CHECK (
        (kind = 'expire' AND batch_limit BETWEEN 1 AND 100)
        OR (kind <> 'expire' AND batch_limit IS NULL)
    ),
    CONSTRAINT authorization_request_caller_proof CHECK (caller_proof_sha256 ~ '^[0-9a-f]{64}$'),
    CONSTRAINT authorization_request_expire_actor CHECK (
        kind <> 'expire' OR (
            actor_id = auth.maintenance_actor()
            AND allow_tenant_read = false
            AND allow_tenant_write = false
            AND scope IS NULL
            AND memory_id IS NULL
            AND thread_id IS NULL
        )
    )
);

CREATE TABLE auth.authorization_grant (
    grant_id pg_catalog.uuid PRIMARY KEY,
    request_id pg_catalog.text NOT NULL UNIQUE,
    tenant_id pg_catalog.uuid NOT NULL,
    actor_id pg_catalog.uuid NOT NULL,
    action pg_catalog.text NOT NULL,
    resource_type pg_catalog.text NOT NULL,
    resource_id pg_catalog.uuid,
    scope pg_catalog.text,
    allow_tenant_read pg_catalog.bool NOT NULL,
    allow_tenant_write pg_catalog.bool NOT NULL,
    thread_id pg_catalog.text,
    memory_id pg_catalog.uuid,
    expected_version pg_catalog.int4,
    caller_proof_sha256 pg_catalog.text NOT NULL,
    expires_at pg_catalog.timestamptz NOT NULL,
    created_at pg_catalog.timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
    CONSTRAINT authorization_grant_resource CHECK (resource_type = 'memory'),
    CONSTRAINT authorization_grant_caller_proof CHECK (caller_proof_sha256 ~ '^[0-9a-f]{64}$')
);

CREATE TABLE auth.run_grant (
    grant_id pg_catalog.uuid PRIMARY KEY,
    request_id pg_catalog.text NOT NULL UNIQUE,
    tenant_id pg_catalog.uuid NOT NULL,
    actor_id pg_catalog.uuid NOT NULL,
    action pg_catalog.text NOT NULL,
    thread_id pg_catalog.text NOT NULL,
    allow_tenant_read pg_catalog.bool NOT NULL,
    allow_tenant_write pg_catalog.bool GENERATED ALWAYS AS (false) STORED,
    caller_proof_sha256 pg_catalog.text NOT NULL,
    expires_at pg_catalog.timestamptz NOT NULL,
    created_at pg_catalog.timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
    CONSTRAINT run_grant_thread CHECK (length(thread_id) > 0),
    CONSTRAINT run_grant_caller_proof CHECK (caller_proof_sha256 ~ '^[0-9a-f]{64}$'),
    CONSTRAINT run_grant_no_write CHECK (allow_tenant_write = false)
);

CREATE TABLE auth.expire_grant (
    grant_id pg_catalog.uuid PRIMARY KEY,
    request_id pg_catalog.text NOT NULL UNIQUE,
    tenant_id pg_catalog.uuid NOT NULL,
    actor_id pg_catalog.uuid NOT NULL,
    action pg_catalog.text NOT NULL DEFAULT 'memory_expire_due',
    batch_limit pg_catalog.int4 NOT NULL,
    allow_tenant_read pg_catalog.bool NOT NULL,
    allow_tenant_write pg_catalog.bool GENERATED ALWAYS AS (false) STORED,
    caller_proof_sha256 pg_catalog.text NOT NULL,
    expires_at pg_catalog.timestamptz NOT NULL,
    created_at pg_catalog.timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
    CONSTRAINT expire_grant_action CHECK (action = 'memory_expire_due'),
    CONSTRAINT expire_grant_caller_proof CHECK (caller_proof_sha256 ~ '^[0-9a-f]{64}$'),
    CONSTRAINT expire_grant_actor CHECK (actor_id = auth.maintenance_actor()),
    CONSTRAINT expire_grant_batch CHECK (batch_limit BETWEEN 1 AND 100),
    CONSTRAINT expire_grant_no_read CHECK (allow_tenant_read = false),
    CONSTRAINT expire_grant_no_write CHECK (allow_tenant_write = false)
);

CREATE TABLE auth.run_authorization (
    run_id pg_catalog.uuid PRIMARY KEY,
    request_id pg_catalog.text NOT NULL UNIQUE,
    grant_id pg_catalog.uuid NOT NULL,
    tenant_id pg_catalog.uuid NOT NULL,
    actor_id pg_catalog.uuid NOT NULL,
    action pg_catalog.text NOT NULL,
    thread_id pg_catalog.text NOT NULL,
    allow_tenant_read pg_catalog.bool NOT NULL,
    allow_tenant_write pg_catalog.bool GENERATED ALWAYS AS (false) STORED,
    issued_at pg_catalog.timestamptz NOT NULL,
    expires_at pg_catalog.timestamptz NOT NULL,
    revoked_at pg_catalog.timestamptz,
    created_at pg_catalog.timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
    created_xact pg_catalog.xid8 NOT NULL,
    CONSTRAINT run_authorization_thread CHECK (length(thread_id) > 0),
    CONSTRAINT run_authorization_no_write CHECK (allow_tenant_write = false)
);

CREATE TABLE auth.transaction_context (
    xact_id pg_catalog.xid8 PRIMARY KEY,
    grant_id pg_catalog.uuid NOT NULL,
    run_id pg_catalog.uuid,
    tenant_id pg_catalog.uuid NOT NULL,
    actor_id pg_catalog.uuid NOT NULL,
    action pg_catalog.text NOT NULL,
    resource_type pg_catalog.text NOT NULL,
    resource_id pg_catalog.uuid,
    scope pg_catalog.text,
    allow_tenant_read pg_catalog.bool NOT NULL,
    allow_tenant_write pg_catalog.bool NOT NULL,
    thread_id pg_catalog.text,
    memory_id pg_catalog.uuid,
    expected_version pg_catalog.int4,
    batch_limit pg_catalog.int4,
    applied pg_catalog.int4 NOT NULL DEFAULT 0,
    consumed_at pg_catalog.timestamptz NOT NULL,
    CONSTRAINT transaction_context_run_fk
        FOREIGN KEY (run_id) REFERENCES auth.run_authorization (run_id)
        ON DELETE RESTRICT,
    CONSTRAINT transaction_context_batch CHECK (
        (action = 'memory_expire_due' AND batch_limit BETWEEN 1 AND 100)
        OR (action <> 'memory_expire_due' AND batch_limit IS NULL)
    )
);

CREATE INDEX authorization_request_status_idx ON auth.authorization_request (status, created_at);
CREATE INDEX authorization_grant_expires_idx ON auth.authorization_grant (expires_at);
CREATE INDEX run_grant_expires_idx ON auth.run_grant (expires_at);
CREATE INDEX expire_grant_expires_idx ON auth.expire_grant (expires_at);
CREATE INDEX run_authorization_expires_idx ON auth.run_authorization (expires_at);
CREATE INDEX run_authorization_thread_idx ON auth.run_authorization (tenant_id, thread_id);
CREATE INDEX transaction_context_run_idx ON auth.transaction_context (run_id);
CREATE INDEX transaction_context_consumed_idx ON auth.transaction_context (consumed_at);

INSERT INTO auth.schema_version (singleton, version) VALUES (true, 1);

ALTER TABLE auth.schema_version OWNER TO agent_auth_owner;
ALTER TABLE auth.authorization_request OWNER TO agent_auth_grant_owner;
ALTER TABLE auth.authorization_grant OWNER TO agent_auth_grant_owner;
ALTER TABLE auth.run_grant OWNER TO agent_auth_grant_owner;
ALTER TABLE auth.expire_grant OWNER TO agent_auth_grant_owner;
ALTER TABLE auth.run_authorization OWNER TO agent_auth_run_owner;
ALTER TABLE auth.transaction_context OWNER TO agent_auth_context_owner;
