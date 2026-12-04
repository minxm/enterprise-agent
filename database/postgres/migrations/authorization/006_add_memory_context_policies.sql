-- Day73 formal authorization draft.
-- Not applied by Flyway or by agent-python/migrations.
-- Refuses databases enterprise, day71_auth_shadow, and day72_auth_shadow.
-- Requires this session to set auth.migration_confirm = formal-authorization-draft.
-- Removing that refusal is a separate approval. It is not granted by this file.

-- Phase A. One transaction has one authorization mode.
-- When auth.current_context() returns a row, only the context policies can
-- match. The GUC policies are rewritten in this same transaction so they also
-- require that no context row exists. A forged GUC therefore cannot add rows
-- to a consumed grant. When no context row exists, the GUC expressions are the
-- production expressions and the context policies match nothing.
-- This is not a second permissive policy, and it is not a restrictive policy
-- that requires a context. Old Python transactions that only set GUC still see
-- their existing rows.
-- The row filters follow plan section 2.3. They are stricter than the Day72
-- shadow SELECT policy, which allowed get, update, archive, delete, and expire
-- to see every row in the tenant. That shadow policy is not copied.
-- PostgreSQL applies each SELECT policy USING expression to an UPDATE's old
-- row and again to its new row. A write SELECT policy therefore has to accept
-- both legal images for that one action. It does not accept every version, and
-- the read actions do not share those write images. UPDATE USING still admits
-- only the old row. UPDATE WITH CHECK still admits only the new row.
-- This file does not replace agent.memory_audit_immutable.

DO $memory_a$
BEGIN
    IF current_database() IN ('enterprise', 'day71_auth_shadow', 'day72_auth_shadow') THEN
        RAISE EXCEPTION 'formal authorization draft refuses database %', current_database();
    END IF;
    IF pg_catalog.current_setting('auth.migration_confirm', true) IS DISTINCT FROM 'formal-authorization-draft' THEN
        RAISE EXCEPTION 'set auth.migration_confirm = formal-authorization-draft for this session';
    END IF;
    IF pg_catalog.current_setting('auth.memory_policy_basis', true) IS DISTINCT FROM 'plan-2.3-dispatch' THEN
        RAISE EXCEPTION 'set auth.memory_policy_basis = plan-2.3-dispatch; context and GUC are mutually exclusive in one transaction';
    END IF;
    IF to_regprocedure('auth.current_context()') IS NULL THEN
        RAISE EXCEPTION 'phase 1 current_context() is missing';
    END IF;
    IF to_regprocedure('agent.memory_audit_immutable()') IS NULL THEN
        RAISE EXCEPTION 'agent.memory_audit_immutable() must remain in place';
    END IF;
    IF to_regprocedure('agent.memory_context_write_guard()') IS NOT NULL THEN
        RAISE EXCEPTION 'memory context write guard already exists';
    END IF;
    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_class AS relation
        JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE namespace.nspname = 'agent'
          AND relation.relname IN ('memory_item', 'memory_audit')
          AND relation.relrowsecurity
          AND relation.relforcerowsecurity
        HAVING count(*) = 2
    ) THEN
        RAISE EXCEPTION 'memory tables must already force row level security';
    END IF;
    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_policy AS policy
        JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
        JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE namespace.nspname = 'agent'
          AND policy.polname IN (
              'memory_item_context_select',
              'memory_item_context_select_update',
              'memory_item_context_select_archive',
              'memory_item_context_select_delete',
              'memory_item_context_select_expire',
              'memory_item_context_insert',
              'memory_item_context_update',
              'memory_audit_context'
          )
    ) THEN
        RAISE EXCEPTION 'memory context policies already exist';
    END IF;
    IF (
        SELECT count(*)
        FROM pg_catalog.pg_policy AS policy
        JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
        JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE namespace.nspname = 'agent'
          AND (relation.relname, policy.polname) IN (
              ('memory_item', 'memory_item_user'),
              ('memory_item', 'memory_item_tenant_read'),
              ('memory_item', 'memory_item_tenant_insert'),
              ('memory_item', 'memory_item_tenant_update'),
              ('memory_item', 'memory_item_maintainer'),
              ('memory_audit', 'memory_audit_tenant'),
              ('memory_audit', 'memory_audit_maintainer')
          )
    ) <> 7 THEN
        RAISE EXCEPTION 'production memory GUC or maintainer policies are missing';
    END IF;
