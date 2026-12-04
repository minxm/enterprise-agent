-- Restores the memory GUC policies from agent-python/migrations/005_memory.sql
-- and removes the context policies added by 006 and 007.
-- Does not delete memory rows and does not replace memory_audit_immutable.
-- Does not drop maintainer policies.

\set ON_ERROR_STOP on

DO $rollback_memory$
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
        RAISE EXCEPTION 'memory policy rollback requires a superuser session';
    END IF;
END
$rollback_memory$;

DROP POLICY IF EXISTS memory_item_context_select ON agent.memory_item;
DROP POLICY IF EXISTS memory_item_context_select_update ON agent.memory_item;
DROP POLICY IF EXISTS memory_item_context_select_archive ON agent.memory_item;
DROP POLICY IF EXISTS memory_item_context_select_delete ON agent.memory_item;
DROP POLICY IF EXISTS memory_item_context_select_expire ON agent.memory_item;
DROP POLICY IF EXISTS memory_item_context_insert ON agent.memory_item;
DROP TRIGGER IF EXISTS memory_context_write_guard ON agent.memory_item;
DROP FUNCTION IF EXISTS agent.memory_context_write_guard();
DROP POLICY IF EXISTS memory_item_context_update ON agent.memory_item;
DROP POLICY IF EXISTS memory_item_context_restrictive ON agent.memory_item;
DROP POLICY IF EXISTS memory_audit_context ON agent.memory_audit;
DROP POLICY IF EXISTS memory_audit_context_restrictive ON agent.memory_audit;

DROP POLICY IF EXISTS memory_item_user ON agent.memory_item;
DROP POLICY IF EXISTS memory_item_tenant_read ON agent.memory_item;
DROP POLICY IF EXISTS memory_item_tenant_insert ON agent.memory_item;
DROP POLICY IF EXISTS memory_item_tenant_update ON agent.memory_item;
DROP POLICY IF EXISTS memory_audit_tenant ON agent.memory_audit;

CREATE POLICY memory_item_user ON agent.memory_item
    USING (
        tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
        AND scope = 'user'
        AND user_id = NULLIF(current_setting('app.actor_id', true), '')::uuid
    )
    WITH CHECK (
        tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
        AND scope = 'user'
        AND user_id = NULLIF(current_setting('app.actor_id', true), '')::uuid
    );

CREATE POLICY memory_item_tenant_read ON agent.memory_item
    FOR SELECT
    USING (
        tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
        AND scope = 'tenant'
        AND (
            current_setting('app.tenant_memory_read', true) = 'on'
            OR current_setting('app.tenant_memory_write', true) = 'on'
        )
    );

CREATE POLICY memory_item_tenant_insert ON agent.memory_item
    FOR INSERT
    WITH CHECK (
        tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
        AND scope = 'tenant'
        AND current_setting('app.tenant_memory_write', true) = 'on'
    );

CREATE POLICY memory_item_tenant_update ON agent.memory_item
    FOR UPDATE
    USING (
        tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
        AND scope = 'tenant'
        AND current_setting('app.tenant_memory_write', true) = 'on'
    )
    WITH CHECK (
        tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
        AND scope = 'tenant'
        AND current_setting('app.tenant_memory_write', true) = 'on'
    );

CREATE POLICY memory_audit_tenant ON agent.memory_audit
    USING (
        tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
        AND (
            actor_id = NULLIF(current_setting('app.actor_id', true), '')::uuid
            OR current_setting('app.tenant_memory_read', true) = 'on'
            OR current_setting('app.tenant_memory_write', true) = 'on'
        )
    )
    WITH CHECK (
        tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
        AND actor_id = NULLIF(current_setting('app.actor_id', true), '')::uuid
    );
