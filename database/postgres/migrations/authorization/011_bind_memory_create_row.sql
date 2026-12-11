-- Bind one Memory id for a consumed create grant.
-- Not applied by Flyway or by agent-python/migrations.
-- Run this file by itself. It opens and closes its own transaction.
-- Refuses every database except day119_memory_grant_accept.
-- Requires auth.migration_confirm = formal-authorization-draft.
-- Does not edit 006. It replaces auth.consume_grant and
-- memory_item_context_insert, then adds memory_item_context_select_create.
-- The grant row keeps its original null memory_id. Only the transaction
-- context receives the generated id, and only for the two create actions.
-- List, get, update, archive, delete, and the five GUC policies stay as they are.

\set ON_ERROR_STOP on

BEGIN;

DO $bind_guard$
DECLARE
    v_owner text;
    v_src text;
    v_insert text;
BEGIN
    IF current_database() IS DISTINCT FROM 'day119_memory_grant_accept' THEN
        RAISE EXCEPTION 'memory create binding refuses database %', current_database();
    END IF;
    IF pg_catalog.current_setting('auth.migration_confirm', true) IS DISTINCT FROM 'formal-authorization-draft' THEN
        RAISE EXCEPTION 'set auth.migration_confirm = formal-authorization-draft for this session';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = current_user AND rolsuper
    ) THEN
        RAISE EXCEPTION 'memory create binding requires a superuser session';
    END IF;
    IF to_regprocedure('pg_catalog.gen_random_uuid()') IS NULL THEN
        RAISE EXCEPTION 'pg_catalog.gen_random_uuid() is missing';
    END IF;
    IF to_regprocedure('auth.consume_grant(uuid,text)') IS NULL
       OR to_regprocedure('auth.current_context()') IS NULL
       OR to_regprocedure('auth.memory_claim_allowed(text,text,bool,bool,uuid,integer)') IS NULL THEN
        RAISE EXCEPTION 'phase 1 authorization functions are missing';
    END IF;
    SELECT r.rolname, p.prosrc
    INTO v_owner, v_src
    FROM pg_catalog.pg_proc AS p
    JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
    JOIN pg_catalog.pg_roles AS r ON r.oid = p.proowner
    WHERE n.nspname = 'auth' AND p.proname = 'consume_grant';
    IF v_owner IS DISTINCT FROM 'agent_auth_context_owner'
       OR v_src IS NULL
       OR v_src LIKE '%gen_random_uuid%'
       OR v_src NOT LIKE '%mark_request_consumed%' THEN
        RAISE EXCEPTION 'auth.consume_grant is not the 004 definition owned by agent_auth_context_owner';
    END IF;
    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_proc AS p
        JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
        WHERE n.nspname = 'auth'
          AND p.proname = 'consume_grant'
          AND p.prosecdef
          AND p.proconfig = ARRAY['search_path=pg_catalog']
          AND pg_catalog.pg_get_function_identity_arguments(p.oid) = 'p_grant_id uuid, p_caller_proof text'
    ) THEN
        RAISE EXCEPTION 'auth.consume_grant signature, security, or search_path differs from 004';
    END IF;
    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_attribute AS attribute
        JOIN pg_catalog.pg_class AS relation ON relation.oid = attribute.attrelid
        JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE namespace.nspname = 'auth'
          AND relation.relname = 'transaction_context'
          AND attribute.attname = 'memory_id'
          AND attribute.attnum > 0
          AND NOT attribute.attisdropped
          AND attribute.atttypid = 'pg_catalog.uuid'::pg_catalog.regtype
    ) THEN
        RAISE EXCEPTION 'auth.transaction_context.memory_id uuid column is missing';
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
       OR v_insert NOT LIKE '%memory_create_user%'
       OR v_insert NOT LIKE '%memory_create_tenant%'
       OR v_insert LIKE '%memory_item.id = ctx.memory_id%' THEN
        RAISE EXCEPTION 'memory_item_context_insert is not the 006 definition';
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
        RAISE EXCEPTION 'memory_item_context_select_create already exists';
    END IF;
END
$bind_guard$;

CREATE TEMP TABLE phase4_memory_guc_before ON COMMIT DROP AS
SELECT policy.polname,
       policy.polcmd,
       policy.polpermissive,
       policy.polroles,
       pg_catalog.pg_get_expr(policy.polqual, policy.polrelid) AS qual,
       pg_catalog.pg_get_expr(policy.polwithcheck, policy.polrelid) AS chk
