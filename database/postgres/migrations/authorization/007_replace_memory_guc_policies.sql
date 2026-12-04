-- Day73 formal authorization draft.
-- Not applied by Flyway or by agent-python/migrations.
-- Refuses databases enterprise, day71_auth_shadow, and day72_auth_shadow.
-- Requires this session to set auth.migration_confirm = formal-authorization-draft.
-- Removing that refusal is a separate approval. It is not granted by this file.

-- Phase B. Not a rolling change.
-- Run this only after old Python processes are stopped and their pooled
-- transactions have ended. The policy replacement is one transaction.
-- Draining the pool is operational and is not performed by this file.
-- Existing permissive context policies stay. The five GUC policies, including the
-- Phase A predicate that disables them while a context exists, are removed.
-- Restrictive policies then require an authorization context, while
-- agent_migrator remains able to maintain the tables.

DO $memory_b$
BEGIN
    IF current_database() IN ('enterprise', 'day71_auth_shadow', 'day72_auth_shadow') THEN
        RAISE EXCEPTION 'formal authorization draft refuses database %', current_database();
    END IF;
    IF pg_catalog.current_setting('auth.migration_confirm', true) IS DISTINCT FROM 'formal-authorization-draft' THEN
        RAISE EXCEPTION 'set auth.migration_confirm = formal-authorization-draft for this session';
    END IF;
    IF pg_catalog.current_setting('auth.confirm_old_python_drained', true) IS DISTINCT FROM 'yes' THEN
        RAISE EXCEPTION 'phase B requires auth.confirm_old_python_drained = yes after the old pool is empty';
    END IF;
    IF (
        SELECT count(*)
        FROM pg_catalog.pg_policy AS policy
        JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
        JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE namespace.nspname = 'agent'
          AND policy.polname IN (
              'memory_item_context_select',
              'memory_item_context_insert',
              'memory_item_context_update',
              'memory_audit_context',
              'memory_item_maintainer',
              'memory_audit_maintainer'
          )
    ) <> 6 THEN
        RAISE EXCEPTION 'phase A context policies or maintainer policies are missing';
    END IF;
    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_policy AS policy
        JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
        JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE namespace.nspname = 'agent'
          AND policy.polname IN ('memory_item_context_restrictive', 'memory_audit_context_restrictive')
    ) THEN
        RAISE EXCEPTION 'memory restrictive policies already exist';
    END IF;

    EXECUTE 'DROP POLICY memory_item_user ON agent.memory_item';
    EXECUTE 'DROP POLICY memory_item_tenant_read ON agent.memory_item';
    EXECUTE 'DROP POLICY memory_item_tenant_insert ON agent.memory_item';
    EXECUTE 'DROP POLICY memory_item_tenant_update ON agent.memory_item';
    EXECUTE 'DROP POLICY memory_audit_tenant ON agent.memory_audit';

    EXECUTE $item$
        CREATE POLICY memory_item_context_restrictive ON agent.memory_item
            AS RESTRICTIVE
            FOR ALL
            USING (
                current_user = 'agent_migrator'
                OR EXISTS (
                    SELECT 1
                    FROM auth.current_context() AS ctx
                    WHERE ctx.xact_id = pg_catalog.pg_current_xact_id()
                      AND ctx.tenant_id = agent.memory_item.tenant_id
                      AND ctx.resource_type = 'memory'
                )
            )
            WITH CHECK (
                current_user = 'agent_migrator'
                OR EXISTS (
                    SELECT 1
                    FROM auth.current_context() AS ctx
                    WHERE ctx.xact_id = pg_catalog.pg_current_xact_id()
                      AND ctx.tenant_id = agent.memory_item.tenant_id
                      AND ctx.resource_type = 'memory'
                )
            )
    $item$;

    EXECUTE $audit$
        CREATE POLICY memory_audit_context_restrictive ON agent.memory_audit
            AS RESTRICTIVE
            FOR ALL
            USING (
                current_user = 'agent_migrator'
                OR EXISTS (
                    SELECT 1
                    FROM auth.current_context() AS ctx
                    WHERE ctx.xact_id = pg_catalog.pg_current_xact_id()
                      AND ctx.tenant_id = agent.memory_audit.tenant_id
                      AND ctx.resource_type = 'memory'
                )
            )
            WITH CHECK (
                current_user = 'agent_migrator'
                OR EXISTS (
                    SELECT 1
                    FROM auth.current_context() AS ctx
                    WHERE ctx.tenant_id = agent.memory_audit.tenant_id
                      AND agent.memory_audit.actor_id = ctx.actor_id
                      AND ctx.resource_type = 'memory'
                      AND (
                            ctx.action <> 'memory_expire_due'
                            OR agent.memory_audit.actor_id = auth.maintenance_actor()
                      )
                )
            )
    $audit$;

    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_policy AS policy
        JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
        JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE namespace.nspname = 'agent'
          AND policy.polname IN (
              'memory_item_user',
              'memory_item_tenant_read',
              'memory_item_tenant_insert',
              'memory_item_tenant_update',
              'memory_audit_tenant'
          )
    ) THEN
        RAISE EXCEPTION 'GUC memory policies are still present';
    END IF;
END
$memory_b$;
