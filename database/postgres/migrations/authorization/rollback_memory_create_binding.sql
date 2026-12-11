-- Roll back 011_bind_memory_create_row.sql only.
-- Run this file by itself, after Grant create traffic has stopped and every
-- transaction that consumed a create grant has ended. A pooled session still
-- inside auth.consume_grant or an INSERT ... RETURNING must not be running.
--
-- This restores:
--   auth.consume_grant(uuid, text) from 004_create_authorization_functions.sql
--   memory_item_context_insert from 006_add_memory_context_policies.sql
-- and drops only memory_item_context_select_create.
-- It does not delete Memory, Audit, Grant, authorization requests, or any
-- other authorization ledger row. It does not call rollback_memory_policies.sql.
--
-- Refuses every database except day119_memory_grant_accept.
-- Requires auth.migration_confirm = rollback-memory-create-binding.
-- Before restoring, the live objects must still be the 011 versions and the
-- 006 context policies must still be present.

\set ON_ERROR_STOP on

BEGIN;

DO $unbind_guard$
DECLARE
    v_src text;
    v_insert text;
    v_select text;
BEGIN
    IF current_database() IS DISTINCT FROM 'day119_memory_grant_accept' THEN
        RAISE EXCEPTION 'memory create binding rollback refuses database %', current_database();
    END IF;
    IF pg_catalog.current_setting('auth.migration_confirm', true) IS DISTINCT FROM 'rollback-memory-create-binding' THEN
        RAISE EXCEPTION 'set auth.migration_confirm = rollback-memory-create-binding for this session';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = current_user AND rolsuper
    ) THEN
        RAISE EXCEPTION 'memory create binding rollback requires a superuser session';
    END IF;
    SELECT p.prosrc
    INTO v_src
    FROM pg_catalog.pg_proc AS p
    JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
    JOIN pg_catalog.pg_roles AS r ON r.oid = p.proowner
    WHERE n.nspname = 'auth'
      AND p.proname = 'consume_grant'
      AND r.rolname = 'agent_auth_context_owner'
      AND p.prosecdef
      AND p.proconfig = ARRAY['search_path=pg_catalog']
      AND pg_catalog.pg_get_function_identity_arguments(p.oid) = 'p_grant_id uuid, p_caller_proof text';
    IF v_src IS NULL
       OR v_src NOT LIKE '%gen_random_uuid%'
       OR v_src NOT LIKE '%memory_create_user%'
       OR v_src NOT LIKE '%memory_create_tenant%'
       OR v_src NOT LIKE '%mark_request_consumed%' THEN
        RAISE EXCEPTION 'auth.consume_grant is not the 011 definition from 004';
    END IF;
    SELECT pg_catalog.pg_get_expr(policy.polwithcheck, policy.polrelid)
    INTO v_insert
    FROM pg_catalog.pg_policy AS policy
    JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
    JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
    WHERE namespace.nspname = 'agent'
      AND relation.relname = 'memory_item'
      AND policy.polname = 'memory_item_context_insert';
    IF v_insert IS NULL OR v_insert NOT LIKE '%memory_item.id = ctx.memory_id%' THEN
        RAISE EXCEPTION 'memory_item_context_insert is not the 011 replacement of 006';
    END IF;
    SELECT pg_catalog.pg_get_expr(policy.polqual, policy.polrelid)
    INTO v_select
    FROM pg_catalog.pg_policy AS policy
    JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
    JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
    WHERE namespace.nspname = 'agent'
      AND relation.relname = 'memory_item'
      AND policy.polname = 'memory_item_context_select_create';
    IF v_select IS NULL OR v_select NOT LIKE '%memory_item.id = ctx.memory_id%' THEN
        RAISE EXCEPTION 'memory_item_context_select_create is missing';
    END IF;
    IF to_regprocedure('agent.memory_context_write_guard()') IS NULL THEN
        RAISE EXCEPTION '006 memory_context_write_guard is missing; refuse to roll back 011';
    END IF;
    IF (
        SELECT count(*)
        FROM pg_catalog.pg_policy AS policy
        JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
        JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE namespace.nspname = 'agent'
          AND policy.polname IN (
              'memory_item_context_select',
              'memory_item_context_update',
              'memory_audit_context',
              'memory_item_user',
              'memory_audit_tenant'
          )
    ) <> 5 THEN
        RAISE EXCEPTION '006 context policies or legacy GUC policies are not intact';
    END IF;
