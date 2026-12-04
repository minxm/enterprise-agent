-- Day69 unified authorization shadow.
-- Does not alter auth_proto, auth_shadow, memory_rls_shadow, expire_rls_shadow,
-- agent, or business. issue_memory_grant and issue_run_grant keep the Day66
-- signatures. Expire stays a separate one-shot table so consume_grant cannot
-- delete it, but all three kinds share authorization_request and
-- transaction_context.

CREATE SCHEMA auth_unified_shadow AUTHORIZATION agent_auth_shadow_unified_owner;
REVOKE ALL ON SCHEMA auth_unified_shadow FROM PUBLIC;
GRANT USAGE ON SCHEMA auth_unified_shadow TO agent_auth_shadow_authorizer, agent_auth_shadow_app;

CREATE FUNCTION auth_unified_shadow.maintenance_actor()
RETURNS pg_catalog.uuid
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog
AS $actor$ SELECT 'ffffffff-ffff-4fff-8fff-ffffffffff01'::pg_catalog.uuid; $actor$;

CREATE FUNCTION auth_unified_shadow.memory_claim_allowed(
    p_action pg_catalog.text, p_scope pg_catalog.text, p_read pg_catalog.bool,
    p_write pg_catalog.bool, p_memory pg_catalog.uuid, p_version pg_catalog.int4
) RETURNS pg_catalog.bool
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog
AS $allowed$
    SELECT CASE p_action
        WHEN 'memory_create_user' THEN p_scope = 'user' AND NOT p_read AND NOT p_write AND p_memory IS NULL AND p_version IS NULL
        WHEN 'memory_create_tenant' THEN p_scope = 'tenant' AND p_write AND p_memory IS NULL AND p_version IS NULL
        WHEN 'memory_list_user' THEN p_scope = 'user' AND NOT p_read AND NOT p_write AND p_memory IS NULL AND p_version IS NULL
        WHEN 'memory_list_tenant' THEN p_scope = 'tenant' AND p_read AND NOT p_write AND p_memory IS NULL AND p_version IS NULL
        WHEN 'memory_list_visible' THEN p_scope IS NULL AND p_read AND NOT p_write AND p_memory IS NULL AND p_version IS NULL
        WHEN 'memory_get' THEN p_scope IS NULL AND NOT p_write AND p_memory IS NOT NULL AND p_version IS NULL
        WHEN 'memory_update' THEN p_scope IS NULL AND p_memory IS NOT NULL AND p_version IS NOT NULL AND p_version >= 1
        WHEN 'memory_archive' THEN p_scope IS NULL AND p_memory IS NOT NULL AND p_version IS NOT NULL AND p_version >= 1
        WHEN 'memory_delete' THEN p_scope IS NULL AND p_memory IS NOT NULL AND p_version IS NOT NULL AND p_version >= 1
        ELSE false
    END;
$allowed$;

CREATE FUNCTION auth_unified_shadow.run_claim_allowed(
    p_action pg_catalog.text, p_thread pg_catalog.text, p_read pg_catalog.bool
) RETURNS pg_catalog.bool
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog
AS $runok$
    SELECT p_action IN ('knowledge_qa_stream', 'knowledge_qa_history')
       AND p_thread IS NOT NULL AND length(p_thread) > 0 AND p_read IS NOT NULL;
$runok$;

CREATE TABLE auth_unified_shadow.authorization_request (
    request_id pg_catalog.text PRIMARY KEY,
    kind pg_catalog.text NOT NULL,
    grant_id pg_catalog.uuid NOT NULL UNIQUE,
    tenant_id pg_catalog.uuid NOT NULL,
    actor_id pg_catalog.uuid NOT NULL,
    action pg_catalog.text NOT NULL,
    resource_type pg_catalog.text NOT NULL,
    resource_id pg_catalog.uuid,
    scope pg_catalog.text,
    allow_tenant_read pg_catalog.bool NOT NULL,
    allow_tenant_write pg_catalog.bool NOT NULL,
    thread_id pg_catalog.text,
    memory_id pg_catalog.uuid,
    expected_version pg_catalog.int4,
    batch_limit pg_catalog.int4,
    run_id pg_catalog.uuid,
    created_at pg_catalog.timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
    CONSTRAINT unified_request_kind CHECK (kind IN ('memory', 'run', 'expire')),
    CONSTRAINT unified_request_batch CHECK (
        (kind = 'expire' AND batch_limit BETWEEN 1 AND 100)
        OR (kind <> 'expire' AND batch_limit IS NULL)
    ),
    CONSTRAINT unified_request_expire_actor CHECK (
        kind <> 'expire' OR (
            actor_id = auth_unified_shadow.maintenance_actor()
            AND allow_tenant_write = false
            AND scope IS NULL
            AND memory_id IS NULL
        )
    )
);

CREATE TABLE auth_unified_shadow.authorization_grant (
    grant_id pg_catalog.uuid PRIMARY KEY,
    request_id pg_catalog.text NOT NULL UNIQUE,
    tenant_id pg_catalog.uuid NOT NULL,
    actor_id pg_catalog.uuid NOT NULL,
    action pg_catalog.text NOT NULL,
    resource_type pg_catalog.text NOT NULL,
    resource_id pg_catalog.uuid,
    scope pg_catalog.text,
    allow_tenant_read pg_catalog.bool NOT NULL,
    allow_tenant_write pg_catalog.bool NOT NULL,
    thread_id pg_catalog.text,
    memory_id pg_catalog.uuid,
    expected_version pg_catalog.int4,
    expires_at pg_catalog.timestamptz NOT NULL,
    created_at pg_catalog.timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
    CONSTRAINT unified_memory_grant_resource CHECK (resource_type = 'memory')
);

