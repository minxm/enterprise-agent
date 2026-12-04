-- Day73 formal authorization draft.
-- Not applied by Flyway or by agent-python/migrations.
-- Refuses databases enterprise, day71_auth_shadow, and day72_auth_shadow.
-- Requires this session to set auth.migration_confirm = formal-authorization-draft.
-- Removing that refusal is a separate approval. It is not granted by this file.
-- maintenance_actor() is created here because expire_grant checks call it.
-- Finish this file in the same transaction as 003, 004, and 005.

DO $guard$
BEGIN
    IF current_database() IN ('enterprise', 'day71_auth_shadow', 'day72_auth_shadow') THEN
        RAISE EXCEPTION 'formal authorization draft refuses database %', current_database();
    END IF;
    IF pg_catalog.current_setting('auth.migration_confirm', true) IS DISTINCT FROM 'formal-authorization-draft' THEN
        RAISE EXCEPTION 'set auth.migration_confirm = formal-authorization-draft for this session';
    END IF;
    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_roles
        WHERE rolname = current_user
          AND rolsuper
    ) THEN
        RAISE EXCEPTION 'formal authorization draft requires a superuser session';
    END IF;
END
$guard$;

DO $preface$
DECLARE
    v_role text;
BEGIN
    IF to_regnamespace('auth') IS NOT NULL THEN
        RAISE EXCEPTION 'auth schema already exists';
    END IF;
    FOREACH v_role IN ARRAY ARRAY[
        'agent_auth_owner',
        'agent_auth_grant_owner',
        'agent_auth_context_owner',
        'agent_auth_run_owner',
        'agent_authorizer',
        'agent_app',
        'agent_migrator',
        'business_app'
    ]
    LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = v_role) THEN
            RAISE EXCEPTION 'required role % is missing', v_role;
        END IF;
    END LOOP;
END
$preface$;
CREATE SCHEMA auth AUTHORIZATION agent_auth_owner;
REVOKE ALL ON SCHEMA auth FROM PUBLIC;

CREATE FUNCTION auth.maintenance_actor()
RETURNS pg_catalog.uuid
LANGUAGE sql
IMMUTABLE
SECURITY DEFINER
SET search_path = pg_catalog
AS $actor$
    SELECT 'ffffffff-ffff-4fff-8fff-ffffffffff01'::pg_catalog.uuid;
$actor$;

ALTER FUNCTION auth.maintenance_actor() OWNER TO agent_auth_owner;

SELECT pg_catalog.set_config('auth.phase1_bundle', '002-005', true);