FROM pg_catalog.pg_policy AS policy
JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
WHERE namespace.nspname = 'agent'
  AND relation.relname IN ('memory_item', 'memory_audit')
  AND policy.polname IN (
      'memory_item_user',
      'memory_item_tenant_read',
      'memory_item_tenant_insert',
      'memory_item_tenant_update',
      'memory_audit_tenant',
      'memory_item_context_select',
      'memory_item_context_select_update',
      'memory_item_context_select_archive',
      'memory_item_context_select_delete',
      'memory_item_context_select_expire',
      'memory_item_context_update',
      'memory_audit_context'
  );

DO $bind_guc_present$
BEGIN
    IF (SELECT count(*) FROM phase4_memory_guc_before WHERE polname IN (
        'memory_item_user',
        'memory_item_tenant_read',
        'memory_item_tenant_insert',
        'memory_item_tenant_update',
        'memory_audit_tenant'
    )) <> 5 THEN
        RAISE EXCEPTION 'the five legacy GUC policies must already exist';
    END IF;
END
$bind_guc_present$;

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
    -- memory_claim_allowed has already required a null memory_id for create.
    -- The local variable is what transaction_context stores. The deleted grant
    -- row is not rewritten, so rollback restores memory_id as null.
    IF v_action IN ('memory_create_user', 'memory_create_tenant') THEN
        v_memory := pg_catalog.gen_random_uuid();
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
              AND ctx.memory_id IS NOT NULL
              AND agent.memory_item.id = ctx.memory_id
              AND agent.memory_item.created_by = ctx.actor_id
              AND agent.memory_item.status = 'active'
              AND agent.memory_item.version = 1
              AND (
                    (
                        ctx.action = 'memory_create_user'
                        AND ctx.scope = 'user'
                        AND agent.memory_item.scope = 'user'
                        AND agent.memory_item.user_id = ctx.actor_id
                        AND ctx.allow_tenant_read = false
                        AND ctx.allow_tenant_write = false
                    )
                    OR (
                        ctx.action = 'memory_create_tenant'
                        AND ctx.scope = 'tenant'
                        AND agent.memory_item.scope = 'tenant'
                        AND agent.memory_item.user_id IS NULL
                        AND ctx.allow_tenant_write = true
                    )
              )
        )
    );

CREATE POLICY memory_item_context_select_create ON agent.memory_item
    AS PERMISSIVE
    FOR SELECT
    TO agent_app
    USING (
        EXISTS (
            SELECT 1
            FROM auth.current_context() AS ctx
            WHERE ctx.tenant_id = agent.memory_item.tenant_id
              AND ctx.resource_type = 'memory'
              AND ctx.memory_id IS NOT NULL
              AND agent.memory_item.id = ctx.memory_id
              AND agent.memory_item.created_by = ctx.actor_id
              AND agent.memory_item.status = 'active'
              AND agent.memory_item.version = 1
              AND (
                    (
                        ctx.action = 'memory_create_user'
                        AND ctx.scope = 'user'
                        AND agent.memory_item.scope = 'user'
                        AND agent.memory_item.user_id = ctx.actor_id
                        AND ctx.allow_tenant_read = false
                        AND ctx.allow_tenant_write = false
                    )
                    OR (
                        ctx.action = 'memory_create_tenant'
                        AND ctx.scope = 'tenant'
                        AND agent.memory_item.scope = 'tenant'
                        AND agent.memory_item.user_id IS NULL
                        AND ctx.allow_tenant_write = true
                    )
              )
        )
    );

DO $bind_check$
DECLARE
    v_owner text;
    v_src text;
    v_insert text;
    v_select text;
    v_app oid;
