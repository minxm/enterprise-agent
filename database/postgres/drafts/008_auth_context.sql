-- Draft only. Do not place this file in agent-python/migrations and do not apply it.
-- agent_migrator is NOSUPERUSER NOCREATEROLE and must not own auth.
-- The current migration runner rejects superusers, so it cannot create these roles.
--
-- Verified executable form, under different names and with shadow tables:
--   database/postgres/prototypes/day66_auth_shadow/setup.sql
-- Rename auth_shadow to auth and the agent_auth_shadow_* owners to the formal
-- owners below. Omit memory_record, knowledge_record, their policies, and seed.
--
-- Apply order on an existing volume:
--   1. Superuser runs database/postgres/bootstrap/agent_authorizer.sql.
--   2. Superuser applies this draft in one transaction after the roles exist.
--   3. Application code keeps the current GUC path until a later migration adds
--      restrictive policies. 008 alone does not change agent or business RLS.
--
-- New empty volumes use database/postgres/init/02-authorizer.sh only when
-- AGENT_AUTHORIZER_PASSWORD is set. Existing volumes do not re-run init scripts.
--
-- Rollback, only before any production policy depends on these functions:
--   DROP SCHEMA IF EXISTS auth CASCADE;
--   REVOKE ALL PRIVILEGES ON DATABASE current_database() FROM agent_authorizer;
--   DROP ROLE agent_authorizer, agent_auth_run_owner, agent_auth_context_owner,
--            agent_auth_grant_owner, agent_auth_owner;
-- Do not drop agent_app, agent_migrator, business_app, or business_migrator.

CREATE SCHEMA auth AUTHORIZATION agent_auth_owner;
REVOKE ALL ON SCHEMA auth FROM PUBLIC;
GRANT USAGE ON SCHEMA auth TO
    agent_auth_grant_owner,
    agent_auth_context_owner,
    agent_auth_run_owner,
    agent_authorizer,
    agent_app;

-- authorization_request is the idempotency ledger. Consuming a grant deletes
-- the grant row and keeps the request row. A repeated issue with the same
-- request_id returns outcome reused or consumed and does not insert another grant.
-- A repeated issue with different claims raises unique_violation (23505).

CREATE TABLE auth.authorization_request (
    request_id text PRIMARY KEY,
    kind text NOT NULL,
    grant_id uuid NOT NULL UNIQUE,
    tenant_id uuid NOT NULL,
    actor_id uuid NOT NULL,
    action text NOT NULL,
    resource_type text NOT NULL,
    resource_id uuid,
    scope text,
    allow_tenant_read boolean NOT NULL,
    allow_tenant_write boolean NOT NULL,
    thread_id text,
    memory_id uuid,
    expected_version integer,
    run_id uuid,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT authorization_request_kind CHECK (kind IN ('memory', 'run'))
);

