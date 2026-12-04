-- Remove only the Day65 prototype.
-- Run as the database superuser.
-- This does not drop agent, business, memory, checkpoint, knowledge, or Redis data.
-- It disconnects only sessions that logged in as the prototype roles.

SELECT pg_terminate_backend(pid)
FROM pg_stat_activity
WHERE usename IN ('agent_auth_proto_app', 'agent_auth_proto_issuer')
  AND pid <> pg_backend_pid();

DO $guard$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM pg_class AS relation
        JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        JOIN pg_roles AS owner ON owner.oid = relation.relowner
        WHERE owner.rolname IN (
            'agent_auth_proto_schema_owner',
            'agent_auth_proto_grant_owner',
            'agent_auth_proto_context_owner',
            'agent_auth_proto_data_owner',
            'agent_auth_proto_issuer',
            'agent_auth_proto_app'
        )
          AND namespace.nspname <> 'auth_proto'
          AND relation.relkind IN ('r', 'p', 'v', 'm', 'f', 'S')
    ) THEN
        RAISE EXCEPTION 'prototype role owns a relation outside auth_proto';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM pg_namespace AS namespace
        JOIN pg_roles AS owner ON owner.oid = namespace.nspowner
        WHERE owner.rolname IN (
            'agent_auth_proto_schema_owner',
            'agent_auth_proto_grant_owner',
            'agent_auth_proto_context_owner',
            'agent_auth_proto_data_owner',
            'agent_auth_proto_issuer',
            'agent_auth_proto_app'
        )
          AND namespace.nspname <> 'auth_proto'
          AND namespace.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
          AND namespace.nspname NOT LIKE 'pg_temp_%'
          AND namespace.nspname NOT LIKE 'pg_toast_temp_%'
    ) THEN
        RAISE EXCEPTION 'prototype role owns a schema other than auth_proto';
    END IF;
END
$guard$;

DROP SCHEMA IF EXISTS auth_proto CASCADE;

DO $revoke$
DECLARE
    database_name text := current_database();
    role_name text;
BEGIN
    FOREACH role_name IN ARRAY ARRAY['agent_auth_proto_app', 'agent_auth_proto_issuer']
    LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = role_name) THEN
            EXECUTE format('REVOKE ALL PRIVILEGES ON DATABASE %I FROM %I', database_name, role_name);
        END IF;
    END LOOP;
END
$revoke$;

DROP ROLE IF EXISTS agent_auth_proto_app;
DROP ROLE IF EXISTS agent_auth_proto_issuer;
DROP ROLE IF EXISTS agent_auth_proto_data_owner;
DROP ROLE IF EXISTS agent_auth_proto_context_owner;
DROP ROLE IF EXISTS agent_auth_proto_grant_owner;
DROP ROLE IF EXISTS agent_auth_proto_schema_owner;
