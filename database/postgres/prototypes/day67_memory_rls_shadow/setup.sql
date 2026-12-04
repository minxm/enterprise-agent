-- Day67 memory RLS replay. Structure is copied from the live production tables
-- with LIKE INCLUDING ALL, which copies columns, defaults, constraints, and
-- indexes, and copies no rows. Policies below read auth_shadow.current_context
-- and do not read app.* GUCs. This does not alter agent.memory_item.

CREATE SCHEMA memory_rls_shadow AUTHORIZATION agent_auth_shadow_memory_owner;
REVOKE ALL ON SCHEMA memory_rls_shadow FROM PUBLIC;
GRANT USAGE ON SCHEMA memory_rls_shadow TO agent_auth_shadow_app;

CREATE TABLE memory_rls_shadow.memory_item (
    LIKE agent.memory_item INCLUDING ALL
);
CREATE TABLE memory_rls_shadow.memory_audit (
    LIKE agent.memory_audit INCLUDING ALL
);

ALTER TABLE memory_rls_shadow.memory_item OWNER TO agent_auth_shadow_memory_owner;
ALTER TABLE memory_rls_shadow.memory_audit OWNER TO agent_auth_shadow_memory_owner;

REVOKE ALL ON TABLE memory_rls_shadow.memory_item FROM PUBLIC;
REVOKE ALL ON TABLE memory_rls_shadow.memory_audit FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON TABLE memory_rls_shadow.memory_item TO agent_auth_shadow_app;
GRANT SELECT, INSERT ON TABLE memory_rls_shadow.memory_audit TO agent_auth_shadow_app;

CREATE FUNCTION memory_rls_shadow.enforce_memory_change()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $enforce$
DECLARE
    v_action pg_catalog.text;
    v_actor pg_catalog.uuid;
BEGIN
    SELECT ctx.action, ctx.actor_id
    INTO v_action, v_actor
    FROM auth_shadow.current_context() AS ctx;

    IF v_action IS NULL OR v_actor IS NULL THEN
        RAISE EXCEPTION 'missing authorization context'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
       OR NEW.user_id IS DISTINCT FROM OLD.user_id
       OR NEW.scope IS DISTINCT FROM OLD.scope
       OR NEW.id IS DISTINCT FROM OLD.id
       OR NEW.created_by IS DISTINCT FROM OLD.created_by
       OR NEW.memory_type IS DISTINCT FROM OLD.memory_type
       OR NEW.source IS DISTINCT FROM OLD.source
       OR NEW.updated_by IS DISTINCT FROM v_actor
       OR NEW.version IS DISTINCT FROM OLD.version + 1 THEN
        RAISE EXCEPTION 'memory change violates authorization context'
            USING ERRCODE = 'insufficient_privilege';
    END IF;

    IF v_action = 'memory_update' THEN
        IF NEW.status IS DISTINCT FROM OLD.status
           OR NEW.deleted_at IS DISTINCT FROM OLD.deleted_at THEN
            RAISE EXCEPTION 'memory_update cannot change status'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    ELSIF v_action = 'memory_archive' THEN
        IF OLD.status IS DISTINCT FROM 'active'
           OR NEW.status IS DISTINCT FROM 'archived'
           OR NEW.content IS DISTINCT FROM OLD.content
           OR NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256
           OR NEW.metadata IS DISTINCT FROM OLD.metadata
           OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
           OR NEW.deleted_at IS NOT NULL THEN
            RAISE EXCEPTION 'memory_archive can only change status'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    ELSIF v_action = 'memory_delete' THEN
        IF NEW.status IS DISTINCT FROM 'deleted'
           OR NEW.content IS DISTINCT FROM ''
           OR NEW.metadata IS DISTINCT FROM '{}'::pg_catalog.jsonb
           OR NEW.deleted_at IS NULL
           OR NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256 THEN
            RAISE EXCEPTION 'memory_delete must retire the authorized row'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    ELSE
        RAISE EXCEPTION 'action cannot modify memory'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END;
$enforce$;

CREATE TRIGGER memory_change_guard
    BEFORE UPDATE ON memory_rls_shadow.memory_item
    FOR EACH ROW
    EXECUTE FUNCTION memory_rls_shadow.enforce_memory_change();

CREATE FUNCTION memory_rls_shadow.audit_append_only()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $audit$
BEGIN
    RAISE EXCEPTION 'memory audit is append-only'
        USING ERRCODE = 'insufficient_privilege';
END;
$audit$;

CREATE TRIGGER memory_audit_no_change
    BEFORE UPDATE OR DELETE ON memory_rls_shadow.memory_audit
    FOR EACH ROW
    EXECUTE FUNCTION memory_rls_shadow.audit_append_only();

