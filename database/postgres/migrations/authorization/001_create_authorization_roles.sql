-- Day73 formal authorization draft.
-- Not applied by Flyway or by agent-python/migrations.
-- Refuses databases enterprise, day71_auth_shadow, and day72_auth_shadow.
-- Requires this session to set auth.migration_confirm = formal-authorization-draft.
-- Removing that refusal is a separate approval. It is not granted by this file.

-- Execute with psql, outside a transaction. CREATE ROLE cannot run inside one.
-- The password is a psql variable. This file must not contain a password literal.
-- A repeat run verifies attributes and does not rotate the password
-- unless rotate_authorizer_password is yes.

\set ON_ERROR_STOP on

SELECT pg_catalog.set_config('auth.authorizer_password', :'auth_authorizer_password', false);
SELECT pg_catalog.set_config('auth.rotate_authorizer_password', :'rotate_authorizer_password', false);

DO $guard$
BEGIN
    IF current_database() IN ('enterprise', 'day71_auth_shadow', 'day72_auth_shadow') THEN
        RAISE EXCEPTION 'formal authorization draft refuses database %', current_database();
    END IF;
    IF pg_catalog.current_setting('auth.migration_confirm', true) IS DISTINCT FROM 'formal-authorization-draft' THEN
        RAISE EXCEPTION 'set auth.migration_confirm = formal-authorization-draft for this session';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = current_user AND rolsuper
    ) THEN
        RAISE EXCEPTION 'formal authorization draft requires a superuser session';
    END IF;
    IF length(pg_catalog.current_setting('auth.authorizer_password', true)) < 16 THEN
        RAISE EXCEPTION 'auth_authorizer_password must be at least 16 characters';
    END IF;
    IF pg_catalog.current_setting('auth.rotate_authorizer_password', true) NOT IN ('yes', 'no') THEN
        RAISE EXCEPTION 'rotate_authorizer_password must be yes or no';
    END IF;
END
$guard$;

SELECT 'CREATE ROLE agent_auth_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS'
WHERE NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'agent_auth_owner')
\gexec

SELECT 'CREATE ROLE agent_auth_grant_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS'
WHERE NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'agent_auth_grant_owner')
\gexec

SELECT 'CREATE ROLE agent_auth_context_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS'
WHERE NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'agent_auth_context_owner')
\gexec

SELECT 'CREATE ROLE agent_auth_run_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS'
WHERE NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'agent_auth_run_owner')
\gexec

SELECT format(
    'CREATE ROLE agent_authorizer LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS',
    pg_catalog.current_setting('auth.authorizer_password')
)
WHERE NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'agent_authorizer')
\gexec

SELECT format(
    'ALTER ROLE agent_authorizer PASSWORD %L',
    pg_catalog.current_setting('auth.authorizer_password')
)
WHERE pg_catalog.current_setting('auth.rotate_authorizer_password') = 'yes'
  AND EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'agent_authorizer')
\gexec

SELECT format('GRANT CONNECT ON DATABASE %I TO agent_authorizer', current_database())
\gexec

DO $verify$
DECLARE
    v_role text;
BEGIN
    FOREACH v_role IN ARRAY ARRAY[
        'agent_auth_owner',
        'agent_auth_grant_owner',
        'agent_auth_context_owner',
        'agent_auth_run_owner'
    ]
    LOOP
        IF NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_roles
            WHERE rolname = v_role
              AND NOT rolcanlogin
              AND NOT rolsuper
              AND NOT rolcreatedb
              AND NOT rolcreaterole
              AND NOT rolinherit
              AND NOT rolbypassrls
        ) THEN
            RAISE EXCEPTION 'owner role % does not match the NOLOGIN NOINHERIT contract', v_role;
        END IF;
    END LOOP;
    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_roles
        WHERE rolname = 'agent_authorizer'
          AND rolcanlogin
          AND NOT rolsuper
          AND NOT rolcreatedb
          AND NOT rolcreaterole
          AND NOT rolinherit
          AND NOT rolbypassrls
    ) THEN
        RAISE EXCEPTION 'agent_authorizer does not match the LOGIN contract';
    END IF;
    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_auth_members AS membership
        JOIN pg_catalog.pg_roles AS granted ON granted.oid = membership.roleid
        JOIN pg_catalog.pg_roles AS member ON member.oid = membership.member
        WHERE granted.rolname IN (
                'agent_auth_owner', 'agent_auth_grant_owner',
                'agent_auth_context_owner', 'agent_auth_run_owner', 'agent_authorizer'
            )
           OR member.rolname IN (
                'agent_auth_owner', 'agent_auth_grant_owner',
                'agent_auth_context_owner', 'agent_auth_run_owner', 'agent_authorizer'
            )
    ) THEN
        RAISE EXCEPTION 'formal authorization roles must not have members or memberships';
    END IF;
    IF NOT has_database_privilege('agent_authorizer', current_database(), 'CONNECT') THEN
        RAISE EXCEPTION 'agent_authorizer is missing CONNECT';
    END IF;
END
$verify$;

SELECT pg_catalog.set_config('auth.authorizer_password', '', false);
