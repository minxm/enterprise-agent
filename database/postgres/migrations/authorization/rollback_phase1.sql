-- Removes an empty formal auth schema and the five formal roles.
-- Refuses when any policy references auth, when a ledger or grant row exists,
-- or when the database is enterprise, day71_auth_shadow, or day72_auth_shadow.
-- Does not drop prototype schemas, prototype roles, agent data, or Docker volumes.
-- Does not use CASCADE.

\set ON_ERROR_STOP on

DO $rollback$
DECLARE
    v_reference text;
    v_rows bigint;
BEGIN
    IF current_database() IN ('enterprise', 'day71_auth_shadow', 'day72_auth_shadow') THEN
        RAISE EXCEPTION 'formal authorization rollback refuses database %', current_database();
    END IF;
    IF pg_catalog.current_setting('auth.migration_confirm', true) IS DISTINCT FROM 'formal-authorization-rollback' THEN
        RAISE EXCEPTION 'set auth.migration_confirm = formal-authorization-rollback for this session';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = current_user AND rolsuper
    ) THEN
        RAISE EXCEPTION 'formal authorization rollback requires a superuser session';
    END IF;
    IF to_regnamespace('auth') IS NULL THEN
        RAISE EXCEPTION 'auth schema is absent; formal roles were not dropped';
    END IF;
    SELECT relation_namespace.nspname || '.' || relation.relname || '.' || policy.polname
    INTO v_reference
    FROM pg_catalog.pg_policy AS policy
    JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
    JOIN pg_catalog.pg_namespace AS relation_namespace ON relation_namespace.oid = relation.relnamespace
    WHERE relation_namespace.nspname <> 'auth'
      AND (
            COALESCE(pg_catalog.pg_get_expr(policy.polqual, policy.polrelid), '') ILIKE '%auth.%'
            OR COALESCE(pg_catalog.pg_get_expr(policy.polwithcheck, policy.polrelid), '') ILIKE '%auth.%'
      )
    LIMIT 1;
    IF v_reference IS NOT NULL THEN
        RAISE EXCEPTION 'policy % still references auth', v_reference;
    END IF;
    IF to_regclass('auth.authorization_request') IS NOT NULL THEN
        EXECUTE 'SELECT count(*) FROM auth.authorization_request' INTO v_rows;
        IF v_rows > 0 THEN
            RAISE EXCEPTION 'auth ledger, grants, runs, or contexts are not empty';
        END IF;
    END IF;
    IF to_regclass('auth.authorization_grant') IS NOT NULL THEN
        EXECUTE 'SELECT count(*) FROM auth.authorization_grant' INTO v_rows;
        IF v_rows > 0 THEN
            RAISE EXCEPTION 'auth ledger, grants, runs, or contexts are not empty';
        END IF;
    END IF;
    IF to_regclass('auth.run_grant') IS NOT NULL THEN
        EXECUTE 'SELECT count(*) FROM auth.run_grant' INTO v_rows;
        IF v_rows > 0 THEN
            RAISE EXCEPTION 'auth ledger, grants, runs, or contexts are not empty';
        END IF;
    END IF;
    IF to_regclass('auth.expire_grant') IS NOT NULL THEN
        EXECUTE 'SELECT count(*) FROM auth.expire_grant' INTO v_rows;
        IF v_rows > 0 THEN
            RAISE EXCEPTION 'auth ledger, grants, runs, or contexts are not empty';
        END IF;
    END IF;
    IF to_regclass('auth.run_authorization') IS NOT NULL THEN
        EXECUTE 'SELECT count(*) FROM auth.run_authorization' INTO v_rows;
        IF v_rows > 0 THEN
            RAISE EXCEPTION 'auth ledger, grants, runs, or contexts are not empty';
        END IF;
    END IF;
    IF to_regclass('auth.transaction_context') IS NOT NULL THEN
        EXECUTE 'SELECT count(*) FROM auth.transaction_context' INTO v_rows;
        IF v_rows > 0 THEN
            RAISE EXCEPTION 'auth ledger, grants, runs, or contexts are not empty';
        END IF;
    END IF;
END
$rollback$;

DO $drop_triggers$
BEGIN
    IF to_regclass('auth.authorization_grant') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS authorization_grant_scope_frozen ON auth.authorization_grant';
    END IF;
    IF to_regclass('auth.run_grant') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS run_grant_scope_frozen ON auth.run_grant';
    END IF;
    IF to_regclass('auth.expire_grant') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS expire_grant_scope_frozen ON auth.expire_grant';
    END IF;
    IF to_regclass('auth.authorization_request') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS authorization_request_scope_frozen ON auth.authorization_request';
    END IF;
    IF to_regclass('auth.run_authorization') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS run_authorization_scope_frozen ON auth.run_authorization';
    END IF;