END
$memory_a$;

-- The five names stay the same so phase B can still drop them. Their predicates
-- gain one guard: a context row turns the GUC path off for this transaction.
DROP POLICY memory_item_user ON agent.memory_item;
CREATE POLICY memory_item_user ON agent.memory_item
    USING (
        (
            tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
            AND scope = 'user'
            AND user_id = NULLIF(current_setting('app.actor_id', true), '')::uuid
        )
        AND NOT EXISTS (SELECT 1 FROM auth.current_context())
    )
    WITH CHECK (
        (
            tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
            AND scope = 'user'
            AND user_id = NULLIF(current_setting('app.actor_id', true), '')::uuid
        )
        AND NOT EXISTS (SELECT 1 FROM auth.current_context())
    );

DROP POLICY memory_item_tenant_read ON agent.memory_item;
CREATE POLICY memory_item_tenant_read ON agent.memory_item
    FOR SELECT
    USING (
        (
            tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
            AND scope = 'tenant'
            AND (
                current_setting('app.tenant_memory_read', true) = 'on'
                OR current_setting('app.tenant_memory_write', true) = 'on'
            )
        )
        AND NOT EXISTS (SELECT 1 FROM auth.current_context())
    );

DROP POLICY memory_item_tenant_insert ON agent.memory_item;
CREATE POLICY memory_item_tenant_insert ON agent.memory_item
    FOR INSERT
    WITH CHECK (
        (
            tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
            AND scope = 'tenant'
            AND current_setting('app.tenant_memory_write', true) = 'on'
        )
        AND NOT EXISTS (SELECT 1 FROM auth.current_context())
    );

DROP POLICY memory_item_tenant_update ON agent.memory_item;
CREATE POLICY memory_item_tenant_update ON agent.memory_item
    FOR UPDATE
    USING (
        (
            tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
            AND scope = 'tenant'
            AND current_setting('app.tenant_memory_write', true) = 'on'
        )
        AND NOT EXISTS (SELECT 1 FROM auth.current_context())
    )
    WITH CHECK (
        (
            tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
            AND scope = 'tenant'
            AND current_setting('app.tenant_memory_write', true) = 'on'
        )
        AND NOT EXISTS (SELECT 1 FROM auth.current_context())
    );

DROP POLICY memory_audit_tenant ON agent.memory_audit;
CREATE POLICY memory_audit_tenant ON agent.memory_audit
    USING (
        (
            tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
            AND (
                actor_id = NULLIF(current_setting('app.actor_id', true), '')::uuid
                OR current_setting('app.tenant_memory_read', true) = 'on'
                OR current_setting('app.tenant_memory_write', true) = 'on'
            )
        )
        AND NOT EXISTS (SELECT 1 FROM auth.current_context())
    )
    WITH CHECK (
        (
            tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
            AND actor_id = NULLIF(current_setting('app.actor_id', true), '')::uuid
        )
        AND NOT EXISTS (SELECT 1 FROM auth.current_context())
    );

CREATE POLICY memory_item_context_select ON agent.memory_item
    AS PERMISSIVE
    FOR SELECT
    TO agent_app
    USING (
        EXISTS (
            SELECT 1
            FROM auth.current_context() AS ctx
            WHERE ctx.tenant_id = agent.memory_item.tenant_id
              AND ctx.resource_type = 'memory'
              AND (
                    (
                        ctx.action = 'memory_list_user'
                        AND agent.memory_item.scope = 'user'
                        AND agent.memory_item.user_id = ctx.actor_id
                        AND ctx.allow_tenant_read = false
                        AND ctx.allow_tenant_write = false
                    )
                    OR (
                        ctx.action = 'memory_list_tenant'
                        AND agent.memory_item.scope = 'tenant'
                        AND ctx.allow_tenant_read = true
                        AND ctx.allow_tenant_write = false
                    )
                    OR (
                        ctx.action = 'memory_list_visible'
                        AND ctx.allow_tenant_read = true
                        AND ctx.allow_tenant_write = false
                        AND (
                            agent.memory_item.scope = 'tenant'
                            OR (
                                agent.memory_item.scope = 'user'
                                AND agent.memory_item.user_id = ctx.actor_id
                            )
                        )
                    )
                    OR (
                        ctx.action = 'memory_get'
                        AND agent.memory_item.id = ctx.memory_id
                        AND ctx.allow_tenant_write = false
                    )
              )
        )
    );

