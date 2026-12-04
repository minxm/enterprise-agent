-- Day68 expire-maintenance shadow.
-- This does not alter auth_shadow, auth_proto, agent, or business.
-- The action is memory_expire_due. It is not issued by auth_shadow.issue_memory_grant.

CREATE SCHEMA expire_rls_shadow AUTHORIZATION agent_auth_shadow_expire_owner;
REVOKE ALL ON SCHEMA expire_rls_shadow FROM PUBLIC;
GRANT USAGE ON SCHEMA expire_rls_shadow TO agent_auth_shadow_authorizer, agent_auth_shadow_app;

CREATE FUNCTION expire_rls_shadow.maintenance_actor()
RETURNS pg_catalog.uuid
LANGUAGE sql
IMMUTABLE
SET search_path = pg_catalog
AS $actor$
    SELECT 'ffffffff-ffff-4fff-8fff-ffffffffff01'::pg_catalog.uuid;
$actor$;

CREATE TABLE expire_rls_shadow.authorization_request (
    request_id pg_catalog.text PRIMARY KEY,
    grant_id pg_catalog.uuid NOT NULL UNIQUE,
    tenant_id pg_catalog.uuid NOT NULL,
    actor_id pg_catalog.uuid NOT NULL,
    batch_limit pg_catalog.int4 NOT NULL,
    created_at pg_catalog.timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
    CONSTRAINT expire_request_actor CHECK (actor_id = expire_rls_shadow.maintenance_actor()),
    CONSTRAINT expire_request_batch CHECK (batch_limit BETWEEN 1 AND 100)
);

CREATE TABLE expire_rls_shadow.authorization_grant (
    grant_id pg_catalog.uuid PRIMARY KEY,
    request_id pg_catalog.text NOT NULL UNIQUE,
    tenant_id pg_catalog.uuid NOT NULL,
    actor_id pg_catalog.uuid NOT NULL,
    action pg_catalog.text NOT NULL DEFAULT 'memory_expire_due',
    batch_limit pg_catalog.int4 NOT NULL,
    allow_tenant_read pg_catalog.bool NOT NULL DEFAULT false,
    allow_tenant_write pg_catalog.bool GENERATED ALWAYS AS (false) STORED,
    expires_at pg_catalog.timestamptz NOT NULL,
    created_at pg_catalog.timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
    CONSTRAINT expire_grant_action CHECK (action = 'memory_expire_due'),
    CONSTRAINT expire_grant_actor CHECK (actor_id = expire_rls_shadow.maintenance_actor()),
    CONSTRAINT expire_grant_batch CHECK (batch_limit BETWEEN 1 AND 100),
    CONSTRAINT expire_grant_no_read CHECK (allow_tenant_read = false),
    CONSTRAINT expire_grant_no_write CHECK (allow_tenant_write = false)
);

CREATE TABLE expire_rls_shadow.transaction_context (
    xact_id pg_catalog.xid8 PRIMARY KEY,
    grant_id pg_catalog.uuid NOT NULL,
    tenant_id pg_catalog.uuid NOT NULL,
    actor_id pg_catalog.uuid NOT NULL,
    action pg_catalog.text NOT NULL,
    batch_limit pg_catalog.int4 NOT NULL,
    applied pg_catalog.int4 NOT NULL DEFAULT 0,
    consumed_at pg_catalog.timestamptz NOT NULL,
    CONSTRAINT expire_context_action CHECK (action = 'memory_expire_due'),
    CONSTRAINT expire_context_actor CHECK (actor_id = expire_rls_shadow.maintenance_actor()),
    CONSTRAINT expire_context_batch CHECK (batch_limit BETWEEN 1 AND 100 AND applied >= 0)
);

CREATE TABLE expire_rls_shadow.memory_item (LIKE agent.memory_item INCLUDING ALL);
CREATE TABLE expire_rls_shadow.memory_audit (LIKE agent.memory_audit INCLUDING ALL);
ALTER TABLE expire_rls_shadow.memory_item OWNER TO agent_auth_shadow_expire_owner;
ALTER TABLE expire_rls_shadow.memory_audit OWNER TO agent_auth_shadow_expire_owner;
ALTER TABLE expire_rls_shadow.authorization_request OWNER TO agent_auth_shadow_expire_owner;
ALTER TABLE expire_rls_shadow.authorization_grant OWNER TO agent_auth_shadow_expire_owner;
ALTER TABLE expire_rls_shadow.transaction_context OWNER TO agent_auth_shadow_expire_owner;

