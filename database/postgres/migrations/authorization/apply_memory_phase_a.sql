-- Apply 006 in one transaction. A failure restores the previous GUC policies
-- and removes the context policies added in that transaction.

\set ON_ERROR_STOP on
BEGIN;
\ir 006_add_memory_context_policies.sql
COMMIT;
