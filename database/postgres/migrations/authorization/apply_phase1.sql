-- The only supported way to apply 002 through 005.
-- psql meta-commands keep the four files in one transaction.
-- 001 has already been applied outside this transaction.

\set ON_ERROR_STOP on
BEGIN;
\ir 002_create_auth_schema.sql
\ir 003_create_authorization_tables.sql
\ir 004_create_authorization_functions.sql
\ir 005_grant_authorization_privileges.sql
COMMIT;
