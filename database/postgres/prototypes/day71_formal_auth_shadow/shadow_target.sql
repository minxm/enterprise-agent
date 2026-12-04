-- Synthetic memory rows for shadow RLS checks.
-- This is not the production agent schema and it is not copied from production.

DO $guard$
BEGIN
    IF current_database() IS DISTINCT FROM 'day71_auth_shadow' THEN
        RAISE EXCEPTION 'day71 shadow target refuses database %', current_database();
    END IF;
END
$guard$;

CREATE SCHEMA shadow_agent;
CREATE SCHEMA business;
REVOKE ALL ON SCHEMA shadow_agent FROM PUBLIC;
REVOKE ALL ON SCHEMA business FROM PUBLIC;
GRANT USAGE ON SCHEMA shadow_agent TO agent_app, agent_migrator;
GRANT USAGE ON SCHEMA business TO business_app;

CREATE TABLE shadow_agent.memory_item (
    id pg_catalog.uuid PRIMARY KEY,
    tenant_id pg_catalog.uuid NOT NULL,
    user_id pg_catalog.uuid,
    scope pg_catalog.text NOT NULL,
    content pg_catalog.text NOT NULL,
    content_sha256 pg_catalog.text NOT NULL,
    metadata pg_catalog.jsonb NOT NULL DEFAULT '{}'::pg_catalog.jsonb,
    status pg_catalog.text NOT NULL,
    version pg_catalog.int4 NOT NULL,
    expires_at pg_catalog.timestamptz,
    updated_by pg_catalog.uuid,
    updated_at pg_catalog.timestamptz,
    CONSTRAINT shadow_memory_scope CHECK (
        (scope = 'user' AND user_id IS NOT NULL) OR (scope = 'tenant' AND user_id IS NULL)
    )
);

CREATE TABLE shadow_agent.memory_audit (
    id pg_catalog.uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    memory_id pg_catalog.uuid NOT NULL,
    tenant_id pg_catalog.uuid NOT NULL,
    actor_id pg_catalog.uuid NOT NULL,
    action pg_catalog.text NOT NULL,
    request_id pg_catalog.text,
    content_sha256 pg_catalog.text
);

CREATE FUNCTION shadow_agent.enforce_memory_change()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $enforce$
DECLARE
    v_action pg_catalog.text;
    v_actor pg_catalog.uuid;
    v_version pg_catalog.int4;
BEGIN
    SELECT ctx.action, ctx.actor_id, ctx.expected_version
    INTO v_action, v_actor, v_version
    FROM auth.current_context() AS ctx;
    IF v_action = 'memory_expire_due' THEN
        PERFORM auth.claim_expire_slot();
        IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
           OR NEW.user_id IS DISTINCT FROM OLD.user_id
           OR NEW.scope IS DISTINCT FROM OLD.scope
           OR NEW.content IS DISTINCT FROM OLD.content
           OR NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256
           OR NEW.metadata IS DISTINCT FROM OLD.metadata
           OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
           OR NEW.updated_by IS DISTINCT FROM v_actor
           OR NEW.version IS DISTINCT FROM OLD.version + 1
           OR OLD.status IS DISTINCT FROM 'active'
           OR NEW.status IS DISTINCT FROM 'expired'
           OR OLD.expires_at IS NULL
           OR OLD.expires_at > pg_catalog.clock_timestamp() THEN
            RAISE EXCEPTION 'expire can only retire due memory' USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN NEW;
    END IF;
    IF v_action IN ('memory_update', 'memory_archive', 'memory_delete') THEN
        IF OLD.version IS DISTINCT FROM v_version OR NEW.version IS DISTINCT FROM OLD.version + 1 THEN
            RAISE EXCEPTION 'memory version mismatch' USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id OR NEW.user_id IS DISTINCT FROM OLD.user_id THEN
            RAISE EXCEPTION 'memory identity is fixed' USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'action cannot change memory' USING ERRCODE = 'insufficient_privilege';
END;
$enforce$;

CREATE TRIGGER shadow_memory_guard
    BEFORE UPDATE ON shadow_agent.memory_item
    FOR EACH ROW EXECUTE FUNCTION shadow_agent.enforce_memory_change();

CREATE FUNCTION shadow_agent.audit_append_only()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $audit$
BEGIN
    RAISE EXCEPTION 'memory audit is append-only' USING ERRCODE = 'insufficient_privilege';
END;
$audit$;

