-- Day71 shadow cluster only. Each statement runs outside a transaction.
-- psycopg applies this file with autocommit. Do not add psql meta-commands.

DO $guard$
BEGIN
    IF current_database() IS DISTINCT FROM 'day72_auth_shadow' THEN
        RAISE EXCEPTION 'day72 roles refuse database %', current_database();
    END IF;
END
$guard$;

CREATE ROLE agent_auth_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
CREATE ROLE agent_auth_grant_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
CREATE ROLE agent_auth_context_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
CREATE ROLE agent_auth_run_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