CREATE TABLE auth_unified_shadow.run_grant (
    grant_id pg_catalog.uuid PRIMARY KEY,
    request_id pg_catalog.text NOT NULL UNIQUE,
    tenant_id pg_catalog.uuid NOT NULL,
    actor_id pg_catalog.uuid NOT NULL,
    action pg_catalog.text NOT NULL,
    thread_id pg_catalog.text NOT NULL,
    allow_tenant_read pg_catalog.bool NOT NULL,
    allow_tenant_write pg_catalog.bool GENERATED ALWAYS AS (false) STORED,
    expires_at pg_catalog.timestamptz NOT NULL,
    created_at pg_catalog.timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
    CONSTRAINT unified_run_thread CHECK (length(thread_id) > 0),
    CONSTRAINT unified_run_no_write CHECK (allow_tenant_write = false)
);

CREATE TABLE auth_unified_shadow.expire_grant (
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
    CONSTRAINT unified_expire_action CHECK (action = 'memory_expire_due'),
    CONSTRAINT unified_expire_actor CHECK (actor_id = auth_unified_shadow.maintenance_actor()),
    CONSTRAINT unified_expire_batch CHECK (batch_limit BETWEEN 1 AND 100),
    CONSTRAINT unified_expire_no_write CHECK (allow_tenant_write = false)
);

CREATE TABLE auth_unified_shadow.run_authorization (
    run_id pg_catalog.uuid PRIMARY KEY,
    request_id pg_catalog.text NOT NULL UNIQUE,
    grant_id pg_catalog.uuid NOT NULL,
    tenant_id pg_catalog.uuid NOT NULL,
    actor_id pg_catalog.uuid NOT NULL,
    action pg_catalog.text NOT NULL,
    thread_id pg_catalog.text NOT NULL,
    allow_tenant_read pg_catalog.bool NOT NULL,
    allow_tenant_write pg_catalog.bool GENERATED ALWAYS AS (false) STORED,
    issued_at pg_catalog.timestamptz NOT NULL,
    expires_at pg_catalog.timestamptz NOT NULL,
    revoked_at pg_catalog.timestamptz,
    created_at pg_catalog.timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
    created_xact pg_catalog.xid8 NOT NULL,
    CONSTRAINT unified_run_authorization_thread CHECK (length(thread_id) > 0),
    CONSTRAINT unified_run_authorization_no_write CHECK (allow_tenant_write = false)
);

CREATE TABLE auth_unified_shadow.transaction_context (
    xact_id pg_catalog.xid8 PRIMARY KEY,
    grant_id pg_catalog.uuid NOT NULL,
    run_id pg_catalog.uuid,
    tenant_id pg_catalog.uuid NOT NULL,
    actor_id pg_catalog.uuid NOT NULL,
    action pg_catalog.text NOT NULL,
    resource_type pg_catalog.text NOT NULL,
    resource_id pg_catalog.uuid,
    scope pg_catalog.text,
    allow_tenant_read pg_catalog.bool NOT NULL,
    allow_tenant_write pg_catalog.bool NOT NULL,
    thread_id pg_catalog.text,
    memory_id pg_catalog.uuid,
    expected_version pg_catalog.int4,
    batch_limit pg_catalog.int4,
    applied pg_catalog.int4 NOT NULL DEFAULT 0,
    consumed_at pg_catalog.timestamptz NOT NULL,
    CONSTRAINT unified_context_run_fk
        FOREIGN KEY (run_id) REFERENCES auth_unified_shadow.run_authorization (run_id)
        ON DELETE RESTRICT,
    CONSTRAINT unified_context_batch CHECK (
        (action = 'memory_expire_due' AND batch_limit BETWEEN 1 AND 100)
        OR (action <> 'memory_expire_due' AND batch_limit IS NULL)
    )
);

CREATE TABLE auth_unified_shadow.memory_item (LIKE agent.memory_item INCLUDING ALL);
CREATE TABLE auth_unified_shadow.memory_audit (LIKE agent.memory_audit INCLUDING ALL);

ALTER TABLE auth_unified_shadow.authorization_request OWNER TO agent_auth_shadow_unified_owner;
ALTER TABLE auth_unified_shadow.authorization_grant OWNER TO agent_auth_shadow_unified_owner;
ALTER TABLE auth_unified_shadow.run_grant OWNER TO agent_auth_shadow_unified_owner;
ALTER TABLE auth_unified_shadow.expire_grant OWNER TO agent_auth_shadow_unified_owner;
ALTER TABLE auth_unified_shadow.run_authorization OWNER TO agent_auth_shadow_unified_owner;
ALTER TABLE auth_unified_shadow.transaction_context OWNER TO agent_auth_shadow_unified_owner;
ALTER TABLE auth_unified_shadow.memory_item OWNER TO agent_auth_shadow_unified_owner;
ALTER TABLE auth_unified_shadow.memory_audit OWNER TO agent_auth_shadow_unified_owner;

REVOKE ALL ON ALL TABLES IN SCHEMA auth_unified_shadow FROM PUBLIC;
GRANT SELECT, UPDATE ON auth_unified_shadow.memory_item TO agent_auth_shadow_app;
GRANT SELECT, INSERT ON auth_unified_shadow.memory_audit TO agent_auth_shadow_app;

