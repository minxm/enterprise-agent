-- Create or rotate the formal authorization roles.
-- Run only as the database superuser, on a new volume or an existing volume:
--
--   psql -v ON_ERROR_STOP=1 -v authorizer_password="$AGENT_AUTHORIZER_PASSWORD" \
--        -v dbname="$POSTGRES_DB" -f database/postgres/bootstrap/agent_authorizer.sql
--
-- Do not pass -a and do not echo the variable. This file contains no password.
-- It does not create the auth schema, does not grant privileges on agent or business,
-- and does not alter agent_app, agent_migrator, business_app, or business_migrator.
-- Day66 does not execute this script. The shadow test uses separate role names.

\if :{?authorizer_password}
\else
\echo 'authorizer_password is required'
\quit 1
\endif

SELECT format(
    'CREATE ROLE agent_auth_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS'
) WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_auth_owner')
\gexec

SELECT format(
    'CREATE ROLE agent_auth_grant_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS'
) WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_auth_grant_owner')
\gexec

SELECT format(
    'CREATE ROLE agent_auth_context_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS'
) WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_auth_context_owner')
\gexec

SELECT format(
    'CREATE ROLE agent_auth_run_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS'
) WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_auth_run_owner')
\gexec

SELECT format(
    'CREATE ROLE agent_authorizer LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS',
    :'authorizer_password'
) WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_authorizer')
\gexec

-- Running the script again rotates only agent_authorizer. Owner roles have no password.
SELECT format(
    'ALTER ROLE agent_authorizer WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS',
    :'authorizer_password'
) WHERE EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_authorizer')
\gexec

GRANT CONNECT ON DATABASE :"dbname" TO agent_authorizer;

-- The auth schema does not exist until a superuser applies the future 008 draft.
-- No USAGE, CREATE, or table privilege is granted here.
