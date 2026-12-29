-- Candidate Grant policies for databases that already created agent.memory_candidate.
-- Not applied by Flyway or by agent-python/migrations.
-- Refuses databases enterprise, day71_auth_shadow, and day72_auth_shadow.
-- Requires this session to set auth.migration_confirm = formal-authorization-draft.
-- The policy body is the same as agent-python/migrations/011_memory_candidate_grant_policies.sql.

DO $candidate_grant_draft$
BEGIN
    IF current_database() IN ('enterprise', 'day71_auth_shadow', 'day72_auth_shadow') THEN
        RAISE EXCEPTION 'formal authorization draft refuses database %', current_database();
    END IF;
    IF pg_catalog.current_setting('auth.migration_confirm', true) IS DISTINCT FROM 'formal-authorization-draft' THEN
        RAISE EXCEPTION 'set auth.migration_confirm = formal-authorization-draft for this session';
    END IF;
    IF to_regprocedure('auth.current_context()') IS NULL THEN
        RAISE EXCEPTION 'phase 1 current_context() is missing';
    END IF;
    IF to_regclass('agent.memory_candidate') IS NULL THEN
        RAISE EXCEPTION 'agent.memory_candidate is missing';
    END IF;
END
$candidate_grant_draft$;
-- Candidate Grant policies. Legacy databases without auth.current_context()
-- keep the 010 GUC policies. Grant databases install context policies and
-- turn the candidate GUC path off while a consumed grant is bound.
-- This script does not grant extra table privileges, does not change
-- consume_grant, and does not fall back to Legacy when grant material is missing.