ALTER FUNCTION memory_rls_shadow.enforce_memory_change() OWNER TO agent_auth_shadow_memory_owner;
ALTER FUNCTION memory_rls_shadow.audit_append_only() OWNER TO agent_auth_shadow_memory_owner;
REVOKE ALL ON FUNCTION memory_rls_shadow.enforce_memory_change() FROM PUBLIC;
REVOKE ALL ON FUNCTION memory_rls_shadow.audit_append_only() FROM PUBLIC;

ALTER TABLE memory_rls_shadow.memory_item ENABLE ROW LEVEL SECURITY;
ALTER TABLE memory_rls_shadow.memory_item FORCE ROW LEVEL SECURITY;
ALTER TABLE memory_rls_shadow.memory_audit ENABLE ROW LEVEL SECURITY;
ALTER TABLE memory_rls_shadow.memory_audit FORCE ROW LEVEL SECURITY;

CREATE POLICY memory_has_context ON memory_rls_shadow.memory_item
AS PERMISSIVE FOR ALL
USING ((SELECT ctx.xact_id FROM auth_shadow.current_context() AS ctx) = pg_catalog.pg_current_xact_id())
WITH CHECK ((SELECT ctx.xact_id FROM auth_shadow.current_context() AS ctx) = pg_catalog.pg_current_xact_id());

CREATE POLICY memory_same_tenant ON memory_rls_shadow.memory_item
AS RESTRICTIVE FOR ALL
USING (tenant_id = (SELECT ctx.tenant_id FROM auth_shadow.current_context() AS ctx))
WITH CHECK (tenant_id = (SELECT ctx.tenant_id FROM auth_shadow.current_context() AS ctx));

CREATE POLICY memory_resource_type ON memory_rls_shadow.memory_item
AS RESTRICTIVE FOR ALL
USING ((SELECT ctx.resource_type FROM auth_shadow.current_context() AS ctx) = 'memory')
WITH CHECK ((SELECT ctx.resource_type FROM auth_shadow.current_context() AS ctx) = 'memory');

CREATE POLICY memory_id_pin ON memory_rls_shadow.memory_item
AS RESTRICTIVE FOR ALL
USING (
    (SELECT ctx.memory_id FROM auth_shadow.current_context() AS ctx) IS NULL
    OR (SELECT ctx.memory_id FROM auth_shadow.current_context() AS ctx) = id
)
WITH CHECK (
    (SELECT ctx.memory_id FROM auth_shadow.current_context() AS ctx) IS NULL
    OR (SELECT ctx.memory_id FROM auth_shadow.current_context() AS ctx) = id
);

CREATE POLICY memory_version_pin ON memory_rls_shadow.memory_item
AS RESTRICTIVE FOR ALL
USING (
    (SELECT ctx.expected_version FROM auth_shadow.current_context() AS ctx) IS NULL
    OR version = (SELECT ctx.expected_version FROM auth_shadow.current_context() AS ctx)
    OR version = (SELECT ctx.expected_version FROM auth_shadow.current_context() AS ctx) + 1
)
WITH CHECK (
    (SELECT ctx.expected_version FROM auth_shadow.current_context() AS ctx) IS NULL
    OR version = (SELECT ctx.expected_version FROM auth_shadow.current_context() AS ctx)
    OR version = (SELECT ctx.expected_version FROM auth_shadow.current_context() AS ctx) + 1
);

CREATE POLICY memory_select_action ON memory_rls_shadow.memory_item
AS RESTRICTIVE FOR SELECT
USING (
    (SELECT ctx.action FROM auth_shadow.current_context() AS ctx) IN (
        'memory_create_user', 'memory_create_tenant',
        'memory_list_user', 'memory_list_tenant', 'memory_list_visible', 'memory_get',
        'memory_update', 'memory_archive', 'memory_delete'
    )
);

