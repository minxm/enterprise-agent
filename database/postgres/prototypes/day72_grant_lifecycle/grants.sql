-- Day72 privileges. Login roles receive function EXECUTE only.
-- Owner-to-owner grants exist so SECURITY DEFINER functions can reach tables
-- they do not own. Those grants are not given to agent_authorizer or agent_app.

DO $guard$
BEGIN
    IF current_database() IS DISTINCT FROM 'day72_auth_shadow' THEN
        RAISE EXCEPTION 'day72 grants refuse database %', current_database();
    END IF;
END
$guard$;

ALTER FUNCTION auth.retry_window() OWNER TO agent_auth_owner;
ALTER FUNCTION auth.terminate_issued_request(pg_catalog.text, pg_catalog.bool) OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.finish_existing_request(pg_catalog.text, pg_catalog.timestamptz) OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.lock_consumable_request(pg_catalog.uuid, pg_catalog.text) OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.mark_request_consumed(pg_catalog.uuid, pg_catalog.text) OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.revoke_unconsumed_grant(pg_catalog.uuid) OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.memory_claim_allowed(pg_catalog.text, pg_catalog.text, pg_catalog.bool, pg_catalog.bool, pg_catalog.uuid, pg_catalog.int4) OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.run_claim_allowed(pg_catalog.text, pg_catalog.text, pg_catalog.bool) OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.issue_memory_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.text, pg_catalog.text, pg_catalog.uuid, pg_catalog.text, pg_catalog.bool, pg_catalog.bool, pg_catalog.text, pg_catalog.uuid, pg_catalog.int4, pg_catalog.timestamptz) OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.issue_run_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.text, pg_catalog.text, pg_catalog.bool, pg_catalog.timestamptz) OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.issue_expire_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.int4, pg_catalog.timestamptz) OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.cleanup_expired_grants() OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.cleanup_retired_requests() OWNER TO agent_auth_grant_owner;
ALTER FUNCTION auth.current_context() OWNER TO agent_auth_context_owner;
ALTER FUNCTION auth.consume_grant(pg_catalog.uuid) OWNER TO agent_auth_context_owner;
ALTER FUNCTION auth.consume_expire_grant(pg_catalog.uuid) OWNER TO agent_auth_context_owner;
ALTER FUNCTION auth.claim_expire_slot() OWNER TO agent_auth_context_owner;
ALTER FUNCTION auth.cleanup_finished_contexts() OWNER TO agent_auth_context_owner;
ALTER FUNCTION auth.consume_run_grant(pg_catalog.uuid) OWNER TO agent_auth_run_owner;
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

GRANT EXECUTE ON FUNCTION auth.issue_memory_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.text, pg_catalog.text, pg_catalog.uuid, pg_catalog.text, pg_catalog.bool, pg_catalog.bool, pg_catalog.text, pg_catalog.uuid, pg_catalog.int4, pg_catalog.timestamptz) TO agent_authorizer;
GRANT EXECUTE ON FUNCTION auth.issue_run_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.text, pg_catalog.text, pg_catalog.bool, pg_catalog.timestamptz) TO agent_authorizer;
GRANT EXECUTE ON FUNCTION auth.issue_expire_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.int4, pg_catalog.timestamptz) TO agent_authorizer;
GRANT EXECUTE ON FUNCTION auth.revoke_run(pg_catalog.uuid) TO agent_authorizer;
GRANT EXECUTE ON FUNCTION auth.revoke_unconsumed_grant(pg_catalog.uuid) TO agent_authorizer;

GRANT EXECUTE ON FUNCTION auth.consume_grant(pg_catalog.uuid) TO agent_app;
GRANT EXECUTE ON FUNCTION auth.consume_run_grant(pg_catalog.uuid) TO agent_app;
GRANT EXECUTE ON FUNCTION auth.consume_expire_grant(pg_catalog.uuid) TO agent_app;
GRANT EXECUTE ON FUNCTION auth.attach_run(pg_catalog.uuid) TO agent_app;
GRANT EXECUTE ON FUNCTION auth.current_context() TO agent_app, agent_migrator;
GRANT EXECUTE ON FUNCTION auth.claim_expire_slot() TO agent_app;