BEGIN
    SELECT r.rolname, p.prosrc
    INTO v_owner, v_src
    FROM pg_catalog.pg_proc AS p
    JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
    JOIN pg_catalog.pg_roles AS r ON r.oid = p.proowner
    WHERE n.nspname = 'auth' AND p.proname = 'consume_grant';
    IF v_owner IS DISTINCT FROM 'agent_auth_context_owner'
       OR v_src NOT LIKE '%gen_random_uuid%'
       OR v_src NOT LIKE '%memory_create_user%'
       OR v_src NOT LIKE '%memory_create_tenant%' THEN
        RAISE EXCEPTION 'auth.consume_grant did not keep its owner or create-id assignment';
    END IF;
    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_proc AS p
        JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
        WHERE n.nspname = 'auth'
          AND p.proname = 'consume_grant'
          AND p.prosecdef
          AND p.proconfig = ARRAY['search_path=pg_catalog']
          AND pg_catalog.pg_get_function_identity_arguments(p.oid) = 'p_grant_id uuid, p_caller_proof text'
    ) THEN
        RAISE EXCEPTION 'auth.consume_grant lost its 004 signature or security definer';
    END IF;
    IF NOT pg_catalog.has_function_privilege(
        'agent_app', 'auth.consume_grant(uuid,text)', 'EXECUTE'
    ) OR pg_catalog.has_function_privilege(
        'agent_authorizer', 'auth.consume_grant(uuid,text)', 'EXECUTE'
    ) THEN
        RAISE EXCEPTION 'auth.consume_grant execute privileges changed';
    END IF;
    SELECT oid INTO v_app FROM pg_catalog.pg_roles WHERE rolname = 'agent_app';
    SELECT pg_catalog.pg_get_expr(policy.polwithcheck, policy.polrelid)
    INTO v_insert
    FROM pg_catalog.pg_policy AS policy
    JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
    JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
    WHERE namespace.nspname = 'agent'
      AND relation.relname = 'memory_item'
      AND policy.polname = 'memory_item_context_insert'
      AND policy.polcmd = 'a'
      AND policy.polpermissive
      AND policy.polroles = ARRAY[v_app];
    IF v_insert IS NULL
       OR v_insert NOT LIKE '%memory_item.id = ctx.memory_id%'
       OR v_insert NOT LIKE '%memory_create_user%'
       OR v_insert NOT LIKE '%memory_create_tenant%'
       OR v_insert NOT LIKE '%user_id IS NULL%'
       OR v_insert LIKE '%memory_list_%' THEN
        RAISE EXCEPTION 'memory_item_context_insert does not bind the create row';
    END IF;
    SELECT pg_catalog.pg_get_expr(policy.polqual, policy.polrelid)
    INTO v_select
    FROM pg_catalog.pg_policy AS policy
    JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
    JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
    WHERE namespace.nspname = 'agent'
      AND relation.relname = 'memory_item'
      AND policy.polname = 'memory_item_context_select_create'
      AND policy.polcmd = 'r'
      AND policy.polpermissive
      AND policy.polroles = ARRAY[v_app];
    IF v_select IS NULL
       OR v_select NOT LIKE '%memory_item.id = ctx.memory_id%'
       OR v_select NOT LIKE '%memory_create_user%'
       OR v_select NOT LIKE '%memory_create_tenant%'
       OR v_select NOT LIKE '%created_by%'
       OR v_select NOT LIKE '%status%'
       OR v_select NOT LIKE '%version%'
       OR v_select LIKE '%memory_list_%'
       OR v_select LIKE '%memory_get%' THEN
        RAISE EXCEPTION 'memory_item_context_select_create is not limited to the bound create row';
    END IF;
    IF EXISTS (
        SELECT 1
        FROM phase4_memory_guc_before AS before
        JOIN pg_catalog.pg_policy AS policy ON policy.polname = before.polname
        JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
        JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE namespace.nspname = 'agent'
          AND relation.relname IN ('memory_item', 'memory_audit')
          AND (
                policy.polcmd IS DISTINCT FROM before.polcmd
                OR policy.polpermissive IS DISTINCT FROM before.polpermissive
                OR policy.polroles IS DISTINCT FROM before.polroles
                OR pg_catalog.pg_get_expr(policy.polqual, policy.polrelid) IS DISTINCT FROM before.qual
                OR pg_catalog.pg_get_expr(policy.polwithcheck, policy.polrelid) IS DISTINCT FROM before.chk
          )
    ) OR (SELECT count(*) FROM phase4_memory_guc_before) <> (
        SELECT count(*)
        FROM pg_catalog.pg_policy AS policy
        JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
        JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        JOIN phase4_memory_guc_before AS before ON before.polname = policy.polname
        WHERE namespace.nspname = 'agent'
          AND relation.relname IN ('memory_item', 'memory_audit')
    ) THEN
        RAISE EXCEPTION 'a legacy GUC or unrelated context policy changed';
    END IF;
END
$bind_check$;

COMMIT;
