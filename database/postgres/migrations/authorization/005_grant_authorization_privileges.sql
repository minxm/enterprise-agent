-- Day73 formal authorization draft.
-- Not applied by Flyway or by agent-python/migrations.
-- Refuses databases enterprise, day71_auth_shadow, and day72_auth_shadow.
-- Requires this session to set auth.migration_confirm = formal-authorization-draft.
-- Removing that refusal is a separate approval. It is not granted by this file.
-- Login roles receive EXECUTE only. Table DML stays with the owner roles.

DO $guard$
BEGIN
    IF current_database() IN ('enterprise', 'day71_auth_shadow', 'day72_auth_shadow') THEN
        RAISE EXCEPTION 'formal authorization draft refuses database %', current_database();
    END IF;
    IF pg_catalog.current_setting('auth.migration_confirm', true) IS DISTINCT FROM 'formal-authorization-draft' THEN
        RAISE EXCEPTION 'set auth.migration_confirm = formal-authorization-draft for this session';
    END IF;
    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_roles
        WHERE rolname = current_user
          AND rolsuper
    ) THEN
        RAISE EXCEPTION 'formal authorization draft requires a superuser session';
    END IF;
END
$guard$;

DO $bundle$
BEGIN
    IF pg_catalog.current_setting('auth.phase1_bundle', true) IS DISTINCT FROM '002-005' THEN
        RAISE EXCEPTION '002, 003, 004, and 005 must run in one transaction';
    END IF;
END
$bundle$;
ALTER FUNCTION auth.retry_window() OWNER TO agent_auth_owner;
ALTER FUNCTION auth.terminate_issued_request(pg_catalog.text, pg_catalog.bool) OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.finish_existing_request(pg_catalog.text, pg_catalog.timestamptz) OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.lock_consumable_request(pg_catalog.uuid, pg_catalog.text) OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.mark_request_consumed(pg_catalog.uuid, pg_catalog.text) OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.revoke_unconsumed_grant(pg_catalog.uuid) OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.memory_claim_allowed(pg_catalog.text, pg_catalog.text, pg_catalog.bool, pg_catalog.bool, pg_catalog.uuid, pg_catalog.int4) OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.run_claim_allowed(pg_catalog.text, pg_catalog.text, pg_catalog.bool) OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.caller_proof_digest(pg_catalog.text) OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.issue_memory_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.text, pg_catalog.text, pg_catalog.uuid, pg_catalog.text, pg_catalog.bool, pg_catalog.bool, pg_catalog.text, pg_catalog.uuid, pg_catalog.int4, pg_catalog.timestamptz, pg_catalog.text) OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.issue_run_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.text, pg_catalog.text, pg_catalog.bool, pg_catalog.timestamptz, pg_catalog.text) OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.issue_expire_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.int4, pg_catalog.timestamptz, pg_catalog.text) OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.cleanup_expired_grants() OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.cleanup_retired_requests() OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.current_context() OWNER TO agent_auth_context_owner;
ALTER FUNCTION auth.consume_grant(pg_catalog.uuid, pg_catalog.text) OWNER TO agent_auth_context_owner;
ALTER FUNCTION auth.consume_expire_grant(pg_catalog.uuid, pg_catalog.text) OWNER TO agent_auth_context_owner;
ALTER FUNCTION auth.claim_expire_slot() OWNER TO agent_auth_context_owner;
ALTER FUNCTION auth.cleanup_finished_contexts() OWNER TO agent_auth_context_owner;
ALTER FUNCTION auth.consume_run_grant(pg_catalog.uuid, pg_catalog.text) OWNER TO agent_auth_run_owner;
ALTER FUNCTION auth.attach_run(pg_catalog.uuid) OWNER TO agent_auth_run_owner;
ALTER FUNCTION auth.revoke_run(pg_catalog.uuid) OWNER TO agent_auth_run_owner;
ALTER FUNCTION auth.cleanup_finished_runs() OWNER TO agent_auth_run_owner;

REVOKE ALL ON ALL TABLES IN SCHEMA auth FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA auth FROM PUBLIC;

GRANT USAGE ON SCHEMA auth TO
    agent_auth_grant_owner,
    agent_auth_context_owner,
    agent_auth_run_owner,
    agent_authorizer,
    agent_app,
    agent_migrator;

GRANT EXECUTE ON FUNCTION auth.caller_proof_digest(pg_catalog.text) TO
    agent_auth_grant_owner,
    agent_auth_context_owner,
    agent_auth_run_owner;
GRANT EXECUTE ON FUNCTION auth.maintenance_actor() TO
    agent_auth_grant_owner,
    agent_auth_context_owner,
    agent_auth_run_owner,
    agent_authorizer,
    agent_app,
    agent_migrator;