CREATE POLICY memory_item_context_insert ON agent.memory_item
    AS PERMISSIVE
    FOR INSERT
    TO agent_app
    WITH CHECK (
        EXISTS (
            SELECT 1
            FROM auth.current_context() AS ctx
            WHERE ctx.tenant_id = agent.memory_item.tenant_id
              AND ctx.resource_type = 'memory'
              AND ctx.memory_id IS NULL
              AND (
                    (
                        ctx.action = 'memory_create_user'
                        AND agent.memory_item.scope = 'user'
                        AND agent.memory_item.user_id = ctx.actor_id
                        AND ctx.allow_tenant_read = false
                        AND ctx.allow_tenant_write = false
                    )
                    OR (
                        ctx.action = 'memory_create_tenant'
                        AND agent.memory_item.scope = 'tenant'
                        AND agent.memory_item.user_id IS NULL
                        AND ctx.allow_tenant_write = true
                    )
              )
        )
    );

-- These three policies are not read policies. Each one names the two row
-- images PostgreSQL will test for that write: the old row and the new row.
CREATE POLICY memory_item_context_select_update ON agent.memory_item
    AS PERMISSIVE
    FOR SELECT
    TO agent_app
    USING (
        EXISTS (
            SELECT 1
            FROM auth.current_context() AS ctx
            WHERE ctx.action = 'memory_update'
              AND ctx.resource_type = 'memory'
              AND ctx.tenant_id = agent.memory_item.tenant_id
              AND agent.memory_item.id = ctx.memory_id
              AND agent.memory_item.status = 'active'
              AND agent.memory_item.version IN (ctx.expected_version, ctx.expected_version + 1)
              AND (
                    (agent.memory_item.scope = 'user' AND agent.memory_item.user_id = ctx.actor_id)
                    OR (
                        agent.memory_item.scope = 'tenant'
                        AND agent.memory_item.user_id IS NULL
                        AND ctx.allow_tenant_write
                    )
              )
        )
    );

CREATE POLICY memory_item_context_select_archive ON agent.memory_item
    AS PERMISSIVE
    FOR SELECT
    TO agent_app
    USING (
        EXISTS (
            SELECT 1
            FROM auth.current_context() AS ctx
            WHERE ctx.action = 'memory_archive'
              AND ctx.resource_type = 'memory'
              AND ctx.tenant_id = agent.memory_item.tenant_id
              AND agent.memory_item.id = ctx.memory_id
              AND (
                    (
                        agent.memory_item.version = ctx.expected_version
                        AND agent.memory_item.status = 'active'
                    )
                    OR (
                        agent.memory_item.version = ctx.expected_version + 1
                        AND agent.memory_item.status = 'archived'
                    )
              )
              AND (
                    (agent.memory_item.scope = 'user' AND agent.memory_item.user_id = ctx.actor_id)
                    OR (
                        agent.memory_item.scope = 'tenant'
                        AND agent.memory_item.user_id IS NULL
                        AND ctx.allow_tenant_write
                    )
              )
        )
    );

CREATE POLICY memory_item_context_select_delete ON agent.memory_item
    AS PERMISSIVE
    FOR SELECT
    TO agent_app
    USING (
        EXISTS (
            SELECT 1
            FROM auth.current_context() AS ctx
            WHERE ctx.action = 'memory_delete'
              AND ctx.resource_type = 'memory'
              AND ctx.tenant_id = agent.memory_item.tenant_id
              AND agent.memory_item.id = ctx.memory_id
              AND (
                    (
                        agent.memory_item.version = ctx.expected_version
                        AND agent.memory_item.status <> 'deleted'
                    )
                    OR (
                        agent.memory_item.version = ctx.expected_version + 1
                        AND agent.memory_item.status = 'deleted'
                    )
              )
              AND (
                    (agent.memory_item.scope = 'user' AND agent.memory_item.user_id = ctx.actor_id)
                    OR (
                        agent.memory_item.scope = 'tenant'
                        AND agent.memory_item.user_id IS NULL
                        AND ctx.allow_tenant_write
                    )
              )
        )
    );