CREATE TRIGGER shadow_audit_guard
    BEFORE UPDATE OR DELETE ON shadow_agent.memory_audit
    FOR EACH ROW EXECUTE FUNCTION shadow_agent.audit_append_only();

ALTER TABLE shadow_agent.memory_item ENABLE ROW LEVEL SECURITY;
ALTER TABLE shadow_agent.memory_item FORCE ROW LEVEL SECURITY;
ALTER TABLE shadow_agent.memory_audit ENABLE ROW LEVEL SECURITY;
ALTER TABLE shadow_agent.memory_audit FORCE ROW LEVEL SECURITY;

CREATE POLICY shadow_has_context ON shadow_agent.memory_item
AS PERMISSIVE FOR ALL
USING ((SELECT ctx.xact_id FROM auth.current_context() AS ctx) = pg_catalog.pg_current_xact_id())
WITH CHECK ((SELECT ctx.xact_id FROM auth.current_context() AS ctx) = pg_catalog.pg_current_xact_id());

CREATE POLICY shadow_same_tenant ON shadow_agent.memory_item
AS RESTRICTIVE FOR ALL
USING (tenant_id = (SELECT ctx.tenant_id FROM auth.current_context() AS ctx))
WITH CHECK (tenant_id = (SELECT ctx.tenant_id FROM auth.current_context() AS ctx));

CREATE POLICY shadow_memory_resource ON shadow_agent.memory_item
AS RESTRICTIVE FOR ALL
USING ((SELECT ctx.resource_type FROM auth.current_context() AS ctx) = 'memory')
WITH CHECK ((SELECT ctx.resource_type FROM auth.current_context() AS ctx) = 'memory');

CREATE POLICY shadow_list_scope ON shadow_agent.memory_item
AS RESTRICTIVE FOR SELECT
USING (
    (
        (SELECT ctx.action FROM auth.current_context() AS ctx) = 'memory_list_user'
        AND scope = 'user'
        AND user_id = (SELECT ctx.actor_id FROM auth.current_context() AS ctx)
        AND NOT (SELECT ctx.allow_tenant_write FROM auth.current_context() AS ctx)
    )
    OR (SELECT ctx.action FROM auth.current_context() AS ctx) IN (
        'memory_update', 'memory_archive', 'memory_delete', 'memory_get', 'memory_expire_due'
    )
    OR (
        (SELECT ctx.action FROM auth.current_context() AS ctx) = 'memory_list_tenant'
        AND scope = 'tenant'
        AND (SELECT ctx.allow_tenant_read FROM auth.current_context() AS ctx)
        AND NOT (SELECT ctx.allow_tenant_write FROM auth.current_context() AS ctx)
    )
);

CREATE POLICY shadow_update_rules ON shadow_agent.memory_item
AS RESTRICTIVE FOR UPDATE
USING (true)
WITH CHECK (
    (
        (SELECT ctx.action FROM auth.current_context() AS ctx) = 'memory_expire_due'
        AND status = 'expired'
    )
    OR (SELECT ctx.action FROM auth.current_context() AS ctx) IN (
        'memory_update', 'memory_archive', 'memory_delete'
    )
);

CREATE POLICY shadow_audit_context ON shadow_agent.memory_audit
AS PERMISSIVE FOR ALL
USING ((SELECT ctx.xact_id FROM auth.current_context() AS ctx) = pg_catalog.pg_current_xact_id())
WITH CHECK ((SELECT ctx.xact_id FROM auth.current_context() AS ctx) = pg_catalog.pg_current_xact_id());

CREATE POLICY shadow_audit_actor ON shadow_agent.memory_audit
AS RESTRICTIVE FOR INSERT
WITH CHECK (
    tenant_id = (SELECT ctx.tenant_id FROM auth.current_context() AS ctx)
    AND actor_id = (SELECT ctx.actor_id FROM auth.current_context() AS ctx)
    AND (
        (SELECT ctx.action FROM auth.current_context() AS ctx) <> 'memory_expire_due'
        OR actor_id = auth.maintenance_actor()
    )
);

GRANT SELECT, UPDATE ON shadow_agent.memory_item TO agent_app;
GRANT SELECT, INSERT ON shadow_agent.memory_audit TO agent_app;
GRANT EXECUTE ON FUNCTION auth.current_context() TO agent_app;
GRANT EXECUTE ON FUNCTION auth.claim_expire_slot() TO agent_app;