END
$drop_triggers$;

DROP FUNCTION IF EXISTS auth.grant_scope_frozen();

DROP FUNCTION IF EXISTS auth.cleanup_retired_requests();
DROP FUNCTION IF EXISTS auth.cleanup_finished_runs();
DROP FUNCTION IF EXISTS auth.cleanup_finished_contexts();
DROP FUNCTION IF EXISTS auth.cleanup_expired_grants();
DROP FUNCTION IF EXISTS auth.claim_expire_slot();
DROP FUNCTION IF EXISTS auth.consume_expire_grant(pg_catalog.uuid, pg_catalog.text);
DROP FUNCTION IF EXISTS auth.consume_expire_grant(pg_catalog.uuid);
DROP FUNCTION IF EXISTS auth.revoke_run(pg_catalog.uuid);
DROP FUNCTION IF EXISTS auth.attach_run(pg_catalog.uuid);
DROP FUNCTION IF EXISTS auth.consume_run_grant(pg_catalog.uuid, pg_catalog.text);
DROP FUNCTION IF EXISTS auth.consume_run_grant(pg_catalog.uuid);
DROP FUNCTION IF EXISTS auth.consume_grant(pg_catalog.uuid, pg_catalog.text);
DROP FUNCTION IF EXISTS auth.consume_grant(pg_catalog.uuid);
DROP FUNCTION IF EXISTS auth.current_context();
DROP FUNCTION IF EXISTS auth.issue_expire_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.int4, pg_catalog.timestamptz, pg_catalog.text);
DROP FUNCTION IF EXISTS auth.issue_expire_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.int4, pg_catalog.timestamptz);
DROP FUNCTION IF EXISTS auth.issue_run_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.text, pg_catalog.text, pg_catalog.bool, pg_catalog.timestamptz, pg_catalog.text);
DROP FUNCTION IF EXISTS auth.issue_run_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.text, pg_catalog.text, pg_catalog.bool, pg_catalog.timestamptz);
DROP FUNCTION IF EXISTS auth.issue_memory_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.text, pg_catalog.text, pg_catalog.uuid, pg_catalog.text, pg_catalog.bool, pg_catalog.bool, pg_catalog.text, pg_catalog.uuid, pg_catalog.int4, pg_catalog.timestamptz, pg_catalog.text);
DROP FUNCTION IF EXISTS auth.issue_memory_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.text, pg_catalog.text, pg_catalog.uuid, pg_catalog.text, pg_catalog.bool, pg_catalog.bool, pg_catalog.text, pg_catalog.uuid, pg_catalog.int4, pg_catalog.timestamptz);
DROP FUNCTION IF EXISTS auth.caller_proof_digest(pg_catalog.text);
DROP FUNCTION IF EXISTS auth.run_claim_allowed(pg_catalog.text, pg_catalog.text, pg_catalog.bool);
DROP FUNCTION IF EXISTS auth.memory_claim_allowed(pg_catalog.text, pg_catalog.text, pg_catalog.bool, pg_catalog.bool, pg_catalog.uuid, pg_catalog.int4);
DROP FUNCTION IF EXISTS auth.revoke_unconsumed_grant(pg_catalog.uuid);
DROP FUNCTION IF EXISTS auth.mark_request_consumed(pg_catalog.uuid, pg_catalog.text);
DROP FUNCTION IF EXISTS auth.lock_consumable_request(pg_catalog.uuid, pg_catalog.text);
DROP FUNCTION IF EXISTS auth.finish_existing_request(pg_catalog.text, pg_catalog.timestamptz);
DROP FUNCTION IF EXISTS auth.terminate_issued_request(pg_catalog.text, pg_catalog.bool);
DROP FUNCTION IF EXISTS auth.retry_window();

DROP TABLE IF EXISTS auth.transaction_context;
DROP TABLE IF EXISTS auth.run_authorization;
DROP TABLE IF EXISTS auth.expire_grant;
DROP TABLE IF EXISTS auth.run_grant;
DROP TABLE IF EXISTS auth.authorization_grant;
DROP TABLE IF EXISTS auth.authorization_request;
DROP TABLE IF EXISTS auth.schema_version;
DROP FUNCTION IF EXISTS auth.maintenance_actor();
DROP SCHEMA auth RESTRICT;

SELECT format('REVOKE ALL ON DATABASE %I FROM agent_authorizer', current_database())
WHERE EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'agent_authorizer')
\gexec

DROP ROLE IF EXISTS agent_authorizer;
DROP ROLE IF EXISTS agent_auth_run_owner;
DROP ROLE IF EXISTS agent_auth_context_owner;
DROP ROLE IF EXISTS agent_auth_grant_owner;
DROP ROLE IF EXISTS agent_auth_owner;