GRANT EXECUTE ON FUNCTION auth.retry_window() TO
    agent_auth_grant_owner,
    agent_auth_context_owner,
    agent_auth_run_owner;
GRANT EXECUTE ON FUNCTION auth.terminate_issued_request(pg_catalog.text, pg_catalog.bool) TO agent_auth_grant_owner;
GRANT EXECUTE ON FUNCTION auth.finish_existing_request(pg_catalog.text, pg_catalog.timestamptz) TO agent_auth_grant_owner;
GRANT EXECUTE ON FUNCTION auth.lock_consumable_request(pg_catalog.uuid, pg_catalog.text) TO
    agent_auth_context_owner,
    agent_auth_run_owner;
GRANT EXECUTE ON FUNCTION auth.mark_request_consumed(pg_catalog.uuid, pg_catalog.text) TO
    agent_auth_context_owner,
    agent_auth_run_owner;

GRANT SELECT, DELETE ON TABLE auth.authorization_grant TO agent_auth_context_owner;
GRANT SELECT, DELETE ON TABLE auth.expire_grant TO agent_auth_context_owner;
GRANT SELECT ON TABLE auth.authorization_request TO agent_auth_context_owner, agent_auth_run_owner;
GRANT SELECT ON TABLE auth.run_authorization TO agent_auth_context_owner;
GRANT EXECUTE ON FUNCTION auth.memory_claim_allowed(pg_catalog.text, pg_catalog.text, pg_catalog.bool, pg_catalog.bool, pg_catalog.uuid, pg_catalog.int4) TO agent_auth_context_owner;

GRANT SELECT, DELETE ON TABLE auth.run_grant TO agent_auth_run_owner;
GRANT UPDATE (run_id) ON TABLE auth.authorization_request TO agent_auth_run_owner;
GRANT SELECT, INSERT ON TABLE auth.transaction_context TO agent_auth_run_owner;
GRANT EXECUTE ON FUNCTION auth.run_claim_allowed(pg_catalog.text, pg_catalog.text, pg_catalog.bool) TO agent_auth_run_owner;

GRANT SELECT ON TABLE auth.run_authorization TO agent_auth_grant_owner;
GRANT SELECT ON TABLE auth.transaction_context TO agent_auth_grant_owner;

GRANT EXECUTE ON FUNCTION auth.issue_memory_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.text, pg_catalog.text, pg_catalog.uuid, pg_catalog.text, pg_catalog.bool, pg_catalog.bool, pg_catalog.text, pg_catalog.uuid, pg_catalog.int4, pg_catalog.timestamptz, pg_catalog.text) TO agent_authorizer;
GRANT EXECUTE ON FUNCTION auth.issue_run_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.text, pg_catalog.text, pg_catalog.bool, pg_catalog.timestamptz, pg_catalog.text) TO agent_authorizer;
GRANT EXECUTE ON FUNCTION auth.issue_expire_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.int4, pg_catalog.timestamptz, pg_catalog.text) TO agent_authorizer;
GRANT EXECUTE ON FUNCTION auth.revoke_run(pg_catalog.uuid) TO agent_authorizer;
GRANT EXECUTE ON FUNCTION auth.revoke_unconsumed_grant(pg_catalog.uuid) TO agent_authorizer;

GRANT EXECUTE ON FUNCTION auth.consume_grant(pg_catalog.uuid, pg_catalog.text) TO agent_app;
GRANT EXECUTE ON FUNCTION auth.consume_run_grant(pg_catalog.uuid, pg_catalog.text) TO agent_app;
GRANT EXECUTE ON FUNCTION auth.consume_expire_grant(pg_catalog.uuid, pg_catalog.text) TO agent_app;
GRANT EXECUTE ON FUNCTION auth.attach_run(pg_catalog.uuid) TO agent_app;
GRANT EXECUTE ON FUNCTION auth.current_context() TO agent_app, agent_migrator;
GRANT EXECUTE ON FUNCTION auth.claim_expire_slot() TO agent_app;

DO $acl$
DECLARE
    v_function text;
    v_grantee text;
    v_privilege text;