CREATE FUNCTION auth_unified_shadow.current_context()
RETURNS TABLE (
    xact_id pg_catalog.xid8,
    grant_id pg_catalog.uuid,
    run_id pg_catalog.uuid,
    tenant_id pg_catalog.uuid,
    actor_id pg_catalog.uuid,
    action pg_catalog.text,
    resource_type pg_catalog.text,
    resource_id pg_catalog.uuid,
    scope pg_catalog.text,
    allow_tenant_read pg_catalog.bool,
    allow_tenant_write pg_catalog.bool,
    thread_id pg_catalog.text,
    memory_id pg_catalog.uuid,
    expected_version pg_catalog.int4,
    batch_limit pg_catalog.int4
)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $ctx$
    SELECT ctx.xact_id, ctx.grant_id, ctx.run_id, ctx.tenant_id, ctx.actor_id, ctx.action,
           ctx.resource_type, ctx.resource_id, ctx.scope, ctx.allow_tenant_read, ctx.allow_tenant_write,
           ctx.thread_id, ctx.memory_id, ctx.expected_version, ctx.batch_limit
    FROM auth_unified_shadow.transaction_context AS ctx
    LEFT JOIN auth_unified_shadow.run_authorization AS run ON run.run_id = ctx.run_id
    WHERE ctx.xact_id = pg_catalog.pg_current_xact_id()
      AND (
          ctx.run_id IS NULL
          OR (
              run.run_id IS NOT NULL AND run.revoked_at IS NULL
              AND run.expires_at > pg_catalog.clock_timestamp()
              AND run.allow_tenant_write = false
              AND run.thread_id = ctx.thread_id
              AND run.tenant_id = ctx.tenant_id
              AND run.actor_id = ctx.actor_id
          )
      );
$ctx$;