CREATE TABLE auth.authorization_grant (
    grant_id uuid PRIMARY KEY,
    request_id text NOT NULL UNIQUE,
    tenant_id uuid NOT NULL,
    actor_id uuid NOT NULL,
    action text NOT NULL,
    resource_type text NOT NULL,
    resource_id uuid,
    scope text,
    allow_tenant_read boolean NOT NULL,
    allow_tenant_write boolean NOT NULL,
    thread_id text,
    memory_id uuid,
    expected_version integer,
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE auth.run_grant (
    grant_id uuid PRIMARY KEY,
    request_id text NOT NULL UNIQUE,
    tenant_id uuid NOT NULL,
    actor_id uuid NOT NULL,
    action text NOT NULL,
    thread_id text NOT NULL,
    allow_tenant_read boolean NOT NULL,
    allow_tenant_write boolean GENERATED ALWAYS AS (false) STORED,
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT run_grant_thread CHECK (length(thread_id) > 0),
    CONSTRAINT run_grant_no_write CHECK (allow_tenant_write = false)
);

CREATE TABLE auth.run_authorization (
    run_id uuid PRIMARY KEY,
    request_id text NOT NULL UNIQUE,
    grant_id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    actor_id uuid NOT NULL,
    action text NOT NULL,
    thread_id text NOT NULL,
    allow_tenant_read boolean NOT NULL,
    allow_tenant_write boolean GENERATED ALWAYS AS (false) STORED,
    issued_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    created_xact xid8 NOT NULL,
    CONSTRAINT run_authorization_thread CHECK (length(thread_id) > 0),
    CONSTRAINT run_authorization_no_write CHECK (allow_tenant_write = false)
);

CREATE TABLE auth.transaction_context (
    xact_id xid8 PRIMARY KEY,
    grant_id uuid NOT NULL,
    run_id uuid,
    tenant_id uuid NOT NULL,
    actor_id uuid NOT NULL,
    action text NOT NULL,
    resource_type text NOT NULL,
    resource_id uuid,
    scope text,
    allow_tenant_read boolean NOT NULL,
    allow_tenant_write boolean NOT NULL,
    thread_id text,
    memory_id uuid,
    expected_version integer,
    consumed_at timestamptz NOT NULL,
    CONSTRAINT transaction_context_run_fk
        FOREIGN KEY (run_id) REFERENCES auth.run_authorization (run_id)
        ON DELETE RESTRICT
);

CREATE INDEX authorization_grant_expires_idx ON auth.authorization_grant (expires_at);
CREATE INDEX run_grant_expires_idx ON auth.run_grant (expires_at);
CREATE INDEX run_authorization_expires_idx ON auth.run_authorization (expires_at);
CREATE INDEX run_authorization_thread_idx ON auth.run_authorization (tenant_id, thread_id);
CREATE INDEX transaction_context_run_idx ON auth.transaction_context (run_id);

-- Ownership and grants follow the shadow file:
--   authorization_request, authorization_grant, run_grant: agent_auth_grant_owner
--   run_authorization: agent_auth_run_owner
--   transaction_context: agent_auth_context_owner
-- agent_authorizer: INSERT on the two grant tables, EXECUTE on issue_memory_grant,
--   issue_run_grant, and revoke_run. No SELECT, UPDATE, or DELETE.
-- agent_app: EXECUTE on current_context, consume_grant, consume_run_grant, attach_run.
--   No INSERT, UPDATE, DELETE, or CREATE on auth.
-- context_owner: SELECT+DELETE on authorization_grant, SELECT on the ledger and
--   run_authorization, REFERENCES on run_authorization.
-- run_owner: SELECT+DELETE on run_grant, SELECT plus UPDATE(run_id) on the ledger,
--   SELECT+INSERT on transaction_context.
-- Function owners do not receive schema CREATE. The superuser creates each
-- function and then ALTER FUNCTION OWNER. PostgreSQL lets a superuser do that
-- without granting CREATE to the new owner.
-- Every function uses SECURITY DEFINER except the pure claim predicates, and
-- every function sets search_path = pg_catalog. REVOKE EXECUTE FROM PUBLIC.
--
-- consume_grant accepts only grant_id, deletes the unexpired memory grant, checks
-- the ledger, and inserts transaction_context for pg_current_xact_id().
-- issue_* returns issued, reused, or consumed. Grant lifetime is at most 3 minutes.
-- consume_run_grant creates run_authorization for 15 minutes, forces
-- allow_tenant_write false, writes run_id back to the ledger, and binds the
-- current transaction. Later transactions call attach_run(run_id).
-- current_context returns the row for this transaction only. A run context is
-- returned only while that run is unrevoked, unexpired, and still matches the
-- copied tenant, actor, and thread.
-- revoke_run updates revoked_at without FOR UPDATE, so it does not wait on the
-- KEY SHARE lock held by an open attacher. The attacher's next statement sees
-- no context.
--
-- Cleanup jobs, executed by the superuser or a dedicated NOLOGIN job using the
-- owner functions. agent_app cannot execute them.
--   auth.cleanup_finished_contexts deletes context rows whose xact_id is below
--     the snapshot xmin. It does not see or delete an open transaction's row.
--   auth.cleanup_expired_grants deletes expired grant rows and keeps the ledger.
--   auth.cleanup_finished_runs deletes runs only after expires_at is more than
--     one day old and no context row references them. The foreign key makes a
--     delete wait while an open transaction holds a context child.
-- The ledger is not deleted by these jobs. A later retention job may delete
-- request rows after the retry window, for example 30 days. Deleting a request
-- row too early would let the same request_id mint a second grant.

-- NOT in this migration. Add one restrictive policy set per table only after
-- the shadow tests have been repeated against copied production rows.
-- 009 memory_item and memory_audit.
-- 010 checkpoints, checkpoint_blobs, checkpoint_writes, and thread_run.
-- 011 knowledge_document and knowledge_chunk.
-- Each new policy is RESTRICTIVE and reads auth.current_context(). Keep the
-- existing permissive GUC policies until the application no longer sets those
-- GUC values, then drop the GUC policies in a separate migration. Do not mix
-- that drop into 008.
--
-- During the overlap, old Python processes still set GUCs and ignore auth.
-- New objects are unused, so old processes neither read nor delete existing
-- memory, checkpoint, or knowledge rows because of this migration.
-- Deploy the database objects before any process calls them. A process that
-- calls consume_grant before 008 is applied fails closed. Do not switch
-- MemoryService or FencedPostgresSaver in the same release as 008.
