-- Day73 formal authorization draft.
-- Not applied by Flyway or by agent-python/migrations.
-- Refuses databases enterprise, day71_auth_shadow, and day72_auth_shadow.
-- Requires this session to set auth.migration_confirm = formal-authorization-draft.
-- Removing that refusal is a separate approval. It is not granted by this file.

-- Phase 4 boundary check. Run tables and functions already exist from phase 1.
-- This file grants nothing and does not change knowledge policies.
-- Knowledge document RLS stays on app.tenant_id until ingest, retrieval,
-- keyword retrieval, vectorization, and evaluation no longer use tenant_transaction.

DO $boundary$
DECLARE
    v_policy text;
BEGIN
    IF current_database() IN ('enterprise', 'day71_auth_shadow', 'day72_auth_shadow') THEN
        RAISE EXCEPTION 'formal authorization draft refuses database %', current_database();
    END IF;
    IF pg_catalog.current_setting('auth.migration_confirm', true) IS DISTINCT FROM 'formal-authorization-draft' THEN
        RAISE EXCEPTION 'set auth.migration_confirm = formal-authorization-draft for this session';
    END IF;
    IF to_regprocedure('auth.issue_run_grant(uuid,text,uuid,uuid,text,text,bool,timestamptz)') IS NULL
       OR to_regprocedure('auth.attach_run(uuid)') IS NULL
       OR to_regprocedure('auth.revoke_run(uuid)') IS NULL
       OR to_regprocedure('auth.consume_run_grant(uuid)') IS NULL THEN
        RAISE EXCEPTION 'phase 1 run functions are missing';
    END IF;
    IF to_regclass('agent.knowledge_document') IS NULL
       OR to_regclass('agent.knowledge_chunk') IS NULL THEN
        RAISE EXCEPTION 'knowledge tables are absent; refusing a partial boundary check';
    END IF;
    FOR v_policy IN
        SELECT relation.relname || '.' || policy.polname
        FROM pg_catalog.pg_policy AS policy
        JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
        JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE namespace.nspname = 'agent'
          AND relation.relname IN ('knowledge_document', 'knowledge_chunk')
          AND (
                policy.polname ILIKE '%context%'
                OR COALESCE(pg_catalog.pg_get_expr(policy.polqual, policy.polrelid), '') ILIKE '%current_context%'
                OR COALESCE(pg_catalog.pg_get_expr(policy.polqual, policy.polrelid), '') ILIKE '%auth.%'
                OR COALESCE(pg_catalog.pg_get_expr(policy.polwithcheck, policy.polrelid), '') ILIKE '%current_context%'
                OR COALESCE(pg_catalog.pg_get_expr(policy.polwithcheck, policy.polrelid), '') ILIKE '%auth.%'
          )
    LOOP
        RAISE EXCEPTION 'knowledge policy % already depends on authorization context', v_policy;
    END LOOP;
END
$boundary$;