CREATE POLICY memory_select_scope ON memory_rls_shadow.memory_item
AS RESTRICTIVE FOR SELECT
USING (
    CASE (SELECT ctx.action FROM auth_shadow.current_context() AS ctx)
        WHEN 'memory_create_user' THEN
            scope = 'user'
            AND user_id = (SELECT ctx.actor_id FROM auth_shadow.current_context() AS ctx)
            AND NOT (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
        WHEN 'memory_create_tenant' THEN
            scope = 'tenant'
            AND user_id IS NULL
            AND (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
        WHEN 'memory_list_user' THEN
            scope = 'user'
            AND user_id = (SELECT ctx.actor_id FROM auth_shadow.current_context() AS ctx)
            AND NOT (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
        WHEN 'memory_list_tenant' THEN
            scope = 'tenant'
            AND (SELECT ctx.allow_tenant_read FROM auth_shadow.current_context() AS ctx)
            AND NOT (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
        WHEN 'memory_list_visible' THEN
            NOT (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
            AND (
                (scope = 'user' AND user_id = (SELECT ctx.actor_id FROM auth_shadow.current_context() AS ctx))
                OR (scope = 'tenant' AND (SELECT ctx.allow_tenant_read FROM auth_shadow.current_context() AS ctx))
            )
        WHEN 'memory_get' THEN
            NOT (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
            AND (SELECT ctx.memory_id FROM auth_shadow.current_context() AS ctx) IS NOT NULL
            AND (
                (scope = 'user' AND user_id = (SELECT ctx.actor_id FROM auth_shadow.current_context() AS ctx))
                OR (scope = 'tenant' AND (SELECT ctx.allow_tenant_read FROM auth_shadow.current_context() AS ctx))
            )
        WHEN 'memory_update' THEN true
        WHEN 'memory_archive' THEN true
        WHEN 'memory_delete' THEN true
        ELSE false
    END
    AND (
        (SELECT ctx.action FROM auth_shadow.current_context() AS ctx) NOT IN (
            'memory_update', 'memory_archive', 'memory_delete'
        )
        OR (
            (SELECT ctx.memory_id FROM auth_shadow.current_context() AS ctx) IS NOT NULL
            AND (SELECT ctx.expected_version FROM auth_shadow.current_context() AS ctx) IS NOT NULL
            AND (
                (
                    scope = 'user'
                    AND user_id = (SELECT ctx.actor_id FROM auth_shadow.current_context() AS ctx)
                    AND NOT (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
                )
                OR (
                    scope = 'tenant'
                    AND (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
                )
            )
        )
    )
);

CREATE POLICY memory_insert_rule ON memory_rls_shadow.memory_item
AS RESTRICTIVE FOR INSERT
WITH CHECK (
    status = 'active'
    AND version = 1
    AND created_by = (SELECT ctx.actor_id FROM auth_shadow.current_context() AS ctx)
    AND (
        (
            (SELECT ctx.action FROM auth_shadow.current_context() AS ctx) = 'memory_create_user'
            AND scope = 'user'
            AND user_id = (SELECT ctx.actor_id FROM auth_shadow.current_context() AS ctx)
            AND NOT (SELECT ctx.allow_tenant_read FROM auth_shadow.current_context() AS ctx)
            AND NOT (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
        )
        OR (
            (SELECT ctx.action FROM auth_shadow.current_context() AS ctx) = 'memory_create_tenant'
            AND scope = 'tenant'
            AND user_id IS NULL
            AND (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
        )
    )
);

CREATE POLICY memory_update_command ON memory_rls_shadow.memory_item
AS RESTRICTIVE FOR UPDATE
USING (
    (SELECT ctx.action FROM auth_shadow.current_context() AS ctx) IN (
        'memory_update', 'memory_archive', 'memory_delete'
    )
)
WITH CHECK (
    (SELECT ctx.action FROM auth_shadow.current_context() AS ctx) IN (
        'memory_update', 'memory_archive', 'memory_delete'
    )
);

CREATE POLICY memory_update_scope ON memory_rls_shadow.memory_item
AS RESTRICTIVE FOR UPDATE
USING (
    (
        scope = 'user'
        AND user_id = (SELECT ctx.actor_id FROM auth_shadow.current_context() AS ctx)
        AND NOT (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
    )
    OR (
        scope = 'tenant'
        AND (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
    )
)
WITH CHECK (
    (
        scope = 'user'
        AND user_id = (SELECT ctx.actor_id FROM auth_shadow.current_context() AS ctx)
        AND NOT (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
    )
    OR (
        scope = 'tenant'
        AND (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
    )
);

CREATE POLICY audit_has_context ON memory_rls_shadow.memory_audit
AS PERMISSIVE FOR ALL
USING ((SELECT ctx.xact_id FROM auth_shadow.current_context() AS ctx) = pg_catalog.pg_current_xact_id())
WITH CHECK ((SELECT ctx.xact_id FROM auth_shadow.current_context() AS ctx) = pg_catalog.pg_current_xact_id());

CREATE POLICY audit_context_identity ON memory_rls_shadow.memory_audit
AS RESTRICTIVE FOR ALL
USING (
    tenant_id = (SELECT ctx.tenant_id FROM auth_shadow.current_context() AS ctx)
    AND actor_id = (SELECT ctx.actor_id FROM auth_shadow.current_context() AS ctx)
)
WITH CHECK (
    tenant_id = (SELECT ctx.tenant_id FROM auth_shadow.current_context() AS ctx)
    AND actor_id = (SELECT ctx.actor_id FROM auth_shadow.current_context() AS ctx)
    AND action = CASE (SELECT ctx.action FROM auth_shadow.current_context() AS ctx)
        WHEN 'memory_create_user' THEN 'create'
        WHEN 'memory_create_tenant' THEN 'create'
        WHEN 'memory_update' THEN 'update'
        WHEN 'memory_archive' THEN 'archive'
        WHEN 'memory_delete' THEN 'delete'
        ELSE NULL
    END
);