REVOKE ALL ON ALL TABLES IN SCHEMA expire_rls_shadow FROM PUBLIC;
GRANT SELECT, UPDATE ON expire_rls_shadow.memory_item TO agent_auth_shadow_app;
GRANT SELECT, INSERT ON expire_rls_shadow.memory_audit TO agent_auth_shadow_app;

CREATE FUNCTION expire_rls_shadow.issue_expire_grant(
    p_grant_id pg_catalog.uuid,
    p_request_id pg_catalog.text,
    p_tenant_id pg_catalog.uuid,
    p_actor_id pg_catalog.uuid,
    p_batch_limit pg_catalog.int4,
    p_expires_at pg_catalog.timestamptz
) RETURNS TABLE (grant_id pg_catalog.uuid, outcome pg_catalog.text)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $issue$
DECLARE
    v_existing expire_rls_shadow.authorization_request%ROWTYPE;
BEGIN
    IF p_grant_id IS NULL OR p_request_id IS NULL
       OR length(p_request_id) < 1 OR length(p_request_id) > 128
       OR p_tenant_id IS NULL
       OR p_actor_id IS DISTINCT FROM expire_rls_shadow.maintenance_actor()
       OR p_batch_limit IS NULL OR p_batch_limit < 1 OR p_batch_limit > 100
       OR p_expires_at IS NULL
       OR p_expires_at <= pg_catalog.clock_timestamp()
       OR p_expires_at > pg_catalog.clock_timestamp() + interval '3 minutes' THEN
        RAISE EXCEPTION 'expire grant rejected' USING ERRCODE = 'invalid_parameter_value';
    END IF;

    SELECT * INTO v_existing
    FROM expire_rls_shadow.authorization_request AS request_row
    WHERE request_row.request_id = p_request_id;
    IF FOUND THEN
        IF v_existing.tenant_id IS DISTINCT FROM p_tenant_id
           OR v_existing.actor_id IS DISTINCT FROM p_actor_id
           OR v_existing.batch_limit IS DISTINCT FROM p_batch_limit THEN
            RAISE EXCEPTION 'request claims differ' USING ERRCODE = 'unique_violation';
        END IF;
        IF EXISTS (
            SELECT 1 FROM expire_rls_shadow.authorization_grant AS grant_row
            WHERE grant_row.grant_id = v_existing.grant_id
        ) THEN
            RETURN QUERY SELECT v_existing.grant_id, 'reused'::pg_catalog.text;
        ELSE
            RETURN QUERY SELECT v_existing.grant_id, 'consumed'::pg_catalog.text;
        END IF;
        RETURN;
    END IF;

    INSERT INTO expire_rls_shadow.authorization_request (
        request_id, grant_id, tenant_id, actor_id, batch_limit
    ) VALUES (
        p_request_id, p_grant_id, p_tenant_id, p_actor_id, p_batch_limit
    );
    INSERT INTO expire_rls_shadow.authorization_grant (
        grant_id, request_id, tenant_id, actor_id, batch_limit, expires_at
    ) VALUES (
        p_grant_id, p_request_id, p_tenant_id, p_actor_id, p_batch_limit, p_expires_at
    );
    RETURN QUERY SELECT p_grant_id, 'issued'::pg_catalog.text;
END;
$issue$;

CREATE FUNCTION expire_rls_shadow.consume_expire_grant(p_grant_id pg_catalog.uuid)
RETURNS pg_catalog.uuid
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $consume$
DECLARE
    v_grant expire_rls_shadow.authorization_grant%ROWTYPE;
BEGIN
    DELETE FROM expire_rls_shadow.authorization_grant AS grant_row
    WHERE grant_row.grant_id = p_grant_id
      AND grant_row.expires_at > pg_catalog.clock_timestamp()
    RETURNING * INTO v_grant;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'expire grant is not consumable'
            USING ERRCODE = 'invalid_authorization_specification';
    END IF;
    INSERT INTO expire_rls_shadow.transaction_context (
        xact_id, grant_id, tenant_id, actor_id, action, batch_limit, consumed_at
    ) VALUES (
        pg_catalog.pg_current_xact_id(), v_grant.grant_id, v_grant.tenant_id, v_grant.actor_id,
        'memory_expire_due', v_grant.batch_limit, pg_catalog.clock_timestamp()
    );
    RETURN v_grant.grant_id;
END;
$consume$;

