-- Candidate create and confirm grants. Legacy databases without
-- auth.current_context() keep the 010 GUC policies. This script does not
-- grant extra table privileges, does not change consume_grant, and does
-- not fall back to Legacy when grant material is missing.

DO $candidate_confirm$
BEGIN
    IF to_regclass('agent.memory_candidate') IS NULL THEN
        RAISE EXCEPTION 'agent.memory_candidate is missing';
    END IF;
    IF to_regprocedure('auth.current_context()') IS NULL THEN
        RETURN;
    END IF;
    IF NOT has_schema_privilege(current_user, 'auth', 'USAGE')
       OR NOT has_function_privilege(current_user, 'auth.current_context()', 'EXECUTE') THEN
        RAISE EXCEPTION 'agent_migrator cannot install candidate confirm grant policies';
    END IF;
    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_policy AS policy
        JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
        JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE namespace.nspname = 'agent'
          AND relation.relname = 'memory_candidate'
          AND policy.polname = 'memory_candidate_context_insert'
          AND coalesce(pg_catalog.pg_get_expr(policy.polwithcheck, policy.polrelid), '')
              LIKE '%memory_candidate_create_user%'
    ) THEN
        RETURN;
    END IF;

    EXECUTE 'DROP POLICY IF EXISTS memory_candidate_context_select_create ON agent.memory_candidate';
    EXECUTE 'DROP POLICY IF EXISTS memory_candidate_context_select_confirm ON agent.memory_candidate';
    EXECUTE 'DROP POLICY IF EXISTS memory_candidate_context_insert ON agent.memory_candidate';
    EXECUTE 'DROP POLICY IF EXISTS memory_candidate_context_update ON agent.memory_candidate';

    EXECUTE $select_create$
        CREATE POLICY memory_candidate_context_select_create ON agent.memory_candidate
            AS PERMISSIVE
            FOR SELECT
            TO agent_app
            USING (
                EXISTS (
                    SELECT 1
                    FROM auth.current_context() AS ctx
                    WHERE ctx.tenant_id = agent.memory_candidate.tenant_id
                      AND ctx.resource_type = 'memory'
                      AND ctx.memory_id IS NOT NULL
                      AND agent.memory_candidate.id = ctx.memory_id
                      AND agent.memory_candidate.created_by = ctx.actor_id
                      AND agent.memory_candidate.status = 'pending'
                      AND agent.memory_candidate.version = 1
                      AND (
                            (
                                ctx.action = 'memory_candidate_create_user'
                                AND ctx.scope = 'user'
                                AND agent.memory_candidate.scope = 'user'
                                AND agent.memory_candidate.user_id = ctx.actor_id
                                AND ctx.allow_tenant_read = false
                                AND ctx.allow_tenant_write = false
                            )
                            OR (
                                ctx.action = 'memory_candidate_create_tenant'
                                AND ctx.scope = 'tenant'
                                AND agent.memory_candidate.scope = 'tenant'
                                AND agent.memory_candidate.user_id IS NULL
                                AND ctx.allow_tenant_write = true
                            )
                      )
                )
            )
    $select_create$;

    EXECUTE $select_confirm$
        CREATE POLICY memory_candidate_context_select_confirm ON agent.memory_candidate
            AS PERMISSIVE
            FOR SELECT
            TO agent_app
            USING (
                EXISTS (
                    SELECT 1
                    FROM auth.current_context() AS ctx
                    WHERE ctx.tenant_id = agent.memory_candidate.tenant_id
                      AND ctx.resource_type = 'memory'
                      AND ctx.memory_id IS NOT NULL
                      AND agent.memory_candidate.id = ctx.memory_id
                      AND agent.memory_candidate.version IN (ctx.expected_version, ctx.expected_version + 1)
                      AND (
                            (
                                agent.memory_candidate.version = ctx.expected_version
                                AND agent.memory_candidate.status = 'pending'
                            )
                            OR (
                                agent.memory_candidate.version = ctx.expected_version + 1
                                AND agent.memory_candidate.status = 'confirmed'
                                AND agent.memory_candidate.content = ''
                                AND agent.memory_candidate.confirmed_memory_id IS NOT NULL
                            )
                      )
                      AND (
                            (
                                ctx.action = 'memory_confirm_user'
                                AND ctx.scope = 'user'
                                AND agent.memory_candidate.scope = 'user'
                                AND agent.memory_candidate.user_id = ctx.actor_id
                                AND agent.memory_candidate.created_by = ctx.actor_id
                                AND ctx.allow_tenant_write = false
                            )
                            OR (
                                ctx.action = 'memory_confirm_tenant'
                                AND ctx.scope = 'tenant'
                                AND agent.memory_candidate.scope = 'tenant'
                                AND agent.memory_candidate.user_id IS NULL
                                AND ctx.allow_tenant_write = true
                            )
                      )
                )
            )
    $select_confirm$;

    EXECUTE $insert$
        CREATE POLICY memory_candidate_context_insert ON agent.memory_candidate
            AS PERMISSIVE
            FOR INSERT
            TO agent_app
            WITH CHECK (
                EXISTS (
                    SELECT 1
                    FROM auth.current_context() AS ctx
                    WHERE ctx.tenant_id = agent.memory_candidate.tenant_id
                      AND ctx.resource_type = 'memory'
                      AND ctx.memory_id IS NOT NULL
                      AND agent.memory_candidate.id = ctx.memory_id
                      AND agent.memory_candidate.created_by = ctx.actor_id
                      AND agent.memory_candidate.status = 'pending'
                      AND agent.memory_candidate.version = 1
                      AND agent.memory_candidate.source = 'model_extract'
                      AND agent.memory_candidate.confirmed_memory_id IS NULL
                      AND (
                            (
                                ctx.action = 'memory_candidate_create_user'
                                AND ctx.scope = 'user'
                                AND agent.memory_candidate.scope = 'user'
                                AND agent.memory_candidate.user_id = ctx.actor_id
                                AND ctx.allow_tenant_read = false
                                AND ctx.allow_tenant_write = false
                            )
                            OR (
                                ctx.action = 'memory_candidate_create_tenant'
                                AND ctx.scope = 'tenant'
                                AND agent.memory_candidate.scope = 'tenant'
                                AND agent.memory_candidate.user_id IS NULL
                                AND ctx.allow_tenant_write = true
                            )
                      )
                )
            )
    $insert$;

    EXECUTE $update$
        CREATE POLICY memory_candidate_context_update ON agent.memory_candidate
            AS PERMISSIVE
            FOR UPDATE
            TO agent_app
            USING (
                EXISTS (
                    SELECT 1
                    FROM auth.current_context() AS ctx
                    WHERE ctx.tenant_id = agent.memory_candidate.tenant_id
                      AND ctx.resource_type = 'memory'
                      AND (
                            (
                                ctx.action IN ('memory_confirm_user', 'memory_confirm_tenant')
                                AND ctx.memory_id IS NOT NULL
                                AND agent.memory_candidate.id = ctx.memory_id
                                AND agent.memory_candidate.version = ctx.expected_version
                                AND agent.memory_candidate.status = 'pending'
                                AND (
                                    (
                                        ctx.action = 'memory_confirm_user'
                                        AND ctx.scope = 'user'
                                        AND agent.memory_candidate.scope = 'user'
                                        AND agent.memory_candidate.user_id = ctx.actor_id
                                        AND agent.memory_candidate.created_by = ctx.actor_id
                                        AND ctx.allow_tenant_write = false
                                    )
                                    OR (
                                        ctx.action = 'memory_confirm_tenant'
                                        AND ctx.scope = 'tenant'
                                        AND agent.memory_candidate.scope = 'tenant'
                                        AND agent.memory_candidate.user_id IS NULL
                                        AND ctx.allow_tenant_write = true
                                    )
                                )
                            )
                            OR (
                                ctx.action = 'memory_update'
                                AND agent.memory_candidate.id = ctx.memory_id
                                AND agent.memory_candidate.version = ctx.expected_version
                                AND agent.memory_candidate.status = 'pending'
                                AND (
                                    (
                                        agent.memory_candidate.scope = 'user'
                                        AND agent.memory_candidate.user_id = ctx.actor_id
                                    )
                                    OR (
                                        agent.memory_candidate.scope = 'tenant'
                                        AND agent.memory_candidate.user_id IS NULL
                                        AND ctx.allow_tenant_write
                                    )
                                )
                            )
                      )
                )
            )
            WITH CHECK (
                EXISTS (
                    SELECT 1
                    FROM auth.current_context() AS ctx
                    WHERE ctx.tenant_id = agent.memory_candidate.tenant_id
                      AND ctx.resource_type = 'memory'
                      AND agent.memory_candidate.updated_by = ctx.actor_id
                      AND (
                            (
                                ctx.action IN ('memory_confirm_user', 'memory_confirm_tenant')
                                AND ctx.memory_id IS NOT NULL
                                AND agent.memory_candidate.id = ctx.memory_id
                                AND agent.memory_candidate.version = ctx.expected_version + 1
                                AND agent.memory_candidate.status = 'confirmed'
                                AND agent.memory_candidate.content = ''
                                AND agent.memory_candidate.confirmed_memory_id IS NOT NULL
                                AND (
                                    (
                                        ctx.action = 'memory_confirm_user'
                                        AND ctx.scope = 'user'
                                        AND agent.memory_candidate.scope = 'user'
                                        AND agent.memory_candidate.user_id = ctx.actor_id
                                        AND agent.memory_candidate.created_by = ctx.actor_id
                                    )
                                    OR (
                                        ctx.action = 'memory_confirm_tenant'
                                        AND ctx.scope = 'tenant'
                                        AND agent.memory_candidate.scope = 'tenant'
                                        AND agent.memory_candidate.user_id IS NULL
                                        AND ctx.allow_tenant_write = true
                                    )
                                )
                            )
                            OR (
                                ctx.action = 'memory_update'
                                AND agent.memory_candidate.id = ctx.memory_id
                                AND agent.memory_candidate.version = ctx.expected_version + 1
                                AND agent.memory_candidate.status = 'rejected'
                                AND agent.memory_candidate.content = ''
                                AND agent.memory_candidate.confirmed_memory_id IS NULL
                                AND (
                                    (
                                        agent.memory_candidate.scope = 'user'
                                        AND agent.memory_candidate.user_id = ctx.actor_id
                                    )
                                    OR (
                                        agent.memory_candidate.scope = 'tenant'
                                        AND agent.memory_candidate.user_id IS NULL
                                        AND ctx.allow_tenant_write
                                    )
                                )
                            )
                      )
                )
            )
    $update$;

    EXECUTE $guard$
        CREATE OR REPLACE FUNCTION agent.memory_candidate_context_write_guard()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = pg_catalog
        AS $body$
        DECLARE
            v_action pg_catalog.text;
            v_actor pg_catalog.uuid;
            v_memory pg_catalog.uuid;
        BEGIN
            IF current_user = 'agent_migrator' THEN
                RETURN NEW;
            END IF;
            SELECT ctx.action, ctx.actor_id, ctx.memory_id
            INTO v_action, v_actor, v_memory
            FROM auth.current_context() AS ctx;
            IF v_action IS NULL THEN
                RETURN NEW;
            END IF;
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
               OR NEW.user_id IS DISTINCT FROM OLD.user_id
               OR NEW.scope IS DISTINCT FROM OLD.scope
               OR NEW.memory_type IS DISTINCT FROM OLD.memory_type
               OR NEW.source IS DISTINCT FROM OLD.source
               OR NEW.source_conversation_id IS DISTINCT FROM OLD.source_conversation_id
               OR NEW.created_at IS DISTINCT FROM OLD.created_at
               OR NEW.created_by IS DISTINCT FROM OLD.created_by
               OR NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256
               OR NEW.version IS DISTINCT FROM OLD.version + 1
               OR NEW.updated_by IS DISTINCT FROM v_actor
            THEN
                RAISE EXCEPTION 'memory candidate write cannot change the bound resource'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            IF v_action IN ('memory_confirm_user', 'memory_confirm_tenant') THEN
                IF OLD.id IS DISTINCT FROM v_memory
                   OR OLD.status IS DISTINCT FROM 'pending'
                   OR NEW.status IS DISTINCT FROM 'confirmed'
                   OR NEW.content IS DISTINCT FROM ''
                   OR NEW.confirmed_memory_id IS NULL
                THEN
                    RAISE EXCEPTION 'memory candidate confirm can only close the bound pending row'
                        USING ERRCODE = 'insufficient_privilege';
                END IF;
                RETURN NEW;
            END IF;
            IF v_action = 'memory_update' THEN
                IF OLD.status IS DISTINCT FROM 'pending'
                   OR NEW.status IS DISTINCT FROM 'rejected'
                   OR NEW.content IS DISTINCT FROM ''
                   OR NEW.confirmed_memory_id IS NOT NULL
                THEN
                    RAISE EXCEPTION 'memory candidate reject can only close the pending row'
                        USING ERRCODE = 'insufficient_privilege';
                END IF;
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'memory candidate write is not allowed for this grant'
                USING ERRCODE = 'insufficient_privilege';
        END;
        $body$
    $guard$;
END
$candidate_confirm$;