CREATE FUNCTION auth_unified_shadow.issue_memory_grant(
    p_grant_id pg_catalog.uuid, p_request_id pg_catalog.text, p_tenant_id pg_catalog.uuid,
    p_actor_id pg_catalog.uuid, p_action pg_catalog.text, p_resource_type pg_catalog.text,
    p_resource_id pg_catalog.uuid, p_scope pg_catalog.text, p_allow_tenant_read pg_catalog.bool,
    p_allow_tenant_write pg_catalog.bool, p_thread_id pg_catalog.text, p_memory_id pg_catalog.uuid,
    p_expected_version pg_catalog.int4, p_expires_at pg_catalog.timestamptz
) RETURNS TABLE (grant_id pg_catalog.uuid, outcome pg_catalog.text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $issue_memory$
DECLARE
    v_existing auth_unified_shadow.authorization_request%ROWTYPE;
BEGIN
    IF p_grant_id IS NULL OR p_request_id IS NULL OR length(p_request_id) < 1 OR length(p_request_id) > 128
       OR p_tenant_id IS NULL OR p_actor_id IS NULL OR p_resource_type IS DISTINCT FROM 'memory'
       OR p_expires_at IS NULL OR p_expires_at <= pg_catalog.clock_timestamp()
       OR p_expires_at > pg_catalog.clock_timestamp() + interval '3 minutes'
       OR NOT auth_unified_shadow.memory_claim_allowed(
            p_action, p_scope, p_allow_tenant_read, p_allow_tenant_write, p_memory_id, p_expected_version
       ) THEN
        RAISE EXCEPTION 'memory grant rejected' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    SELECT * INTO v_existing FROM auth_unified_shadow.authorization_request WHERE request_id = p_request_id;
    IF FOUND THEN
        IF v_existing.kind IS DISTINCT FROM 'memory'
           OR v_existing.tenant_id IS DISTINCT FROM p_tenant_id
           OR v_existing.actor_id IS DISTINCT FROM p_actor_id
           OR v_existing.action IS DISTINCT FROM p_action
           OR v_existing.resource_type IS DISTINCT FROM p_resource_type
           OR v_existing.resource_id IS DISTINCT FROM p_resource_id
           OR v_existing.scope IS DISTINCT FROM p_scope
           OR v_existing.allow_tenant_read IS DISTINCT FROM p_allow_tenant_read
           OR v_existing.allow_tenant_write IS DISTINCT FROM p_allow_tenant_write
           OR v_existing.thread_id IS DISTINCT FROM p_thread_id
           OR v_existing.memory_id IS DISTINCT FROM p_memory_id
           OR v_existing.expected_version IS DISTINCT FROM p_expected_version
           OR v_existing.batch_limit IS NOT NULL THEN
            RAISE EXCEPTION 'request claims differ' USING ERRCODE = 'unique_violation';
        END IF;
        IF EXISTS (SELECT 1 FROM auth_unified_shadow.authorization_grant g WHERE g.grant_id = v_existing.grant_id) THEN
            RETURN QUERY SELECT v_existing.grant_id, 'reused'::pg_catalog.text;
        ELSE
            RETURN QUERY SELECT v_existing.grant_id, 'consumed'::pg_catalog.text;
        END IF;
        RETURN;
    END IF;
    INSERT INTO auth_unified_shadow.authorization_request (
        request_id, kind, grant_id, tenant_id, actor_id, action, resource_type, resource_id,
        scope, allow_tenant_read, allow_tenant_write, thread_id, memory_id, expected_version, batch_limit
    ) VALUES (
        p_request_id, 'memory', p_grant_id, p_tenant_id, p_actor_id, p_action, p_resource_type, p_resource_id,
        p_scope, p_allow_tenant_read, p_allow_tenant_write, p_thread_id, p_memory_id, p_expected_version, NULL
    );
    INSERT INTO auth_unified_shadow.authorization_grant (
        grant_id, request_id, tenant_id, actor_id, action, resource_type, resource_id, scope,
        allow_tenant_read, allow_tenant_write, thread_id, memory_id, expected_version, expires_at
    ) VALUES (
        p_grant_id, p_request_id, p_tenant_id, p_actor_id, p_action, p_resource_type, p_resource_id, p_scope,
        p_allow_tenant_read, p_allow_tenant_write, p_thread_id, p_memory_id, p_expected_version, p_expires_at
    );
    RETURN QUERY SELECT p_grant_id, 'issued'::pg_catalog.text;
END;
$issue_memory$;

CREATE FUNCTION auth_unified_shadow.issue_run_grant(
    p_grant_id pg_catalog.uuid, p_request_id pg_catalog.text, p_tenant_id pg_catalog.uuid,
    p_actor_id pg_catalog.uuid, p_action pg_catalog.text, p_thread_id pg_catalog.text,
    p_allow_tenant_read pg_catalog.bool, p_expires_at pg_catalog.timestamptz
) RETURNS TABLE (grant_id pg_catalog.uuid, outcome pg_catalog.text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $issue_run$
DECLARE
    v_existing auth_unified_shadow.authorization_request%ROWTYPE;
BEGIN
    IF p_grant_id IS NULL OR p_request_id IS NULL OR length(p_request_id) < 1 OR length(p_request_id) > 128
       OR p_tenant_id IS NULL OR p_actor_id IS NULL
       OR p_expires_at IS NULL OR p_expires_at <= pg_catalog.clock_timestamp()
       OR p_expires_at > pg_catalog.clock_timestamp() + interval '3 minutes'
       OR NOT auth_unified_shadow.run_claim_allowed(p_action, p_thread_id, p_allow_tenant_read) THEN
        RAISE EXCEPTION 'run grant rejected' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    SELECT * INTO v_existing FROM auth_unified_shadow.authorization_request WHERE request_id = p_request_id;
    IF FOUND THEN
        IF v_existing.kind IS DISTINCT FROM 'run'
           OR v_existing.tenant_id IS DISTINCT FROM p_tenant_id
           OR v_existing.actor_id IS DISTINCT FROM p_actor_id
           OR v_existing.action IS DISTINCT FROM p_action
           OR v_existing.thread_id IS DISTINCT FROM p_thread_id
           OR v_existing.allow_tenant_read IS DISTINCT FROM p_allow_tenant_read
           OR v_existing.allow_tenant_write IS DISTINCT FROM false THEN
            RAISE EXCEPTION 'request claims differ' USING ERRCODE = 'unique_violation';
        END IF;
        IF EXISTS (SELECT 1 FROM auth_unified_shadow.run_grant g WHERE g.grant_id = v_existing.grant_id) THEN
            RETURN QUERY SELECT v_existing.grant_id, 'reused'::pg_catalog.text;
        ELSE
            RETURN QUERY SELECT v_existing.grant_id, 'consumed'::pg_catalog.text;
        END IF;
        RETURN;
    END IF;
    INSERT INTO auth_unified_shadow.authorization_request (
        request_id, kind, grant_id, tenant_id, actor_id, action, resource_type, resource_id,
        scope, allow_tenant_read, allow_tenant_write, thread_id, memory_id, expected_version, batch_limit
    ) VALUES (
        p_request_id, 'run', p_grant_id, p_tenant_id, p_actor_id, p_action, 'knowledge', NULL,
        NULL, p_allow_tenant_read, false, p_thread_id, NULL, NULL, NULL
    );
    INSERT INTO auth_unified_shadow.run_grant (
        grant_id, request_id, tenant_id, actor_id, action, thread_id, allow_tenant_read, expires_at
    ) VALUES (
        p_grant_id, p_request_id, p_tenant_id, p_actor_id, p_action, p_thread_id, p_allow_tenant_read, p_expires_at
    );
    RETURN QUERY SELECT p_grant_id, 'issued'::pg_catalog.text;
END;
$issue_run$;

CREATE FUNCTION auth_unified_shadow.issue_expire_grant(
    p_grant_id pg_catalog.uuid, p_request_id pg_catalog.text, p_tenant_id pg_catalog.uuid,
    p_actor_id pg_catalog.uuid, p_batch_limit pg_catalog.int4, p_expires_at pg_catalog.timestamptz
) RETURNS TABLE (grant_id pg_catalog.uuid, outcome pg_catalog.text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $issue_expire$
DECLARE
    v_existing auth_unified_shadow.authorization_request%ROWTYPE;
BEGIN
    IF p_grant_id IS NULL OR p_request_id IS NULL OR length(p_request_id) < 1 OR length(p_request_id) > 128
       OR p_tenant_id IS NULL
       OR p_actor_id IS DISTINCT FROM auth_unified_shadow.maintenance_actor()
       OR p_batch_limit IS NULL OR p_batch_limit < 1 OR p_batch_limit > 100
       OR p_expires_at IS NULL OR p_expires_at <= pg_catalog.clock_timestamp()
       OR p_expires_at > pg_catalog.clock_timestamp() + interval '3 minutes' THEN
        RAISE EXCEPTION 'expire grant rejected' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    SELECT * INTO v_existing FROM auth_unified_shadow.authorization_request WHERE request_id = p_request_id;
    IF FOUND THEN
        IF v_existing.kind IS DISTINCT FROM 'expire'
           OR v_existing.tenant_id IS DISTINCT FROM p_tenant_id
           OR v_existing.actor_id IS DISTINCT FROM p_actor_id
           OR v_existing.batch_limit IS DISTINCT FROM p_batch_limit THEN
            RAISE EXCEPTION 'request claims differ' USING ERRCODE = 'unique_violation';
        END IF;
        IF EXISTS (SELECT 1 FROM auth_unified_shadow.expire_grant g WHERE g.grant_id = v_existing.grant_id) THEN
            RETURN QUERY SELECT v_existing.grant_id, 'reused'::pg_catalog.text;
        ELSE
            RETURN QUERY SELECT v_existing.grant_id, 'consumed'::pg_catalog.text;
        END IF;
        RETURN;
    END IF;
    INSERT INTO auth_unified_shadow.authorization_request (
        request_id, kind, grant_id, tenant_id, actor_id, action, resource_type, resource_id,
        scope, allow_tenant_read, allow_tenant_write, thread_id, memory_id, expected_version, batch_limit
    ) VALUES (
        p_request_id, 'expire', p_grant_id, p_tenant_id, p_actor_id, 'memory_expire_due', 'memory', NULL,
        NULL, false, false, NULL, NULL, NULL, p_batch_limit
    );
    INSERT INTO auth_unified_shadow.expire_grant (
        grant_id, request_id, tenant_id, actor_id, batch_limit, expires_at
    ) VALUES (
        p_grant_id, p_request_id, p_tenant_id, p_actor_id, p_batch_limit, p_expires_at
    );
    RETURN QUERY SELECT p_grant_id, 'issued'::pg_catalog.text;
END;
$issue_expire$;

CREATE FUNCTION auth_unified_shadow.consume_grant(p_grant_id pg_catalog.uuid)
RETURNS TABLE (grant_id pg_catalog.uuid, action pg_catalog.text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $consume$
DECLARE
    v_xact pg_catalog.xid8 := pg_catalog.pg_current_xact_id();
    v_request pg_catalog.text;
    v_tenant pg_catalog.uuid;
    v_actor pg_catalog.uuid;
    v_action pg_catalog.text;
    v_resource_type pg_catalog.text;
    v_resource_id pg_catalog.uuid;
    v_scope pg_catalog.text;
    v_read pg_catalog.bool;
    v_write pg_catalog.bool;
    v_thread pg_catalog.text;
    v_memory pg_catalog.uuid;
    v_version pg_catalog.int4;
BEGIN
    IF EXISTS (SELECT 1 FROM auth_unified_shadow.transaction_context WHERE xact_id = v_xact) THEN
        RAISE EXCEPTION 'transaction already bound' USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;
    DELETE FROM auth_unified_shadow.authorization_grant AS grant_row
    WHERE grant_row.grant_id = p_grant_id AND grant_row.expires_at > pg_catalog.clock_timestamp()
    RETURNING grant_row.request_id, grant_row.tenant_id, grant_row.actor_id, grant_row.action,
              grant_row.resource_type, grant_row.resource_id, grant_row.scope,
              grant_row.allow_tenant_read, grant_row.allow_tenant_write, grant_row.thread_id,
              grant_row.memory_id, grant_row.expected_version
    INTO v_request, v_tenant, v_actor, v_action, v_resource_type, v_resource_id, v_scope,
         v_read, v_write, v_thread, v_memory, v_version;
    IF NOT FOUND OR v_resource_type IS DISTINCT FROM 'memory'
       OR NOT auth_unified_shadow.memory_claim_allowed(v_action, v_scope, v_read, v_write, v_memory, v_version)
       OR NOT EXISTS (
            SELECT 1 FROM auth_unified_shadow.authorization_request AS request_row
            WHERE request_row.grant_id = p_grant_id AND request_row.kind = 'memory'
              AND request_row.request_id IS NOT DISTINCT FROM v_request
              AND request_row.tenant_id IS NOT DISTINCT FROM v_tenant
              AND request_row.actor_id IS NOT DISTINCT FROM v_actor
              AND request_row.action IS NOT DISTINCT FROM v_action
       ) THEN
        RAISE EXCEPTION 'grant not consumable' USING ERRCODE = 'invalid_authorization_specification';
    END IF;
    INSERT INTO auth_unified_shadow.transaction_context (
        xact_id, grant_id, run_id, tenant_id, actor_id, action, resource_type, resource_id,
        scope, allow_tenant_read, allow_tenant_write, thread_id, memory_id, expected_version,
        batch_limit, consumed_at
    ) VALUES (
        v_xact, p_grant_id, NULL, v_tenant, v_actor, v_action, 'memory', v_resource_id,
        v_scope, v_read, v_write, v_thread, v_memory, v_version, NULL, pg_catalog.clock_timestamp()
    );
    RETURN QUERY SELECT p_grant_id, v_action;
END;
$consume$;

CREATE FUNCTION auth_unified_shadow.consume_run_grant(p_grant_id pg_catalog.uuid)
RETURNS TABLE (run_id pg_catalog.uuid, thread_id pg_catalog.text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $consume_run$
DECLARE
    v_xact pg_catalog.xid8 := pg_catalog.pg_current_xact_id();
    v_run pg_catalog.uuid;
    v_request pg_catalog.text;
    v_tenant pg_catalog.uuid;
    v_actor pg_catalog.uuid;
    v_action pg_catalog.text;
    v_thread pg_catalog.text;
    v_read pg_catalog.bool;
    v_write pg_catalog.bool;
BEGIN
    IF EXISTS (SELECT 1 FROM auth_unified_shadow.transaction_context WHERE xact_id = v_xact) THEN
        RAISE EXCEPTION 'transaction already bound' USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;
    DELETE FROM auth_unified_shadow.run_grant AS grant_row
    WHERE grant_row.grant_id = p_grant_id AND grant_row.expires_at > pg_catalog.clock_timestamp()
    RETURNING grant_row.request_id, grant_row.tenant_id, grant_row.actor_id, grant_row.action,
              grant_row.thread_id, grant_row.allow_tenant_read, grant_row.allow_tenant_write
    INTO v_request, v_tenant, v_actor, v_action, v_thread, v_read, v_write;
    IF NOT FOUND OR v_write IS DISTINCT FROM false
       OR NOT auth_unified_shadow.run_claim_allowed(v_action, v_thread, v_read)
       OR NOT EXISTS (
            SELECT 1 FROM auth_unified_shadow.authorization_request AS request_row
            WHERE request_row.grant_id = p_grant_id AND request_row.kind = 'run'
              AND request_row.request_id IS NOT DISTINCT FROM v_request
              AND request_row.action IS NOT DISTINCT FROM v_action
       ) THEN
        RAISE EXCEPTION 'grant not consumable' USING ERRCODE = 'invalid_authorization_specification';
    END IF;
    v_run := pg_catalog.gen_random_uuid();
    INSERT INTO auth_unified_shadow.run_authorization (
        run_id, request_id, grant_id, tenant_id, actor_id, action, thread_id,
        allow_tenant_read, issued_at, expires_at, created_xact
    ) VALUES (
        v_run, v_request, p_grant_id, v_tenant, v_actor, v_action, v_thread,
        v_read, pg_catalog.clock_timestamp(), pg_catalog.clock_timestamp() + interval '15 minutes', v_xact
    );
    UPDATE auth_unified_shadow.authorization_request
    SET run_id = v_run
    WHERE grant_id = p_grant_id AND kind = 'run';
    INSERT INTO auth_unified_shadow.transaction_context (
        xact_id, grant_id, run_id, tenant_id, actor_id, action, resource_type,
        allow_tenant_read, allow_tenant_write, thread_id, batch_limit, consumed_at
    ) VALUES (
        v_xact, p_grant_id, v_run, v_tenant, v_actor, v_action, 'knowledge',
        v_read, false, v_thread, NULL, pg_catalog.clock_timestamp()
    );
    RETURN QUERY SELECT v_run, v_thread;
END;
$consume_run$;

CREATE FUNCTION auth_unified_shadow.attach_run(p_run_id pg_catalog.uuid)
RETURNS TABLE (run_id pg_catalog.uuid, thread_id pg_catalog.text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $attach$
DECLARE
    v_xact pg_catalog.xid8 := pg_catalog.pg_current_xact_id();
    v_grant pg_catalog.uuid;
    v_tenant pg_catalog.uuid;
    v_actor pg_catalog.uuid;
    v_action pg_catalog.text;
    v_thread pg_catalog.text;
    v_read pg_catalog.bool;
BEGIN
    IF EXISTS (SELECT 1 FROM auth_unified_shadow.transaction_context WHERE xact_id = v_xact) THEN
        RAISE EXCEPTION 'transaction already bound' USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;
    SELECT run_row.grant_id, run_row.tenant_id, run_row.actor_id, run_row.action, run_row.thread_id, run_row.allow_tenant_read
    INTO v_grant, v_tenant, v_actor, v_action, v_thread, v_read
    FROM auth_unified_shadow.run_authorization AS run_row
    WHERE run_row.run_id = p_run_id AND run_row.revoked_at IS NULL
      AND run_row.expires_at > pg_catalog.clock_timestamp() AND run_row.allow_tenant_write = false;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'run not attachable' USING ERRCODE = 'invalid_authorization_specification';
    END IF;
    INSERT INTO auth_unified_shadow.transaction_context (
        xact_id, grant_id, run_id, tenant_id, actor_id, action, resource_type,
        allow_tenant_read, allow_tenant_write, thread_id, batch_limit, consumed_at
    ) VALUES (
        v_xact, v_grant, p_run_id, v_tenant, v_actor, v_action, 'knowledge',
        v_read, false, v_thread, NULL, pg_catalog.clock_timestamp()
    );
    RETURN QUERY SELECT p_run_id, v_thread;
END;
$attach$;

CREATE FUNCTION auth_unified_shadow.revoke_run(p_run_id pg_catalog.uuid)
RETURNS pg_catalog.bool
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $revoke$
BEGIN
    UPDATE auth_unified_shadow.run_authorization
    SET revoked_at = pg_catalog.clock_timestamp()
    WHERE run_id = p_run_id AND revoked_at IS NULL;
    RETURN FOUND;
END;
$revoke$;

CREATE FUNCTION auth_unified_shadow.consume_expire_grant(p_grant_id pg_catalog.uuid)
RETURNS pg_catalog.uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $consume_expire$
DECLARE
    v_xact pg_catalog.xid8 := pg_catalog.pg_current_xact_id();
    v_request pg_catalog.text;
    v_tenant pg_catalog.uuid;
    v_actor pg_catalog.uuid;
    v_batch pg_catalog.int4;
    v_write pg_catalog.bool;
BEGIN
    IF EXISTS (SELECT 1 FROM auth_unified_shadow.transaction_context WHERE xact_id = v_xact) THEN
        RAISE EXCEPTION 'transaction already bound' USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;
    DELETE FROM auth_unified_shadow.expire_grant AS grant_row
    WHERE grant_row.grant_id = p_grant_id AND grant_row.expires_at > pg_catalog.clock_timestamp()
    RETURNING grant_row.request_id, grant_row.tenant_id, grant_row.actor_id, grant_row.batch_limit, grant_row.allow_tenant_write
    INTO v_request, v_tenant, v_actor, v_batch, v_write;
    IF NOT FOUND OR v_write IS DISTINCT FROM false
       OR v_actor IS DISTINCT FROM auth_unified_shadow.maintenance_actor()
       OR NOT EXISTS (
            SELECT 1 FROM auth_unified_shadow.authorization_request AS request_row
            WHERE request_row.grant_id = p_grant_id AND request_row.kind = 'expire'
              AND request_row.batch_limit IS NOT DISTINCT FROM v_batch
              AND request_row.tenant_id IS NOT DISTINCT FROM v_tenant
       ) THEN
        RAISE EXCEPTION 'grant not consumable' USING ERRCODE = 'invalid_authorization_specification';
    END IF;
    INSERT INTO auth_unified_shadow.transaction_context (
        xact_id, grant_id, tenant_id, actor_id, action, resource_type,
        allow_tenant_read, allow_tenant_write, batch_limit, consumed_at
    ) VALUES (
        v_xact, p_grant_id, v_tenant, v_actor, 'memory_expire_due', 'memory',
        false, false, v_batch, pg_catalog.clock_timestamp()
    );
    RETURN p_grant_id;
END;
$consume_expire$;

CREATE FUNCTION auth_unified_shadow.claim_expire_slot()
RETURNS pg_catalog.void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $slot$
BEGIN
    UPDATE auth_unified_shadow.transaction_context AS ctx
    SET applied = ctx.applied + 1
    WHERE ctx.xact_id = pg_catalog.pg_current_xact_id()
      AND ctx.action = 'memory_expire_due'
      AND ctx.applied < ctx.batch_limit;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'expire batch exceeded' USING ERRCODE = 'insufficient_privilege';
    END IF;
END;
$slot$;

CREATE FUNCTION auth_unified_shadow.enforce_expire_change()
RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog
AS $enforce$
DECLARE
    v_action pg_catalog.text;
    v_actor pg_catalog.uuid;
BEGIN
    SELECT ctx.action, ctx.actor_id INTO v_action, v_actor
    FROM auth_unified_shadow.current_context() AS ctx;
    IF v_action IS DISTINCT FROM 'memory_expire_due' THEN
        RAISE EXCEPTION 'action cannot expire memory' USING ERRCODE = 'insufficient_privilege';
    END IF;
    PERFORM auth_unified_shadow.claim_expire_slot();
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
END;
$enforce$;

CREATE TRIGGER unified_expire_guard
    BEFORE UPDATE ON auth_unified_shadow.memory_item
    FOR EACH ROW EXECUTE FUNCTION auth_unified_shadow.enforce_expire_change();

CREATE FUNCTION auth_unified_shadow.audit_append_only()
RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog
AS $audit$
BEGIN
    RAISE EXCEPTION 'memory audit is append-only' USING ERRCODE = 'insufficient_privilege';
END;
$audit$;

CREATE TRIGGER unified_audit_guard
    BEFORE UPDATE OR DELETE ON auth_unified_shadow.memory_audit
    FOR EACH ROW EXECUTE FUNCTION auth_unified_shadow.audit_append_only();

ALTER FUNCTION auth_unified_shadow.maintenance_actor() OWNER TO agent_auth_shadow_unified_owner;
ALTER FUNCTION auth_unified_shadow.memory_claim_allowed(pg_catalog.text, pg_catalog.text, pg_catalog.bool, pg_catalog.bool, pg_catalog.uuid, pg_catalog.int4) OWNER TO agent_auth_shadow_unified_owner;
ALTER FUNCTION auth_unified_shadow.run_claim_allowed(pg_catalog.text, pg_catalog.text, pg_catalog.bool) OWNER TO agent_auth_shadow_unified_owner;
ALTER FUNCTION auth_unified_shadow.current_context() OWNER TO agent_auth_shadow_unified_owner;
ALTER FUNCTION auth_unified_shadow.issue_memory_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.text, pg_catalog.text, pg_catalog.uuid, pg_catalog.text, pg_catalog.bool, pg_catalog.bool, pg_catalog.text, pg_catalog.uuid, pg_catalog.int4, pg_catalog.timestamptz) OWNER TO agent_auth_shadow_unified_owner;
ALTER FUNCTION auth_unified_shadow.issue_run_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.text, pg_catalog.text, pg_catalog.bool, pg_catalog.timestamptz) OWNER TO agent_auth_shadow_unified_owner;
ALTER FUNCTION auth_unified_shadow.issue_expire_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.int4, pg_catalog.timestamptz) OWNER TO agent_auth_shadow_unified_owner;
ALTER FUNCTION auth_unified_shadow.consume_grant(pg_catalog.uuid) OWNER TO agent_auth_shadow_unified_owner;
ALTER FUNCTION auth_unified_shadow.consume_run_grant(pg_catalog.uuid) OWNER TO agent_auth_shadow_unified_owner;
ALTER FUNCTION auth_unified_shadow.attach_run(pg_catalog.uuid) OWNER TO agent_auth_shadow_unified_owner;
ALTER FUNCTION auth_unified_shadow.revoke_run(pg_catalog.uuid) OWNER TO agent_auth_shadow_unified_owner;
ALTER FUNCTION auth_unified_shadow.consume_expire_grant(pg_catalog.uuid) OWNER TO agent_auth_shadow_unified_owner;
ALTER FUNCTION auth_unified_shadow.claim_expire_slot() OWNER TO agent_auth_shadow_unified_owner;
ALTER FUNCTION auth_unified_shadow.enforce_expire_change() OWNER TO agent_auth_shadow_unified_owner;
ALTER FUNCTION auth_unified_shadow.audit_append_only() OWNER TO agent_auth_shadow_unified_owner;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA auth_unified_shadow FROM PUBLIC;
GRANT EXECUTE ON FUNCTION auth_unified_shadow.issue_memory_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.text, pg_catalog.text, pg_catalog.uuid, pg_catalog.text, pg_catalog.bool, pg_catalog.bool, pg_catalog.text, pg_catalog.uuid, pg_catalog.int4, pg_catalog.timestamptz) TO agent_auth_shadow_authorizer;
GRANT EXECUTE ON FUNCTION auth_unified_shadow.issue_run_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.text, pg_catalog.text, pg_catalog.bool, pg_catalog.timestamptz) TO agent_auth_shadow_authorizer;
GRANT EXECUTE ON FUNCTION auth_unified_shadow.issue_expire_grant(pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.int4, pg_catalog.timestamptz) TO agent_auth_shadow_authorizer;
GRANT EXECUTE ON FUNCTION auth_unified_shadow.revoke_run(pg_catalog.uuid) TO agent_auth_shadow_authorizer;
GRANT EXECUTE ON FUNCTION auth_unified_shadow.consume_grant(pg_catalog.uuid) TO agent_auth_shadow_app;
GRANT EXECUTE ON FUNCTION auth_unified_shadow.consume_run_grant(pg_catalog.uuid) TO agent_auth_shadow_app;
GRANT EXECUTE ON FUNCTION auth_unified_shadow.attach_run(pg_catalog.uuid) TO agent_auth_shadow_app;
GRANT EXECUTE ON FUNCTION auth_unified_shadow.consume_expire_grant(pg_catalog.uuid) TO agent_auth_shadow_app;
GRANT EXECUTE ON FUNCTION auth_unified_shadow.current_context() TO agent_auth_shadow_app;
GRANT EXECUTE ON FUNCTION auth_unified_shadow.claim_expire_slot() TO agent_auth_shadow_app;
GRANT EXECUTE ON FUNCTION auth_unified_shadow.maintenance_actor() TO agent_auth_shadow_authorizer, agent_auth_shadow_app;

ALTER TABLE auth_unified_shadow.memory_item ENABLE ROW LEVEL SECURITY;
ALTER TABLE auth_unified_shadow.memory_item FORCE ROW LEVEL SECURITY;
ALTER TABLE auth_unified_shadow.memory_audit ENABLE ROW LEVEL SECURITY;
ALTER TABLE auth_unified_shadow.memory_audit FORCE ROW LEVEL SECURITY;

CREATE POLICY unified_has_context ON auth_unified_shadow.memory_item
AS PERMISSIVE FOR ALL
USING ((SELECT ctx.xact_id FROM auth_unified_shadow.current_context() AS ctx) = pg_catalog.pg_current_xact_id())
WITH CHECK ((SELECT ctx.xact_id FROM auth_unified_shadow.current_context() AS ctx) = pg_catalog.pg_current_xact_id());

CREATE POLICY unified_same_tenant ON auth_unified_shadow.memory_item
AS RESTRICTIVE FOR ALL
USING (tenant_id = (SELECT ctx.tenant_id FROM auth_unified_shadow.current_context() AS ctx))
WITH CHECK (tenant_id = (SELECT ctx.tenant_id FROM auth_unified_shadow.current_context() AS ctx));

CREATE POLICY unified_memory_resource ON auth_unified_shadow.memory_item
AS RESTRICTIVE FOR ALL
USING ((SELECT ctx.resource_type FROM auth_unified_shadow.current_context() AS ctx) = 'memory')
WITH CHECK ((SELECT ctx.resource_type FROM auth_unified_shadow.current_context() AS ctx) = 'memory');

CREATE POLICY unified_list_scope ON auth_unified_shadow.memory_item
AS RESTRICTIVE FOR SELECT
USING (
    (
        (SELECT ctx.action FROM auth_unified_shadow.current_context() AS ctx) = 'memory_list_user'
        AND scope = 'user'
        AND user_id = (SELECT ctx.actor_id FROM auth_unified_shadow.current_context() AS ctx)
        AND NOT (SELECT ctx.allow_tenant_write FROM auth_unified_shadow.current_context() AS ctx)
    )
    OR (SELECT ctx.action FROM auth_unified_shadow.current_context() AS ctx) = 'memory_expire_due'
);

CREATE POLICY unified_update_only_expire ON auth_unified_shadow.memory_item
AS RESTRICTIVE FOR UPDATE
USING ((SELECT ctx.action FROM auth_unified_shadow.current_context() AS ctx) = 'memory_expire_due')
WITH CHECK (
    (SELECT ctx.action FROM auth_unified_shadow.current_context() AS ctx) = 'memory_expire_due'
    AND status = 'expired'
);

CREATE POLICY unified_audit_context ON auth_unified_shadow.memory_audit
AS PERMISSIVE FOR ALL
USING ((SELECT ctx.xact_id FROM auth_unified_shadow.current_context() AS ctx) = pg_catalog.pg_current_xact_id())
WITH CHECK ((SELECT ctx.xact_id FROM auth_unified_shadow.current_context() AS ctx) = pg_catalog.pg_current_xact_id());

CREATE POLICY unified_audit_actor ON auth_unified_shadow.memory_audit
AS RESTRICTIVE FOR ALL
USING (
    tenant_id = (SELECT ctx.tenant_id FROM auth_unified_shadow.current_context() AS ctx)
    AND actor_id = (SELECT ctx.actor_id FROM auth_unified_shadow.current_context() AS ctx)
)
WITH CHECK (
    tenant_id = (SELECT ctx.tenant_id FROM auth_unified_shadow.current_context() AS ctx)
    AND actor_id = (SELECT ctx.actor_id FROM auth_unified_shadow.current_context() AS ctx)
    AND action = 'expire'
    AND actor_id = auth_unified_shadow.maintenance_actor()
);