END
$unbind_guard$;

CREATE TEMP TABLE phase4_binding_counts_before ON COMMIT DROP AS
SELECT 'memory_item' AS name, count(*) AS rows FROM agent.memory_item
UNION ALL SELECT 'memory_audit', count(*) FROM agent.memory_audit
UNION ALL SELECT 'authorization_request', count(*) FROM auth.authorization_request
UNION ALL SELECT 'authorization_grant', count(*) FROM auth.authorization_grant
UNION ALL SELECT 'run_grant', count(*) FROM auth.run_grant
UNION ALL SELECT 'expire_grant', count(*) FROM auth.expire_grant
UNION ALL SELECT 'run_authorization', count(*) FROM auth.run_authorization
UNION ALL SELECT 'transaction_context', count(*) FROM auth.transaction_context;

DROP POLICY memory_item_context_select_create ON agent.memory_item;
DROP POLICY memory_item_context_insert ON agent.memory_item;

CREATE POLICY memory_item_context_insert ON agent.memory_item
    AS PERMISSIVE
    FOR INSERT
    TO agent_app
    WITH CHECK (
        EXISTS (
            SELECT 1
            FROM auth.current_context() AS ctx
            WHERE ctx.tenant_id = agent.memory_item.tenant_id
              AND ctx.resource_type = 'memory'
              AND ctx.memory_id IS NULL
              AND (
                    (
                        ctx.action = 'memory_create_user'
                        AND agent.memory_item.scope = 'user'
                        AND agent.memory_item.user_id = ctx.actor_id
                        AND ctx.allow_tenant_read = false
                        AND ctx.allow_tenant_write = false
                    )
                    OR (
                        ctx.action = 'memory_create_tenant'
                        AND agent.memory_item.scope = 'tenant'
                        AND agent.memory_item.user_id IS NULL
                        AND ctx.allow_tenant_write = true
                    )
              )
        )
    );

