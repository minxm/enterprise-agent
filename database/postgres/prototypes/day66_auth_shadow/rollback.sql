-- Remove only the Day66 shadow.
-- Run as the database superuser.
-- This does not drop auth_proto, agent, business, memory, checkpoint, knowledge, or Redis data.

SELECT pg_terminate_backend(pid)
FROM pg_stat_activity
WHERE usename IN ('agent_auth_shadow_app', 'agent_auth_shadow_authorizer')
  AND pid <> pg_backend_pid();

DO $guard$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM pg_class AS relation
        JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        JOIN pg_roles AS owner ON owner.oid = relation.relowner
        WHERE owner.rolname IN (
            'agent_auth_shadow_owner',
            'agent_auth_shadow_grant_owner',
            'agent_auth_shadow_context_owner',
            'agent_auth_shadow_run_owner',
            'agent_auth_shadow_data_owner',
            'agent_auth_shadow_authorizer',
            'agent_auth_shadow_app'
        )
          AND namespace.nspname <> 'auth_shadow'
          AND relation.relkind IN ('r', 'p', 'v', 'm', 'f', 'S')
    ) THEN
        RAISE EXCEPTION 'shadow role owns a relation outside auth_shadow';
    END IF;
END
$guard$;

DROP SCHEMA IF EXISTS auth_shadow CASCADE;

DO $revoke$
DECLARE
    database_name text := current_database();
    role_name text;
BEGIN
    FOREACH role_name IN ARRAY ARRAY[
        'agent_auth_shadow_app',
        'agent_auth_shadow_authorizer'
    ]
    LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = role_name) THEN
            EXECUTE format('REVOKE ALL PRIVILEGES ON DATABASE %I FROM %I', database_name, role_name);
        END IF;
    END LOOP;
END
$revoke$;

DROP ROLE IF EXISTS agent_auth_shadow_app;
DROP ROLE IF EXISTS agent_auth_shadow_authorizer;
DROP ROLE IF EXISTS agent_auth_shadow_data_owner;
DROP ROLE IF EXISTS agent_auth_shadow_run_owner;
DROP ROLE IF EXISTS agent_auth_shadow_context_owner;
DROP ROLE IF EXISTS agent_auth_shadow_grant_owner;
DROP ROLE IF EXISTS agent_auth_shadow_owner;
