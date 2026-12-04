-- Restores checkpoint and thread_run GUC policies and removes context policies.
-- Does not delete checkpoint rows or thread_run rows.
-- Does not drop maintainer policies.

\set ON_ERROR_STOP on

DO $rollback_checkpoint$
BEGIN
    IF current_database() IN ('enterprise', 'day71_auth_shadow', 'day72_auth_shadow') THEN
        RAISE EXCEPTION 'formal authorization rollback refuses database %', current_database();
    END IF;
    IF pg_catalog.current_setting('auth.migration_confirm', true) IS DISTINCT FROM 'restore-guc' THEN
        RAISE EXCEPTION 'set auth.migration_confirm = restore-guc for this session';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = current_user AND rolsuper
    ) THEN
        RAISE EXCEPTION 'checkpoint policy rollback requires a superuser session';
    END IF;
END
$rollback_checkpoint$;

DROP POLICY IF EXISTS checkpoint_context ON agent.checkpoints;
DROP POLICY IF EXISTS checkpoint_context ON agent.checkpoint_blobs;
DROP POLICY IF EXISTS checkpoint_context ON agent.checkpoint_writes;
DROP POLICY IF EXISTS checkpoint_context_restrictive ON agent.checkpoints;
DROP POLICY IF EXISTS checkpoint_context_restrictive ON agent.checkpoint_blobs;
DROP POLICY IF EXISTS checkpoint_context_restrictive ON agent.checkpoint_writes;
DROP POLICY IF EXISTS thread_run_context ON agent.thread_run;
DROP POLICY IF EXISTS thread_run_context_restrictive ON agent.thread_run;

DROP POLICY IF EXISTS checkpoint_tenant ON agent.checkpoints;
DROP POLICY IF EXISTS checkpoint_tenant ON agent.checkpoint_blobs;
DROP POLICY IF EXISTS checkpoint_tenant ON agent.checkpoint_writes;
DROP POLICY IF EXISTS tenant_isolation ON agent.thread_run;

CREATE POLICY checkpoint_tenant ON agent.checkpoints
    USING (
        thread_id ~ '^kq:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        AND current_setting('app.tenant_id', true) ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        AND split_part(thread_id, ':', 2) = current_setting('app.tenant_id', true)
        AND thread_id = 'kq:' || current_setting('app.tenant_id', true) || ':' || split_part(thread_id, ':', 3)
    )
    WITH CHECK (
        thread_id ~ '^kq:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        AND current_setting('app.tenant_id', true) ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        AND split_part(thread_id, ':', 2) = current_setting('app.tenant_id', true)
        AND thread_id = 'kq:' || current_setting('app.tenant_id', true) || ':' || split_part(thread_id, ':', 3)
    );

CREATE POLICY checkpoint_tenant ON agent.checkpoint_blobs
    USING (
        thread_id ~ '^kq:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        AND current_setting('app.tenant_id', true) ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        AND split_part(thread_id, ':', 2) = current_setting('app.tenant_id', true)
        AND thread_id = 'kq:' || current_setting('app.tenant_id', true) || ':' || split_part(thread_id, ':', 3)
    )
    WITH CHECK (
        thread_id ~ '^kq:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        AND current_setting('app.tenant_id', true) ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        AND split_part(thread_id, ':', 2) = current_setting('app.tenant_id', true)
        AND thread_id = 'kq:' || current_setting('app.tenant_id', true) || ':' || split_part(thread_id, ':', 3)
    );

CREATE POLICY checkpoint_tenant ON agent.checkpoint_writes
    USING (
        thread_id ~ '^kq:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        AND current_setting('app.tenant_id', true) ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        AND split_part(thread_id, ':', 2) = current_setting('app.tenant_id', true)
        AND thread_id = 'kq:' || current_setting('app.tenant_id', true) || ':' || split_part(thread_id, ':', 3)
    )
    WITH CHECK (
        thread_id ~ '^kq:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        AND current_setting('app.tenant_id', true) ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        AND split_part(thread_id, ':', 2) = current_setting('app.tenant_id', true)
        AND thread_id = 'kq:' || current_setting('app.tenant_id', true) || ':' || split_part(thread_id, ':', 3)
    );

CREATE POLICY tenant_isolation ON agent.thread_run
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);