CREATE OR REPLACE FUNCTION auth.consume_grant(p_grant_id pg_catalog.uuid, p_caller_proof pg_catalog.text)
RETURNS TABLE (grant_id pg_catalog.uuid, action pg_catalog.text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $consume$
DECLARE
    v_xact pg_catalog.xid8 := pg_catalog.pg_current_xact_id();
    v_request pg_catalog.text;
    v_tenant pg_catalog.uuid;
    v_actor pg_catalog.uuid;
    v_action pg_catalog.text;
    v_resource_type pg_catalog.text;
    v_resource_id pg_catalog.uuid;
    v_scope pg_catalog.text;
    v_read pg_catalog.bool;
    v_write pg_catalog.bool;
    v_thread pg_catalog.text;
    v_memory pg_catalog.uuid;
    v_version pg_catalog.int4;
BEGIN
    IF EXISTS (SELECT 1 FROM auth.transaction_context WHERE xact_id = v_xact) THEN
        RAISE EXCEPTION 'transaction already bound' USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;
    PERFORM auth.lock_consumable_request(p_grant_id, 'memory');
    IF auth.caller_proof_digest(p_caller_proof) IS DISTINCT FROM (
        SELECT grant_row.caller_proof_sha256
        FROM auth.authorization_grant AS grant_row
        WHERE grant_row.grant_id = p_grant_id
    ) THEN
        RAISE EXCEPTION 'grant not consumable' USING ERRCODE = 'invalid_authorization_specification';
    END IF;
    DELETE FROM auth.authorization_grant AS grant_row
    WHERE grant_row.grant_id = p_grant_id AND grant_row.expires_at > pg_catalog.clock_timestamp()
    RETURNING grant_row.request_id, grant_row.tenant_id, grant_row.actor_id, grant_row.action,
              grant_row.resource_type, grant_row.resource_id, grant_row.scope,
              grant_row.allow_tenant_read, grant_row.allow_tenant_write, grant_row.thread_id,
              grant_row.memory_id, grant_row.expected_version
    INTO v_request, v_tenant, v_actor, v_action, v_resource_type, v_resource_id, v_scope,
         v_read, v_write, v_thread, v_memory, v_version;
    IF NOT FOUND OR v_resource_type IS DISTINCT FROM 'memory'
       OR NOT auth.memory_claim_allowed(v_action, v_scope, v_read, v_write, v_memory, v_version)
       OR NOT EXISTS (
            SELECT 1 FROM auth.authorization_request AS request_row
            WHERE request_row.grant_id = p_grant_id AND request_row.kind = 'memory'
              AND request_row.request_id IS NOT DISTINCT FROM v_request
              AND request_row.tenant_id IS NOT DISTINCT FROM v_tenant
              AND request_row.actor_id IS NOT DISTINCT FROM v_actor
              AND request_row.action IS NOT DISTINCT FROM v_action
       ) THEN
        RAISE EXCEPTION 'grant not consumable' USING ERRCODE = 'invalid_authorization_specification';
    END IF;
    PERFORM auth.mark_request_consumed(p_grant_id, 'memory');
    INSERT INTO auth.transaction_context (
        xact_id, grant_id, run_id, tenant_id, actor_id, action, resource_type, resource_id,
        scope, allow_tenant_read, allow_tenant_write, thread_id, memory_id, expected_version,
        batch_limit, consumed_at
    ) VALUES (
        v_xact, p_grant_id, NULL, v_tenant, v_actor, v_action, 'memory', v_resource_id,
        v_scope, v_read, v_write, v_thread, v_memory, v_version, NULL, pg_catalog.clock_timestamp()
    );
    RETURN QUERY SELECT p_grant_id, v_action;
END;
$consume$;

DO $unbind_check$
DECLARE
    v_src text;
    v_insert text;
BEGIN
    SELECT p.prosrc
    INTO v_src
    FROM pg_catalog.pg_proc AS p
    JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
    JOIN pg_catalog.pg_roles AS r ON r.oid = p.proowner
    WHERE n.nspname = 'auth'
      AND p.proname = 'consume_grant'
      AND r.rolname = 'agent_auth_context_owner'
      AND p.prosecdef
      AND p.proconfig = ARRAY['search_path=pg_catalog'];
    IF v_src IS NULL OR v_src LIKE '%gen_random_uuid%' THEN
        RAISE EXCEPTION 'auth.consume_grant was not restored to the 004 body';
    END IF;
    IF NOT pg_catalog.has_function_privilege('agent_app', 'auth.consume_grant(uuid,text)', 'EXECUTE') THEN
        RAISE EXCEPTION 'agent_app lost execute on auth.consume_grant';
    END IF;
    SELECT pg_catalog.pg_get_expr(policy.polwithcheck, policy.polrelid)
    INTO v_insert
    FROM pg_catalog.pg_policy AS policy
    JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
    JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
    WHERE namespace.nspname = 'agent'
      AND relation.relname = 'memory_item'
      AND policy.polname = 'memory_item_context_insert';
    IF v_insert IS NULL
       OR v_insert NOT LIKE '%memory_id IS NULL%'
       OR v_insert LIKE '%memory_item.id = ctx.memory_id%' THEN
        RAISE EXCEPTION 'memory_item_context_insert was not restored to 006';
    END IF;
    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_policy AS policy
        JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
        JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE namespace.nspname = 'agent'
          AND relation.relname = 'memory_item'
          AND policy.polname = 'memory_item_context_select_create'
    ) THEN
        RAISE EXCEPTION 'memory_item_context_select_create is still present';
    END IF;
    IF EXISTS (
        SELECT 1
        FROM phase4_binding_counts_before AS before
        JOIN (
            SELECT 'memory_item' AS name, count(*) AS rows FROM agent.memory_item
            UNION ALL SELECT 'memory_audit', count(*) FROM agent.memory_audit
            UNION ALL SELECT 'authorization_request', count(*) FROM auth.authorization_request
            UNION ALL SELECT 'authorization_grant', count(*) FROM auth.authorization_grant
            UNION ALL SELECT 'run_grant', count(*) FROM auth.run_grant
            UNION ALL SELECT 'expire_grant', count(*) FROM auth.expire_grant
            UNION ALL SELECT 'run_authorization', count(*) FROM auth.run_authorization
            UNION ALL SELECT 'transaction_context', count(*) FROM auth.transaction_context
        ) AS after ON after.name = before.name
        WHERE after.rows IS DISTINCT FROM before.rows
    ) THEN
        RAISE EXCEPTION 'rollback changed Memory, Audit, or authorization ledger rows';
    END IF;
END
$unbind_check$;

COMMIT;
