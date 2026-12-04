-- Day74 draft. Freezes the authorization scope after a grant is issued.
-- Refresh may change expires_at. Status, revocation and run binding may change.
-- Login roles already have no table DML. This trigger also stops the table owner
-- and a superuser in an ordinary session from widening a stored grant.
-- It does not replace agent.memory_audit_immutable and does not freeze memory content.

DO $guard$
BEGIN
    IF current_database() IN ('enterprise', 'day71_auth_shadow', 'day72_auth_shadow') THEN
        RAISE EXCEPTION 'formal authorization draft refuses database %', current_database();
    END IF;
    IF pg_catalog.current_setting('auth.migration_confirm', true) IS DISTINCT FROM 'formal-authorization-draft' THEN
        RAISE EXCEPTION 'set auth.migration_confirm = formal-authorization-draft for this session';
    END IF;
    IF to_regclass('auth.authorization_grant') IS NULL THEN
        RAISE EXCEPTION 'phase 1 grant tables are missing';
    END IF;
    IF to_regprocedure('auth.grant_scope_frozen()') IS NOT NULL THEN
        RAISE EXCEPTION 'grant scope freeze already exists';
    END IF;
END
$guard$;

CREATE FUNCTION auth.grant_scope_frozen()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $freeze$
BEGIN
    IF TG_TABLE_NAME = 'authorization_request' THEN
        IF NEW.request_id IS DISTINCT FROM OLD.request_id
           OR NEW.kind IS DISTINCT FROM OLD.kind
           OR NEW.grant_id IS DISTINCT FROM OLD.grant_id
           OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
           OR NEW.actor_id IS DISTINCT FROM OLD.actor_id
           OR NEW.action IS DISTINCT FROM OLD.action
           OR NEW.resource_type IS DISTINCT FROM OLD.resource_type
           OR NEW.resource_id IS DISTINCT FROM OLD.resource_id
           OR NEW.scope IS DISTINCT FROM OLD.scope
           OR NEW.allow_tenant_read IS DISTINCT FROM OLD.allow_tenant_read
           OR NEW.allow_tenant_write IS DISTINCT FROM OLD.allow_tenant_write
           OR NEW.thread_id IS DISTINCT FROM OLD.thread_id
           OR NEW.memory_id IS DISTINCT FROM OLD.memory_id
           OR NEW.expected_version IS DISTINCT FROM OLD.expected_version
           OR NEW.batch_limit IS DISTINCT FROM OLD.batch_limit THEN
            RAISE EXCEPTION 'issued request scope is frozen'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN NEW;
    END IF;
    IF TG_TABLE_NAME = 'run_authorization' THEN
        -- allow_tenant_write is GENERATED ALWAYS. A BEFORE trigger sees it as
        -- null, so comparing it would reject every update, including revocation.
        IF NEW.run_id IS DISTINCT FROM OLD.run_id
           OR NEW.request_id IS DISTINCT FROM OLD.request_id
           OR NEW.grant_id IS DISTINCT FROM OLD.grant_id
           OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
           OR NEW.actor_id IS DISTINCT FROM OLD.actor_id
           OR NEW.action IS DISTINCT FROM OLD.action
           OR NEW.thread_id IS DISTINCT FROM OLD.thread_id
           OR NEW.allow_tenant_read IS DISTINCT FROM OLD.allow_tenant_read THEN
            RAISE EXCEPTION 'run authorization scope is frozen'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN NEW;
    END IF;
    IF NEW.grant_id IS DISTINCT FROM OLD.grant_id
       OR NEW.request_id IS DISTINCT FROM OLD.request_id
       OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
       OR NEW.actor_id IS DISTINCT FROM OLD.actor_id
       OR NEW.action IS DISTINCT FROM OLD.action
       OR NEW.allow_tenant_read IS DISTINCT FROM OLD.allow_tenant_read
       OR (
            TG_TABLE_NAME = 'authorization_grant'
            AND NEW.allow_tenant_write IS DISTINCT FROM OLD.allow_tenant_write
       ) THEN
        RAISE EXCEPTION 'issued grant scope is frozen'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_TABLE_NAME = 'authorization_grant' THEN
        IF NEW.resource_type IS DISTINCT FROM OLD.resource_type
           OR NEW.resource_id IS DISTINCT FROM OLD.resource_id
           OR NEW.scope IS DISTINCT FROM OLD.scope
           OR NEW.thread_id IS DISTINCT FROM OLD.thread_id
           OR NEW.memory_id IS DISTINCT FROM OLD.memory_id
           OR NEW.expected_version IS DISTINCT FROM OLD.expected_version THEN
            RAISE EXCEPTION 'issued grant scope is frozen'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    ELSIF TG_TABLE_NAME = 'run_grant' THEN
        IF NEW.thread_id IS DISTINCT FROM OLD.thread_id THEN
            RAISE EXCEPTION 'issued grant scope is frozen'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    ELSIF TG_TABLE_NAME = 'expire_grant' THEN
        IF NEW.batch_limit IS DISTINCT FROM OLD.batch_limit THEN
            RAISE EXCEPTION 'issued grant scope is frozen'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    END IF;
    RETURN NEW;
END;
$freeze$;

ALTER FUNCTION auth.grant_scope_frozen() OWNER TO agent_auth_grant_owner;
REVOKE ALL ON FUNCTION auth.grant_scope_frozen() FROM PUBLIC;

CREATE TRIGGER authorization_grant_scope_frozen
    BEFORE UPDATE ON auth.authorization_grant
    FOR EACH ROW EXECUTE FUNCTION auth.grant_scope_frozen();
CREATE TRIGGER run_grant_scope_frozen
    BEFORE UPDATE ON auth.run_grant
    FOR EACH ROW EXECUTE FUNCTION auth.grant_scope_frozen();
CREATE TRIGGER expire_grant_scope_frozen
    BEFORE UPDATE ON auth.expire_grant
    FOR EACH ROW EXECUTE FUNCTION auth.grant_scope_frozen();
CREATE TRIGGER authorization_request_scope_frozen
    BEFORE UPDATE ON auth.authorization_request
    FOR EACH ROW EXECUTE FUNCTION auth.grant_scope_frozen();
CREATE TRIGGER run_authorization_scope_frozen
    BEFORE UPDATE ON auth.run_authorization
    FOR EACH ROW EXECUTE FUNCTION auth.grant_scope_frozen();