-- Expire is not a read grant. Both images stay inside this action: the due
-- active row, and the same due row after it becomes expired. Lists and
-- memory_get do not use this policy.
CREATE POLICY memory_item_context_select_expire ON agent.memory_item
    AS PERMISSIVE
    FOR SELECT
    TO agent_app
    USING (
        EXISTS (
            SELECT 1
            FROM auth.current_context() AS ctx
            WHERE ctx.action = 'memory_expire_due'
              AND ctx.resource_type = 'memory'
              AND ctx.tenant_id = agent.memory_item.tenant_id
              AND ctx.actor_id = auth.maintenance_actor()
              AND agent.memory_item.expires_at IS NOT NULL
              AND agent.memory_item.expires_at <= pg_catalog.clock_timestamp()
              AND agent.memory_item.status IN ('active', 'expired')
        )
    );

CREATE POLICY memory_item_context_update ON agent.memory_item
    AS PERMISSIVE
    FOR UPDATE
    TO agent_app
    USING (
        EXISTS (
            SELECT 1
            FROM auth.current_context() AS ctx
            WHERE ctx.tenant_id = agent.memory_item.tenant_id
              AND ctx.resource_type = 'memory'
              AND (
                    (
                        ctx.action = 'memory_update'
                        AND agent.memory_item.id = ctx.memory_id
                        AND agent.memory_item.version = ctx.expected_version
                        AND agent.memory_item.status = 'active'
                        AND (
                            (agent.memory_item.scope = 'user' AND agent.memory_item.user_id = ctx.actor_id)
                            OR (
                                agent.memory_item.scope = 'tenant'
                                AND agent.memory_item.user_id IS NULL
                                AND ctx.allow_tenant_write
                            )
                        )
                    )
                    OR (
                        ctx.action = 'memory_archive'
                        AND agent.memory_item.id = ctx.memory_id
                        AND agent.memory_item.version = ctx.expected_version
                        AND agent.memory_item.status = 'active'
                        AND (
                            (agent.memory_item.scope = 'user' AND agent.memory_item.user_id = ctx.actor_id)
                            OR (
                                agent.memory_item.scope = 'tenant'
                                AND agent.memory_item.user_id IS NULL
                                AND ctx.allow_tenant_write
                            )
                        )
                    )
                    OR (
                        ctx.action = 'memory_delete'
                        AND agent.memory_item.id = ctx.memory_id
                        AND agent.memory_item.version = ctx.expected_version
                        AND agent.memory_item.status <> 'deleted'
                        AND (
                            (agent.memory_item.scope = 'user' AND agent.memory_item.user_id = ctx.actor_id)
                            OR (
                                agent.memory_item.scope = 'tenant'
                                AND agent.memory_item.user_id IS NULL
                                AND ctx.allow_tenant_write
                            )
                        )
                    )
                    OR (
                        ctx.action = 'memory_expire_due'
                        AND ctx.actor_id = auth.maintenance_actor()
                        AND agent.memory_item.status = 'active'
                        AND agent.memory_item.expires_at IS NOT NULL
                        AND agent.memory_item.expires_at <= pg_catalog.clock_timestamp()
                    )
              )
        )
    )
    WITH CHECK (
        EXISTS (
            SELECT 1
            FROM auth.current_context() AS ctx
            WHERE ctx.tenant_id = agent.memory_item.tenant_id
              AND ctx.resource_type = 'memory'
              AND (
                    (
                        ctx.action = 'memory_update'
                        AND agent.memory_item.id = ctx.memory_id
                        AND agent.memory_item.version = ctx.expected_version + 1
                        AND agent.memory_item.status = 'active'
                        AND (
                            (agent.memory_item.scope = 'user' AND agent.memory_item.user_id = ctx.actor_id)
                            OR (
                                agent.memory_item.scope = 'tenant'
                                AND agent.memory_item.user_id IS NULL
                                AND ctx.allow_tenant_write
                            )
                        )
                    )
                    OR (
                        ctx.action = 'memory_archive'
                        AND agent.memory_item.id = ctx.memory_id
                        AND agent.memory_item.version = ctx.expected_version + 1
                        AND agent.memory_item.status = 'archived'
                        AND (
                            (agent.memory_item.scope = 'user' AND agent.memory_item.user_id = ctx.actor_id)
                            OR (
                                agent.memory_item.scope = 'tenant'
                                AND agent.memory_item.user_id IS NULL
                                AND ctx.allow_tenant_write
                            )
                        )
                    )
                    OR (
                        ctx.action = 'memory_delete'
                        AND agent.memory_item.id = ctx.memory_id
                        AND agent.memory_item.version = ctx.expected_version + 1
                        AND agent.memory_item.status = 'deleted'
                        AND (
                            (agent.memory_item.scope = 'user' AND agent.memory_item.user_id = ctx.actor_id)
                            OR (
                                agent.memory_item.scope = 'tenant'
                                AND agent.memory_item.user_id IS NULL
                                AND ctx.allow_tenant_write
                            )
                        )
                    )
                    OR (
                        ctx.action = 'memory_expire_due'
                        AND ctx.actor_id = auth.maintenance_actor()
                        AND agent.memory_item.status = 'expired'
                        AND agent.memory_item.expires_at IS NOT NULL
                        AND agent.memory_item.expires_at <= pg_catalog.clock_timestamp()
                    )
              )
        )
    );