CREATE FUNCTION expire_rls_shadow.current_context()
RETURNS TABLE (
    xact_id pg_catalog.xid8,
    grant_id pg_catalog.uuid,
    tenant_id pg_catalog.uuid,
    actor_id pg_catalog.uuid,
    action pg_catalog.text,
    batch_limit pg_catalog.int4
)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog
AS $ctx$
    SELECT ctx.xact_id, ctx.grant_id, ctx.tenant_id, ctx.actor_id, ctx.action, ctx.batch_limit
    FROM expire_rls_shadow.transaction_context AS ctx
    WHERE ctx.xact_id = pg_catalog.pg_current_xact_id();
$ctx$;

CREATE FUNCTION expire_rls_shadow.claim_expire_slot()
RETURNS pg_catalog.void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $slot$
BEGIN
    UPDATE expire_rls_shadow.transaction_context AS ctx
    SET applied = ctx.applied + 1
    WHERE ctx.xact_id = pg_catalog.pg_current_xact_id()
      AND ctx.action = 'memory_expire_due'
      AND ctx.applied < ctx.batch_limit;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'expire batch exceeded' USING ERRCODE = 'insufficient_privilege';
    END IF;
END;
$slot$;

CREATE FUNCTION expire_rls_shadow.enforce_expire_change()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $enforce$
DECLARE
    v_action pg_catalog.text;
    v_actor pg_catalog.uuid;
BEGIN
    SELECT ctx.action, ctx.actor_id INTO v_action, v_actor
    FROM expire_rls_shadow.current_context() AS ctx;
    IF v_action IS DISTINCT FROM 'memory_expire_due' OR v_actor IS NULL THEN
        RAISE EXCEPTION 'missing expire authorization' USING ERRCODE = 'insufficient_privilege';
    END IF;
    PERFORM expire_rls_shadow.claim_expire_slot();
    IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
       OR NEW.user_id IS DISTINCT FROM OLD.user_id
       OR NEW.scope IS DISTINCT FROM OLD.scope
       OR NEW.id IS DISTINCT FROM OLD.id
       OR NEW.created_by IS DISTINCT FROM OLD.created_by
       OR NEW.memory_type IS DISTINCT FROM OLD.memory_type
       OR NEW.source IS DISTINCT FROM OLD.source
       OR NEW.content IS DISTINCT FROM OLD.content
       OR NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256
       OR NEW.metadata IS DISTINCT FROM OLD.metadata
       OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
       OR NEW.deleted_at IS DISTINCT FROM OLD.deleted_at
       OR NEW.updated_by IS DISTINCT FROM v_actor
       OR NEW.version IS DISTINCT FROM OLD.version + 1
       OR OLD.status IS DISTINCT FROM 'active'
       OR NEW.status IS DISTINCT FROM 'expired'
       OR OLD.expires_at IS NULL
       OR OLD.expires_at > pg_catalog.clock_timestamp() THEN
        RAISE EXCEPTION 'expire can only retire due memory' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END;
$enforce$;

CREATE TRIGGER expire_change_guard
    BEFORE UPDATE ON expire_rls_shadow.memory_item
    FOR EACH ROW
    EXECUTE FUNCTION expire_rls_shadow.enforce_expire_change();

CREATE FUNCTION expire_rls_shadow.audit_append_only()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $audit$
BEGIN
    RAISE EXCEPTION 'memory audit is append-only' USING ERRCODE = 'insufficient_privilege';
END;
$audit$;

CREATE TRIGGER expire_audit_no_change
    BEFORE UPDATE OR DELETE ON expire_rls_shadow.memory_audit
    FOR EACH ROW
    EXECUTE FUNCTION expire_rls_shadow.audit_append_only();

ALTER FUNCTION expire_rls_shadow.maintenance_actor() OWNER TO agent_auth_shadow_expire_owner;
ALTER FUNCTION expire_rls_shadow.issue_expire_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.int4, pg_catalog.timestamptz)
    OWNER TO agent_auth_shadow_expire_owner;
ALTER FUNCTION expire_rls_shadow.consume_expire_grant(pg_catalog.uuid) OWNER TO agent_auth_shadow_expire_owner;
ALTER FUNCTION expire_rls_shadow.current_context() OWNER TO agent_auth_shadow_expire_owner;
ALTER FUNCTION expire_rls_shadow.claim_expire_slot() OWNER TO agent_auth_shadow_expire_owner;
ALTER FUNCTION expire_rls_shadow.enforce_expire_change() OWNER TO agent_auth_shadow_expire_owner;
ALTER FUNCTION expire_rls_shadow.audit_append_only() OWNER TO agent_auth_shadow_expire_owner;

