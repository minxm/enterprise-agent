-- Isolated Grant claim update for candidate create and confirm.
-- Not applied by Flyway or by agent-python/migrations.
-- Allows only databases whose names start with it_.
-- Refuses enterprise, day119accept, and the authorization shadow databases.
-- Requires auth.migration_confirm = formal-authorization-draft.
-- Does not apply 006, 007, 009, or 011-bind. Does not grant extra table privileges.

DO $guard$
BEGIN
    IF current_database() IN (
        'enterprise',
        'day119accept',
        'day71_auth_shadow',
        'day72_auth_shadow',
        'day119_memory_grant_accept'
    ) OR current_database() NOT LIKE 'it_%' THEN
        RAISE EXCEPTION 'candidate confirm grant draft refuses database %', current_database();
    END IF;
    IF pg_catalog.current_setting('auth.migration_confirm', true) IS DISTINCT FROM 'formal-authorization-draft' THEN
        RAISE EXCEPTION 'set auth.migration_confirm = formal-authorization-draft for this session';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = current_user AND rolsuper
    ) THEN
        RAISE EXCEPTION 'candidate confirm grant draft requires a superuser session';
    END IF;
    IF to_regprocedure('auth.memory_claim_allowed(text,text,bool,bool,uuid,integer)') IS NULL
       OR to_regprocedure('auth.consume_grant(uuid,text)') IS NULL THEN
        RAISE EXCEPTION 'phase 1 authorization functions are missing';
    END IF;
END
$guard$;

CREATE OR REPLACE FUNCTION auth.memory_claim_allowed(
    p_action pg_catalog.text, p_scope pg_catalog.text, p_read pg_catalog.bool,
    p_write pg_catalog.bool, p_memory pg_catalog.uuid, p_version pg_catalog.int4
) RETURNS pg_catalog.bool
LANGUAGE sql IMMUTABLE SECURITY DEFINER SET search_path = pg_catalog
AS $allowed$
    SELECT CASE p_action
        WHEN 'memory_create_user' THEN p_scope = 'user' AND NOT p_read AND NOT p_write AND p_memory IS NULL AND p_version IS NULL
        WHEN 'memory_create_tenant' THEN p_scope = 'tenant' AND p_write AND p_memory IS NULL AND p_version IS NULL
        WHEN 'memory_candidate_create_user' THEN p_scope = 'user' AND NOT p_read AND NOT p_write AND p_memory IS NULL AND p_version IS NULL
        WHEN 'memory_candidate_create_tenant' THEN p_scope = 'tenant' AND p_write AND p_memory IS NULL AND p_version IS NULL
        WHEN 'memory_confirm_user' THEN p_scope = 'user' AND NOT p_read AND NOT p_write AND p_memory IS NOT NULL AND p_version IS NOT NULL AND p_version >= 1
        WHEN 'memory_confirm_tenant' THEN p_scope = 'tenant' AND p_write AND p_memory IS NOT NULL AND p_version IS NOT NULL AND p_version >= 1
        WHEN 'memory_list_user' THEN p_scope = 'user' AND NOT p_read AND NOT p_write AND p_memory IS NULL AND p_version IS NULL
        WHEN 'memory_list_tenant' THEN p_scope = 'tenant' AND p_read AND NOT p_write AND p_memory IS NULL AND p_version IS NULL
        WHEN 'memory_list_visible' THEN p_scope IS NULL AND p_read AND NOT p_write AND p_memory IS NULL AND p_version IS NULL
        WHEN 'memory_get' THEN p_scope IS NULL AND NOT p_write AND p_memory IS NOT NULL AND p_version IS NULL
        WHEN 'memory_update' THEN p_scope IS NULL AND p_memory IS NOT NULL AND p_version IS NOT NULL AND p_version >= 1
        WHEN 'memory_archive' THEN p_scope IS NULL AND p_memory IS NOT NULL AND p_version IS NOT NULL AND p_version >= 1
        WHEN 'memory_delete' THEN p_scope IS NULL AND p_memory IS NOT NULL AND p_version IS NOT NULL AND p_version >= 1
        ELSE false
    END;
$allowed$;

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
    IF v_action IN (
        'memory_create_user',
        'memory_create_tenant',
        'memory_candidate_create_user',
        'memory_candidate_create_tenant'
    ) THEN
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

ALTER FUNCTION auth.memory_claim_allowed(pg_catalog.text, pg_catalog.text, pg_catalog.bool, pg_catalog.bool, pg_catalog.uuid, pg_catalog.int4) OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.consume_grant(pg_catalog.uuid, pg_catalog.text) OWNER TO agent_auth_context_owner;
REVOKE ALL ON FUNCTION auth.memory_claim_allowed(pg_catalog.text, pg_catalog.text, pg_catalog.bool, pg_catalog.bool, pg_catalog.uuid, pg_catalog.int4) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION auth.memory_claim_allowed(pg_catalog.text, pg_catalog.text, pg_catalog.bool, pg_catalog.bool, pg_catalog.uuid, pg_catalog.int4) TO agent_auth_context_owner;
REVOKE ALL ON FUNCTION auth.consume_grant(pg_catalog.uuid, pg_catalog.text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION auth.consume_grant(pg_catalog.uuid, pg_catalog.text) TO agent_app;

DO $memory_item_confirm$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_policy AS policy
        JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
        JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE namespace.nspname = 'agent'
          AND relation.relname = 'memory_item'
          AND policy.polname = 'memory_item_context_insert'
    ) THEN
        RETURN;
    END IF;
    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_policy AS policy
        JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
        JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE namespace.nspname = 'agent'
          AND relation.relname = 'memory_item'
          AND policy.polname = 'memory_item_context_insert_confirm'
    ) THEN
        RETURN;
    END IF;
    EXECUTE $insert_confirm$
        CREATE POLICY memory_item_context_insert_confirm ON agent.memory_item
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
                                ctx.action = 'memory_confirm_user'
                                AND ctx.scope = 'user'
                                AND agent.memory_item.scope = 'user'
                                AND agent.memory_item.user_id = ctx.actor_id
                                AND ctx.allow_tenant_write = false
                            )
                            OR (
                                ctx.action = 'memory_confirm_tenant'
                                AND ctx.scope = 'tenant'
                                AND agent.memory_item.scope = 'tenant'
                                AND agent.memory_item.user_id IS NULL
                                AND ctx.allow_tenant_write = true
                            )
                      )
                )
            )
    $insert_confirm$;
    EXECUTE $select_confirm$
        CREATE POLICY memory_item_context_select_confirm ON agent.memory_item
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
                      AND ctx.action IN ('memory_confirm_user', 'memory_confirm_tenant')
                )
            )
    $select_confirm$;
END
$memory_item_confirm$;