DO $candidate_grant$
BEGIN
    IF to_regclass('agent.memory_candidate') IS NULL THEN
        RAISE EXCEPTION 'agent.memory_candidate is missing';
    END IF;
    IF to_regprocedure('auth.current_context()') IS NULL THEN
        RETURN;
    END IF;
    IF NOT has_schema_privilege(current_user, 'auth', 'USAGE')
       OR NOT has_function_privilege(current_user, 'auth.current_context()', 'EXECUTE') THEN
        RAISE EXCEPTION 'agent_migrator cannot install candidate grant policies';
    END IF;
    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_policy AS policy
        JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
        JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE namespace.nspname = 'agent'
          AND relation.relname = 'memory_candidate'
          AND policy.polname = 'memory_candidate_context_select'
    ) THEN
        RETURN;
    END IF;

    EXECUTE $guc_user$
        DROP POLICY memory_candidate_user ON agent.memory_candidate
    $guc_user$;
    EXECUTE $guc_user_create$
        CREATE POLICY memory_candidate_user ON agent.memory_candidate
            USING (
                tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
                AND scope = 'user'
                AND user_id = NULLIF(current_setting('app.actor_id', true), '')::uuid
                AND NOT EXISTS (SELECT 1 FROM auth.current_context())
            )
            WITH CHECK (
                tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
                AND scope = 'user'
                AND user_id = NULLIF(current_setting('app.actor_id', true), '')::uuid
                AND NOT EXISTS (SELECT 1 FROM auth.current_context())
            )
    $guc_user_create$;

    EXECUTE $guc_read$
        DROP POLICY memory_candidate_tenant_read ON agent.memory_candidate
    $guc_read$;
    EXECUTE $guc_read_create$
        CREATE POLICY memory_candidate_tenant_read ON agent.memory_candidate
            FOR SELECT
            USING (
                tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
                AND scope = 'tenant'
                AND (
                    current_setting('app.tenant_memory_read', true) = 'on'
                    OR current_setting('app.tenant_memory_write', true) = 'on'
                )
                AND NOT EXISTS (SELECT 1 FROM auth.current_context())
            )
    $guc_read_create$;

    EXECUTE $guc_insert$
        DROP POLICY memory_candidate_tenant_insert ON agent.memory_candidate
    $guc_insert$;
    EXECUTE $guc_insert_create$
        CREATE POLICY memory_candidate_tenant_insert ON agent.memory_candidate
            FOR INSERT
            WITH CHECK (
                tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
                AND scope = 'tenant'
                AND current_setting('app.tenant_memory_write', true) = 'on'
                AND NOT EXISTS (SELECT 1 FROM auth.current_context())
            )
    $guc_insert_create$;

    EXECUTE $guc_update$
        DROP POLICY memory_candidate_tenant_update ON agent.memory_candidate
    $guc_update$;
    EXECUTE $guc_update_create$
        CREATE POLICY memory_candidate_tenant_update ON agent.memory_candidate
            FOR UPDATE
            USING (
                tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
                AND scope = 'tenant'
                AND current_setting('app.tenant_memory_write', true) = 'on'
                AND NOT EXISTS (SELECT 1 FROM auth.current_context())
            )
            WITH CHECK (
                tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
                AND scope = 'tenant'
                AND current_setting('app.tenant_memory_write', true) = 'on'
                AND NOT EXISTS (SELECT 1 FROM auth.current_context())
            )
    $guc_update_create$;

    EXECUTE $select$
        CREATE POLICY memory_candidate_context_select ON agent.memory_candidate
            AS PERMISSIVE
            FOR SELECT
            TO agent_app
            USING (
                EXISTS (
                    SELECT 1
                    FROM auth.current_context() AS ctx
                    WHERE ctx.tenant_id = agent.memory_candidate.tenant_id
                      AND ctx.resource_type = 'memory'
                      AND (
                            (
                                ctx.action = 'memory_list_user'
                                AND agent.memory_candidate.scope = 'user'
                                AND agent.memory_candidate.user_id = ctx.actor_id
                                AND agent.memory_candidate.status = 'pending'
                                AND ctx.allow_tenant_read = false
                                AND ctx.allow_tenant_write = false
                            )
                            OR (
                                ctx.action = 'memory_list_tenant'
                                AND agent.memory_candidate.scope = 'tenant'
                                AND agent.memory_candidate.user_id IS NULL
                                AND agent.memory_candidate.status = 'pending'
                                AND ctx.allow_tenant_read = true
                                AND ctx.allow_tenant_write = false
                            )
                            OR (
                                ctx.action = 'memory_list_visible'
                                AND agent.memory_candidate.status = 'pending'
                                AND ctx.allow_tenant_read = true
                                AND ctx.allow_tenant_write = false
                                AND (
                                    agent.memory_candidate.scope = 'tenant'
                                    OR (
                                        agent.memory_candidate.scope = 'user'
                                        AND agent.memory_candidate.user_id = ctx.actor_id
                                    )
                                )
                            )
                            OR (
                                ctx.action = 'memory_get'
                                AND agent.memory_candidate.id = ctx.memory_id
                                AND ctx.allow_tenant_write = false
                                AND (
                                    (
                                        agent.memory_candidate.scope = 'user'
                                        AND agent.memory_candidate.user_id = ctx.actor_id
                                    )
                                    OR (
                                        agent.memory_candidate.scope = 'tenant'
                                        AND agent.memory_candidate.user_id IS NULL
                                        AND ctx.allow_tenant_read = true
                                    )
                                )
                            )
                      )
                )
            )
    $select$;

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
                      AND (
                            (
                                ctx.action = 'memory_create_user'
                                AND ctx.scope = 'user'
                                AND agent.memory_candidate.scope = 'user'
                                AND agent.memory_candidate.user_id = ctx.actor_id
                                AND agent.memory_candidate.created_by = ctx.actor_id
                                AND ctx.allow_tenant_read = false
                                AND ctx.allow_tenant_write = false
                            )
                            OR (
                                ctx.action = 'memory_create_tenant'
                                AND ctx.scope = 'tenant'
                                AND agent.memory_candidate.scope = 'tenant'
                                AND agent.memory_candidate.user_id IS NULL
                                AND ctx.allow_tenant_write = true
                            )
                      )
                      AND (
                            (
                                agent.memory_candidate.status = 'pending'
                                AND agent.memory_candidate.version >= 1
                            )
                            OR (
                                agent.memory_candidate.status = 'confirmed'
                                AND agent.memory_candidate.content = ''
                                AND agent.memory_candidate.confirmed_memory_id IS NOT NULL
                            )
                      )
                )
            )
    $select_create$;

    EXECUTE $select_update$
        CREATE POLICY memory_candidate_context_select_update ON agent.memory_candidate
            AS PERMISSIVE
            FOR SELECT
            TO agent_app
            USING (
                EXISTS (
                    SELECT 1
                    FROM auth.current_context() AS ctx
                    WHERE ctx.action = 'memory_update'
                      AND ctx.resource_type = 'memory'
                      AND ctx.tenant_id = agent.memory_candidate.tenant_id
                      AND agent.memory_candidate.id = ctx.memory_id
                      AND agent.memory_candidate.version IN (ctx.expected_version, ctx.expected_version + 1)
                      AND (
                            (
                                agent.memory_candidate.version = ctx.expected_version
                                AND agent.memory_candidate.status = 'pending'
                            )
                            OR (
                                agent.memory_candidate.version = ctx.expected_version + 1
                                AND agent.memory_candidate.status = 'rejected'
                                AND agent.memory_candidate.content = ''
                            )
                      )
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
    $select_update$;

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
                      AND agent.memory_candidate.created_by = ctx.actor_id
                      AND agent.memory_candidate.status = 'pending'
                      AND agent.memory_candidate.version = 1
                      AND agent.memory_candidate.source = 'model_extract'
                      AND agent.memory_candidate.confirmed_memory_id IS NULL
                      AND (
                            (
                                ctx.action = 'memory_create_user'
                                AND ctx.scope = 'user'
                                AND agent.memory_candidate.scope = 'user'
                                AND agent.memory_candidate.user_id = ctx.actor_id
                                AND ctx.allow_tenant_read = false
                                AND ctx.allow_tenant_write = false
                            )
                            OR (
                                ctx.action = 'memory_create_tenant'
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
                                ctx.action IN ('memory_create_user', 'memory_create_tenant')
                                AND agent.memory_candidate.status = 'pending'
                                AND (
                                    (
                                        ctx.action = 'memory_create_user'
                                        AND ctx.scope = 'user'
                                        AND agent.memory_candidate.scope = 'user'
                                        AND agent.memory_candidate.user_id = ctx.actor_id
                                        AND agent.memory_candidate.created_by = ctx.actor_id
                                        AND ctx.allow_tenant_write = false
                                    )
                                    OR (
                                        ctx.action = 'memory_create_tenant'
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
                                ctx.action IN ('memory_create_user', 'memory_create_tenant')
                                AND agent.memory_candidate.status = 'confirmed'
                                AND agent.memory_candidate.content = ''
                                AND agent.memory_candidate.confirmed_memory_id IS NOT NULL
                                AND (
                                    (
                                        ctx.action = 'memory_create_user'
                                        AND ctx.scope = 'user'
                                        AND agent.memory_candidate.scope = 'user'
                                        AND agent.memory_candidate.user_id = ctx.actor_id
                                        AND agent.memory_candidate.created_by = ctx.actor_id
                                    )
                                    OR (
                                        ctx.action = 'memory_create_tenant'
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

    IF to_regprocedure('agent.memory_candidate_context_write_guard()') IS NULL THEN
        EXECUTE $guard$
            CREATE FUNCTION agent.memory_candidate_context_write_guard()
            RETURNS trigger
            LANGUAGE plpgsql
            SET search_path = pg_catalog
            AS $body$
            DECLARE
                v_action pg_catalog.text;
                v_actor pg_catalog.uuid;
            BEGIN
                IF current_user = 'agent_migrator' THEN
                    RETURN NEW;
                END IF;
                SELECT ctx.action, ctx.actor_id
                INTO v_action, v_actor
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
                IF v_action IN ('memory_create_user', 'memory_create_tenant') THEN
                    IF OLD.status IS DISTINCT FROM 'pending'
                       OR NEW.status IS DISTINCT FROM 'confirmed'
                       OR NEW.content IS DISTINCT FROM ''
                       OR NEW.confirmed_memory_id IS NULL
                    THEN
                        RAISE EXCEPTION 'memory candidate confirm can only close the pending row'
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
        EXECUTE 'REVOKE ALL ON FUNCTION agent.memory_candidate_context_write_guard() FROM PUBLIC';
        EXECUTE 'GRANT EXECUTE ON FUNCTION agent.memory_candidate_context_write_guard() TO agent_app, agent_migrator';
        EXECUTE $trigger$
            CREATE TRIGGER memory_candidate_context_write_guard
                BEFORE UPDATE ON agent.memory_candidate
                FOR EACH ROW
                EXECUTE FUNCTION agent.memory_candidate_context_write_guard()
        $trigger$;
    END IF;

    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_policy AS policy
        JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
        JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE namespace.nspname = 'agent'
          AND relation.relname = 'memory_item'
          AND policy.polname = 'memory_item_context_restrictive'
    ) THEN
        EXECUTE 'DROP POLICY IF EXISTS memory_candidate_user ON agent.memory_candidate';
        EXECUTE 'DROP POLICY IF EXISTS memory_candidate_tenant_read ON agent.memory_candidate';
        EXECUTE 'DROP POLICY IF EXISTS memory_candidate_tenant_insert ON agent.memory_candidate';
        EXECUTE 'DROP POLICY IF EXISTS memory_candidate_tenant_update ON agent.memory_candidate';
        IF NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_policy AS policy
            JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
            JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
            WHERE namespace.nspname = 'agent'
              AND relation.relname = 'memory_candidate'
              AND policy.polname = 'memory_candidate_context_restrictive'
        ) THEN
            EXECUTE $restrict$
                CREATE POLICY memory_candidate_context_restrictive ON agent.memory_candidate
                    AS RESTRICTIVE
                    FOR ALL
                    USING (
                        current_user = 'agent_migrator'
                        OR EXISTS (
                            SELECT 1
                            FROM auth.current_context() AS ctx
                            WHERE ctx.xact_id = pg_catalog.pg_current_xact_id()
                              AND ctx.tenant_id = agent.memory_candidate.tenant_id
                              AND ctx.resource_type = 'memory'
                        )
                    )
                    WITH CHECK (
                        current_user = 'agent_migrator'
                        OR EXISTS (
                            SELECT 1
                            FROM auth.current_context() AS ctx
                            WHERE ctx.xact_id = pg_catalog.pg_current_xact_id()
                              AND ctx.tenant_id = agent.memory_candidate.tenant_id
                              AND ctx.resource_type = 'memory'
                        )
                    )
            $restrict$;
        END IF;
    END IF;
END
$candidate_grant$;