CREATE POLICY memory_audit_context ON agent.memory_audit
    AS PERMISSIVE
    FOR ALL
    TO agent_app
    USING (
        EXISTS (
            SELECT 1
            FROM auth.current_context() AS ctx
            WHERE ctx.tenant_id = agent.memory_audit.tenant_id
              AND ctx.resource_type = 'memory'
              AND (
                    agent.memory_audit.actor_id = ctx.actor_id
                    OR ctx.allow_tenant_read
                    OR ctx.allow_tenant_write
              )
        )
    )
    WITH CHECK (
        EXISTS (
            SELECT 1
            FROM auth.current_context() AS ctx
            WHERE ctx.tenant_id = agent.memory_audit.tenant_id
              AND agent.memory_audit.actor_id = ctx.actor_id
              AND ctx.resource_type = 'memory'
              AND (
                    ctx.action <> 'memory_expire_due'
                    OR agent.memory_audit.actor_id = auth.maintenance_actor()
              )
        )
    );

-- RLS can see the new row, but not the pair of old and new values. This guard
-- rejects an archive or delete that rewrites identity or body columns, and an
-- update that changes the bound resource. It does not replace the audit trigger.
CREATE FUNCTION agent.memory_context_write_guard()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $guard$
DECLARE
    v_action pg_catalog.text;
    v_actor pg_catalog.uuid;