BEGIN
    IF has_schema_privilege('business_app', 'auth', 'USAGE') THEN
        RAISE EXCEPTION 'business_app must not receive auth usage';
    END IF;
    IF has_schema_privilege('public', 'auth', 'USAGE') THEN
        RAISE EXCEPTION 'public must not receive auth usage';
    END IF;
    FOREACH v_grantee IN ARRAY ARRAY['agent_authorizer', 'agent_app', 'agent_migrator', 'business_app']
    LOOP
        FOREACH v_privilege IN ARRAY ARRAY['INSERT', 'UPDATE', 'DELETE', 'TRUNCATE']
        LOOP
            IF EXISTS (
                SELECT 1
                FROM pg_catalog.pg_class AS relation
                JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
                WHERE namespace.nspname = 'auth'
                  AND relation.relkind = 'r'
                  AND has_table_privilege(v_grantee, relation.oid, v_privilege)
            ) THEN
                RAISE EXCEPTION '% still has % on an auth table', v_grantee, v_privilege;
            END IF;
        END LOOP;
    END LOOP;
    FOR v_function IN
        SELECT proname
        FROM pg_catalog.pg_proc AS procedure
        JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = procedure.pronamespace
        WHERE namespace.nspname = 'auth'
          AND has_function_privilege('public', procedure.oid, 'EXECUTE')
    LOOP
        RAISE EXCEPTION 'public still has EXECUTE on auth.%', v_function;
    END LOOP;
    IF NOT has_function_privilege('agent_authorizer', 'auth.issue_memory_grant(uuid,text,uuid,uuid,text,text,uuid,text,bool,bool,text,uuid,integer,timestamptz,text)', 'EXECUTE')
       OR NOT has_function_privilege('agent_authorizer', 'auth.issue_run_grant(uuid,text,uuid,uuid,text,text,bool,timestamptz,text)', 'EXECUTE')
       OR NOT has_function_privilege('agent_authorizer', 'auth.issue_expire_grant(uuid,text,uuid,uuid,integer,timestamptz,text)', 'EXECUTE')
       OR NOT has_function_privilege('agent_authorizer', 'auth.revoke_run(uuid)', 'EXECUTE')
       OR NOT has_function_privilege('agent_authorizer', 'auth.revoke_unconsumed_grant(uuid)', 'EXECUTE')
       OR has_function_privilege('agent_authorizer', 'auth.consume_grant(uuid,text)', 'EXECUTE')
       OR has_function_privilege('agent_authorizer', 'auth.attach_run(uuid)', 'EXECUTE')
       OR has_function_privilege('agent_authorizer', 'auth.finish_existing_request(text,timestamptz)', 'EXECUTE') THEN
        RAISE EXCEPTION 'agent_authorizer execute list does not match the Day72 matrix';
    END IF;
    IF NOT has_function_privilege('agent_app', 'auth.consume_grant(uuid,text)', 'EXECUTE')
       OR NOT has_function_privilege('agent_app', 'auth.consume_run_grant(uuid,text)', 'EXECUTE')
       OR NOT has_function_privilege('agent_app', 'auth.consume_expire_grant(uuid,text)', 'EXECUTE')
       OR NOT has_function_privilege('agent_app', 'auth.attach_run(uuid)', 'EXECUTE')
       OR NOT has_function_privilege('agent_app', 'auth.current_context()', 'EXECUTE')
       OR NOT has_function_privilege('agent_app', 'auth.claim_expire_slot()', 'EXECUTE')
       OR has_function_privilege('agent_app', 'auth.issue_memory_grant(uuid,text,uuid,uuid,text,text,uuid,text,bool,bool,text,uuid,integer,timestamptz,text)', 'EXECUTE')
       OR has_function_privilege('agent_app', 'auth.revoke_run(uuid)', 'EXECUTE') THEN
        RAISE EXCEPTION 'agent_app execute list does not match the Day72 matrix';
    END IF;
    IF NOT has_function_privilege('agent_migrator', 'auth.current_context()', 'EXECUTE')
       OR has_function_privilege('agent_migrator', 'auth.consume_grant(uuid,text)', 'EXECUTE')
       OR has_function_privilege('agent_migrator', 'auth.issue_memory_grant(uuid,text,uuid,uuid,text,text,uuid,text,bool,bool,text,uuid,integer,timestamptz,text)', 'EXECUTE')
       OR has_function_privilege('agent_migrator', 'auth.attach_run(uuid)', 'EXECUTE') THEN
        RAISE EXCEPTION 'agent_migrator execute list does not match the Day72 matrix';
    END IF;
    IF has_function_privilege('public', 'auth.cleanup_finished_contexts()', 'EXECUTE')
       OR has_function_privilege('business_app', 'auth.cleanup_finished_contexts()', 'EXECUTE')
       OR has_function_privilege('agent_app', 'auth.cleanup_finished_contexts()', 'EXECUTE')
       OR has_function_privilege('agent_authorizer', 'auth.cleanup_finished_contexts()', 'EXECUTE')
       OR has_function_privilege('agent_migrator', 'auth.cleanup_finished_contexts()', 'EXECUTE')
       OR NOT has_function_privilege('agent_auth_context_owner', 'auth.cleanup_finished_contexts()', 'EXECUTE') THEN
        RAISE EXCEPTION 'cleanup_finished_contexts must be executable only by agent_auth_context_owner';
    END IF;
END
$acl$;
