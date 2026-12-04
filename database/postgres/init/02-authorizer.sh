#!/bin/bash
# Optional role bootstrap for a brand-new data directory.
# Existing volumes do not re-run scripts in docker-entrypoint-initdb.d.
# This script does not alter agent_app, agent_migrator, business_app, or business_migrator.
# When AGENT_AUTHORIZER_PASSWORD is unset, it does nothing and exits successfully.
# The same statements for an existing volume live in database/postgres/bootstrap/agent_authorizer.sql.
set -euo pipefail

if [ -z "${AGENT_AUTHORIZER_PASSWORD:-}" ]; then
  echo "agent_authorizer skipped: AGENT_AUTHORIZER_PASSWORD is not set"
  exit 0
fi

: "${POSTGRES_USER:?POSTGRES_USER is required}"
: "${POSTGRES_DB:?POSTGRES_DB is required}"

psql -v ON_ERROR_STOP=1 \
  --username "$POSTGRES_USER" \
  --dbname "$POSTGRES_DB" \
  -v authorizer_password="$AGENT_AUTHORIZER_PASSWORD" \
  -v dbname="$POSTGRES_DB" <<'SQL'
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

SELECT format(
    'ALTER ROLE agent_authorizer WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS',
    :'authorizer_password'
) WHERE EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_authorizer')
\gexec

GRANT CONNECT ON DATABASE :"dbname" TO agent_authorizer;
SQL
