-- Day73 formal authorization draft.
-- Not applied by Flyway or by agent-python/migrations.
-- Refuses databases enterprise, day71_auth_shadow, and day72_auth_shadow.
-- Requires this session to set auth.migration_confirm = formal-authorization-draft.
-- Removing that refusal is a separate approval. It is not granted by this file.

-- Phase 5 draft. Do not apply to production until every checkpoint and
-- thread_run transaction attaches its own run. Memory consumption is not enough.
-- permissive: add context policies and keep the GUC policies.
-- restrictive: only after the old pool is drained. This removes the GUC policies.
-- History reads and prune are still undesigned. The acknowledgement setting
-- does not supply that application design.

DO $checkpoint$
DECLARE
    v_phase text := pg_catalog.current_setting('auth.checkpoint_phase', true);
    v_table text;
BEGIN
    IF current_database() IN ('enterprise', 'day71_auth_shadow', 'day72_auth_shadow') THEN
        RAISE EXCEPTION 'formal authorization draft refuses database %', current_database();
    END IF;
    IF pg_catalog.current_setting('auth.migration_confirm', true) IS DISTINCT FROM 'formal-authorization-draft' THEN
        RAISE EXCEPTION 'set auth.migration_confirm = formal-authorization-draft for this session';
    END IF;
    IF pg_catalog.current_setting('auth.checkpoint_application_boundary', true)
           IS DISTINCT FROM 'attach-designed-history-still-open' THEN
        RAISE EXCEPTION 'checkpoint SQL is not approval to switch production Python';
    END IF;
    IF to_regprocedure('auth.attach_run(uuid)') IS NULL
       OR to_regprocedure('auth.current_context()') IS NULL THEN
        RAISE EXCEPTION 'phase 1 attach_run or current_context is missing';
    END IF;
    FOREACH v_table IN ARRAY ARRAY['checkpoints', 'checkpoint_blobs', 'checkpoint_writes', 'thread_run']
    LOOP
        IF NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_class AS relation
            JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
            WHERE namespace.nspname = 'agent'
              AND relation.relname = v_table
              AND relation.relrowsecurity
              AND relation.relforcerowsecurity
        ) THEN
            RAISE EXCEPTION 'agent.% must already force row level security', v_table;
        END IF;
    END LOOP;

    IF v_phase = 'permissive' THEN
        IF EXISTS (
            SELECT 1
            FROM pg_catalog.pg_policy AS policy
            JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
            JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
            WHERE namespace.nspname = 'agent'
              AND policy.polname IN ('checkpoint_context', 'thread_run_context')
        ) THEN
            RAISE EXCEPTION 'checkpoint context policies already exist';
        END IF;
        IF (
            SELECT count(*)
            FROM pg_catalog.pg_policy AS policy
            JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
            JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
            WHERE namespace.nspname = 'agent'
              AND (
                    (relation.relname IN ('checkpoints', 'checkpoint_blobs', 'checkpoint_writes')
                        AND policy.polname = 'checkpoint_tenant')
                    OR (relation.relname = 'thread_run' AND policy.polname = 'tenant_isolation')
              )
        ) <> 4 THEN
            RAISE EXCEPTION 'checkpoint or thread_run GUC policies are missing';
        END IF;
        FOREACH v_table IN ARRAY ARRAY['checkpoints', 'checkpoint_blobs', 'checkpoint_writes']
        LOOP
            EXECUTE format($policy$
                CREATE POLICY checkpoint_context ON agent.%I
                    AS PERMISSIVE
                    FOR ALL
                    TO agent_app
                    USING (
                        EXISTS (
                            SELECT 1
                            FROM auth.current_context() AS ctx
                            WHERE ctx.resource_type = 'knowledge'
                              AND ctx.run_id IS NOT NULL
                              AND ctx.thread_id = agent.%I.thread_id
                              AND split_part(agent.%I.thread_id, ':', 2) = ctx.tenant_id::text
                        )
                    )
                    WITH CHECK (
                        EXISTS (
                            SELECT 1
                            FROM auth.current_context() AS ctx
                            WHERE ctx.resource_type = 'knowledge'
                              AND ctx.run_id IS NOT NULL
                              AND ctx.thread_id = agent.%I.thread_id
                              AND split_part(agent.%I.thread_id, ':', 2) = ctx.tenant_id::text
                        )
                    )
            $policy$, v_table, v_table, v_table, v_table, v_table);
        END LOOP;
        EXECUTE $thread_policy$
            CREATE POLICY thread_run_context ON agent.thread_run
                AS PERMISSIVE
                FOR ALL
                TO agent_app
                USING (
                    EXISTS (
                        SELECT 1
                        FROM auth.current_context() AS ctx
                        WHERE ctx.resource_type = 'knowledge'
                          AND ctx.run_id IS NOT NULL
                          AND ctx.thread_id = agent.thread_run.thread_id
                          AND ctx.tenant_id = agent.thread_run.tenant_id
                    )
                )
                WITH CHECK (
                    EXISTS (
                        SELECT 1
                        FROM auth.current_context() AS ctx
                        WHERE ctx.resource_type = 'knowledge'
                          AND ctx.run_id IS NOT NULL
                          AND ctx.thread_id = agent.thread_run.thread_id
                          AND ctx.tenant_id = agent.thread_run.tenant_id
                    )
                )
        $thread_policy$;
    ELSIF v_phase = 'restrictive' THEN
        IF pg_catalog.current_setting('auth.confirm_old_python_drained', true) IS DISTINCT FROM 'yes' THEN
            RAISE EXCEPTION 'restrictive checkpoint policies require auth.confirm_old_python_drained = yes';
        END IF;
        IF (
            SELECT count(*)
            FROM pg_catalog.pg_policy AS policy
            JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
            JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
            WHERE namespace.nspname = 'agent'
              AND (
                    (relation.relname IN ('checkpoints', 'checkpoint_blobs', 'checkpoint_writes')
                        AND policy.polname = 'checkpoint_context')
                    OR (relation.relname = 'thread_run' AND policy.polname = 'thread_run_context')
              )
        ) <> 4 THEN
            RAISE EXCEPTION 'permissive checkpoint context policies must exist before the restrictive phase';
        END IF;
        EXECUTE 'DROP POLICY checkpoint_tenant ON agent.checkpoints';
        EXECUTE 'DROP POLICY checkpoint_tenant ON agent.checkpoint_blobs';
        EXECUTE 'DROP POLICY checkpoint_tenant ON agent.checkpoint_writes';
        EXECUTE 'DROP POLICY tenant_isolation ON agent.thread_run';
        FOREACH v_table IN ARRAY ARRAY['checkpoints', 'checkpoint_blobs', 'checkpoint_writes']
        LOOP
            EXECUTE format($restrictive$
                CREATE POLICY checkpoint_context_restrictive ON agent.%I
                    AS RESTRICTIVE
                    FOR ALL
                    USING (
                        current_user = 'agent_migrator'
                        OR EXISTS (
                            SELECT 1
                            FROM auth.current_context() AS ctx
                            WHERE ctx.resource_type = 'knowledge'
                              AND ctx.run_id IS NOT NULL
                              AND ctx.thread_id = agent.%I.thread_id
                              AND split_part(agent.%I.thread_id, ':', 2) = ctx.tenant_id::text
                        )
                    )
                    WITH CHECK (
                        current_user = 'agent_migrator'
                        OR EXISTS (
                            SELECT 1
                            FROM auth.current_context() AS ctx
                            WHERE ctx.resource_type = 'knowledge'
                              AND ctx.run_id IS NOT NULL
                              AND ctx.thread_id = agent.%I.thread_id
                              AND split_part(agent.%I.thread_id, ':', 2) = ctx.tenant_id::text
                        )
                    )
            $restrictive$, v_table, v_table, v_table, v_table, v_table);
        END LOOP;
        EXECUTE $thread_restrictive$
            CREATE POLICY thread_run_context_restrictive ON agent.thread_run
                AS RESTRICTIVE
                FOR ALL
                USING (
                    current_user = 'agent_migrator'
                    OR EXISTS (
                        SELECT 1
                        FROM auth.current_context() AS ctx
                        WHERE ctx.resource_type = 'knowledge'
                          AND ctx.run_id IS NOT NULL
                          AND ctx.thread_id = agent.thread_run.thread_id
                          AND ctx.tenant_id = agent.thread_run.tenant_id
                    )
                )
                WITH CHECK (
                    current_user = 'agent_migrator'
                    OR EXISTS (
                        SELECT 1
                        FROM auth.current_context() AS ctx
                        WHERE ctx.resource_type = 'knowledge'
                          AND ctx.run_id IS NOT NULL
                          AND ctx.thread_id = agent.thread_run.thread_id
                          AND ctx.tenant_id = agent.thread_run.tenant_id
                    )
                )
        $thread_restrictive$;
    ELSE
        RAISE EXCEPTION 'set auth.checkpoint_phase to permissive or restrictive';
    END IF;
END
$checkpoint$;