REVOKE ALL ON FUNCTION expire_rls_shadow.maintenance_actor() FROM PUBLIC;
REVOKE ALL ON FUNCTION expire_rls_shadow.issue_expire_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.int4, pg_catalog.timestamptz) FROM PUBLIC;
REVOKE ALL ON FUNCTION expire_rls_shadow.consume_expire_grant(pg_catalog.uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION expire_rls_shadow.current_context() FROM PUBLIC;
REVOKE ALL ON FUNCTION expire_rls_shadow.claim_expire_slot() FROM PUBLIC;
REVOKE ALL ON FUNCTION expire_rls_shadow.enforce_expire_change() FROM PUBLIC;
REVOKE ALL ON FUNCTION expire_rls_shadow.audit_append_only() FROM PUBLIC;

GRANT EXECUTE ON FUNCTION expire_rls_shadow.maintenance_actor() TO agent_auth_shadow_authorizer, agent_auth_shadow_app;
GRANT EXECUTE ON FUNCTION expire_rls_shadow.issue_expire_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.int4, pg_catalog.timestamptz)
    TO agent_auth_shadow_authorizer;
GRANT EXECUTE ON FUNCTION expire_rls_shadow.consume_expire_grant(pg_catalog.uuid) TO agent_auth_shadow_app;
GRANT EXECUTE ON FUNCTION expire_rls_shadow.current_context() TO agent_auth_shadow_app;
GRANT EXECUTE ON FUNCTION expire_rls_shadow.claim_expire_slot() TO agent_auth_shadow_app;

ALTER TABLE expire_rls_shadow.memory_item ENABLE ROW LEVEL SECURITY;
ALTER TABLE expire_rls_shadow.memory_item FORCE ROW LEVEL SECURITY;
ALTER TABLE expire_rls_shadow.memory_audit ENABLE ROW LEVEL SECURITY;
ALTER TABLE expire_rls_shadow.memory_audit FORCE ROW LEVEL SECURITY;

CREATE POLICY expire_has_context ON expire_rls_shadow.memory_item
AS PERMISSIVE FOR ALL
USING ((SELECT ctx.xact_id FROM expire_rls_shadow.current_context() AS ctx) = pg_catalog.pg_current_xact_id())
WITH CHECK ((SELECT ctx.xact_id FROM expire_rls_shadow.current_context() AS ctx) = pg_catalog.pg_current_xact_id());

CREATE POLICY expire_same_tenant ON expire_rls_shadow.memory_item
AS RESTRICTIVE FOR ALL
USING (tenant_id = (SELECT ctx.tenant_id FROM expire_rls_shadow.current_context() AS ctx))
WITH CHECK (tenant_id = (SELECT ctx.tenant_id FROM expire_rls_shadow.current_context() AS ctx));

CREATE POLICY expire_action ON expire_rls_shadow.memory_item
AS RESTRICTIVE FOR ALL
USING ((SELECT ctx.action FROM expire_rls_shadow.current_context() AS ctx) = 'memory_expire_due')
WITH CHECK ((SELECT ctx.action FROM expire_rls_shadow.current_context() AS ctx) = 'memory_expire_due');

CREATE POLICY expire_update_status ON expire_rls_shadow.memory_item
AS RESTRICTIVE FOR UPDATE
USING (status = 'active')
WITH CHECK (status = 'expired');

CREATE POLICY expire_no_insert ON expire_rls_shadow.memory_item
AS RESTRICTIVE FOR INSERT
WITH CHECK (false);

CREATE POLICY expire_audit_has_context ON expire_rls_shadow.memory_audit
AS PERMISSIVE FOR ALL
USING ((SELECT ctx.xact_id FROM expire_rls_shadow.current_context() AS ctx) = pg_catalog.pg_current_xact_id())
WITH CHECK ((SELECT ctx.xact_id FROM expire_rls_shadow.current_context() AS ctx) = pg_catalog.pg_current_xact_id());

CREATE POLICY expire_audit_identity ON expire_rls_shadow.memory_audit
AS RESTRICTIVE FOR ALL
USING (
    tenant_id = (SELECT ctx.tenant_id FROM expire_rls_shadow.current_context() AS ctx)
    AND actor_id = (SELECT ctx.actor_id FROM expire_rls_shadow.current_context() AS ctx)
)
WITH CHECK (
    tenant_id = (SELECT ctx.tenant_id FROM expire_rls_shadow.current_context() AS ctx)
    AND actor_id = (SELECT ctx.actor_id FROM expire_rls_shadow.current_context() AS ctx)
    AND action = 'expire'
);