BEGIN
    IF current_user = 'agent_migrator' THEN
        RETURN NEW;
    END IF;
    SELECT ctx.action, ctx.actor_id
    INTO v_action, v_actor
    FROM auth.current_context() AS ctx;
    IF v_action = 'memory_expire_due' THEN
        IF OLD.status IS DISTINCT FROM 'active'
           OR NEW.status IS DISTINCT FROM 'expired'
           OR OLD.expires_at IS NULL
           OR OLD.expires_at > pg_catalog.clock_timestamp()
           OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
           OR NEW.content IS DISTINCT FROM OLD.content
           OR NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256
           OR NEW.metadata IS DISTINCT FROM OLD.metadata
           OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
           OR NEW.user_id IS DISTINCT FROM OLD.user_id
           OR NEW.scope IS DISTINCT FROM OLD.scope
           OR NEW.id IS DISTINCT FROM OLD.id
           OR NEW.version IS DISTINCT FROM OLD.version + 1
           OR NEW.updated_by IS DISTINCT FROM v_actor
        THEN
            RAISE EXCEPTION 'memory expire can only mark a due active row expired'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        PERFORM auth.claim_expire_slot();
        RETURN NEW;
    END IF;
    IF v_action IS NULL OR v_action NOT IN ('memory_update', 'memory_archive', 'memory_delete') THEN
        RETURN NEW;
    END IF;
    IF NEW.id IS DISTINCT FROM OLD.id
       OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
       OR NEW.user_id IS DISTINCT FROM OLD.user_id
       OR NEW.scope IS DISTINCT FROM OLD.scope
       OR NEW.memory_type IS DISTINCT FROM OLD.memory_type
       OR NEW.source IS DISTINCT FROM OLD.source
       OR NEW.confidence IS DISTINCT FROM OLD.confidence
       OR NEW.created_at IS DISTINCT FROM OLD.created_at
       OR NEW.created_by IS DISTINCT FROM OLD.created_by
       OR NEW.source_conversation_id IS DISTINCT FROM OLD.source_conversation_id
       OR NEW.version IS DISTINCT FROM OLD.version + 1
       OR NEW.updated_by IS DISTINCT FROM v_actor
    THEN
        RAISE EXCEPTION 'memory write cannot change the bound resource'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF v_action = 'memory_update' THEN
        IF NEW.status IS DISTINCT FROM OLD.status
           OR NEW.deleted_at IS DISTINCT FROM OLD.deleted_at
           OR NEW.metadata IS DISTINCT FROM OLD.metadata
        THEN
            RAISE EXCEPTION 'memory update cannot change status or metadata'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    ELSIF v_action = 'memory_archive' THEN
        IF OLD.status IS DISTINCT FROM 'active'
           OR NEW.status IS DISTINCT FROM 'archived'
           OR NEW.content IS DISTINCT FROM OLD.content
           OR NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256
           OR NEW.metadata IS DISTINCT FROM OLD.metadata
           OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
           OR NEW.deleted_at IS DISTINCT FROM OLD.deleted_at
        THEN
            RAISE EXCEPTION 'memory archive can only change status and version'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    ELSIF v_action = 'memory_delete' THEN
        IF OLD.status = 'deleted'
           OR NEW.status IS DISTINCT FROM 'deleted'
           OR NEW.content IS DISTINCT FROM ''
           OR NEW.metadata IS DISTINCT FROM '{}'::pg_catalog.jsonb
           OR NEW.deleted_at IS NULL
           OR NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256
           OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
        THEN
            RAISE EXCEPTION 'memory delete can only tombstone the bound resource'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    END IF;
    RETURN NEW;
END;
$guard$;

REVOKE ALL ON FUNCTION agent.memory_context_write_guard() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION agent.memory_context_write_guard() TO agent_app, agent_migrator;

CREATE TRIGGER memory_context_write_guard
    BEFORE UPDATE ON agent.memory_item
    FOR EACH ROW
    EXECUTE FUNCTION agent.memory_context_write_guard();

DO $memory_a_dispatch$
BEGIN
    IF (
        SELECT count(*)
        FROM pg_catalog.pg_policy AS policy
        JOIN pg_catalog.pg_class AS relation ON relation.oid = policy.polrelid
        JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE namespace.nspname = 'agent'
          AND (relation.relname, policy.polname) IN (
              ('memory_item', 'memory_item_user'),
              ('memory_item', 'memory_item_tenant_read'),
              ('memory_item', 'memory_item_tenant_insert'),
              ('memory_item', 'memory_item_tenant_update'),
              ('memory_audit', 'memory_audit_tenant')
          )
          AND (
                COALESCE(pg_catalog.pg_get_expr(policy.polqual, policy.polrelid), '') LIKE '%auth.current_context%'
                OR COALESCE(pg_catalog.pg_get_expr(policy.polwithcheck, policy.polrelid), '') LIKE '%auth.current_context%'
          )
    ) <> 5 THEN
        RAISE EXCEPTION 'GUC policies must be inactive while auth.current_context() returns a row';
    END IF;
END
$memory_a_dispatch$;
