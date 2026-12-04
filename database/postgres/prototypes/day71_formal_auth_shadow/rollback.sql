-- Remove Day71 objects from the independent shadow database only.
-- Do not run this against the production database.
-- Dropping the shadow Docker volume is the infrastructure rollback.
-- This script does not use a blanket drop of unrelated databases.

DO $guard$
BEGIN
    IF current_database() IS DISTINCT FROM 'day71_auth_shadow' THEN
        RAISE EXCEPTION 'day71 rollback refuses database %', current_database();
    END IF;
END
$guard$;

DROP SCHEMA IF EXISTS shadow_agent CASCADE;
DROP SCHEMA IF EXISTS business CASCADE;
DROP SCHEMA IF EXISTS auth CASCADE;

DROP ROLE IF EXISTS day71_public_probe;
DROP ROLE IF EXISTS business_app;
DROP ROLE IF EXISTS agent_app;
DROP ROLE IF EXISTS agent_migrator;
DROP ROLE IF EXISTS agent_authorizer;
DROP ROLE IF EXISTS agent_auth_run_owner;
DROP ROLE IF EXISTS agent_auth_context_owner;
DROP ROLE IF EXISTS agent_auth_grant_owner;
DROP ROLE IF EXISTS agent_auth_owner;
