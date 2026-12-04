-- Remove only the Day69 unified shadow.
-- Does not drop auth_proto, auth_shadow, memory_rls_shadow, expire_rls_shadow, agent, or business.

DO $guard$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM pg_class AS relation
        JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        JOIN pg_roles AS owner ON owner.oid = relation.relowner
        WHERE owner.rolname = 'agent_auth_shadow_unified_owner'
          AND namespace.nspname <> 'auth_unified_shadow'
          AND relation.relkind IN ('r', 'p', 'v', 'm', 'f', 'S')
    ) THEN
        RAISE EXCEPTION 'unified shadow role owns a relation outside auth_unified_shadow';
    END IF;
END
$guard$;

DROP SCHEMA IF EXISTS auth_unified_shadow CASCADE;
DROP ROLE IF EXISTS agent_auth_shadow_unified_owner;
