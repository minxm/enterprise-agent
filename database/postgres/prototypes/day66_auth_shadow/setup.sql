-- Day66 shadow of the formal auth schema.
-- This is not a migration and is not schema auth.
-- It does not reference agent or business tables.

CREATE SCHEMA auth_shadow AUTHORIZATION agent_auth_shadow_owner;
REVOKE ALL ON SCHEMA auth_shadow FROM PUBLIC;
GRANT USAGE ON SCHEMA auth_shadow TO
    agent_auth_shadow_grant_owner,
    agent_auth_shadow_context_owner,
    agent_auth_shadow_run_owner,
    agent_auth_shadow_data_owner,
    agent_auth_shadow_authorizer,
    agent_auth_shadow_app;

CREATE TABLE auth_shadow.authorization_request (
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
    run_id pg_catalog.uuid,
    created_at pg_catalog.timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
    CONSTRAINT authorization_request_kind CHECK (kind IN ('memory', 'run'))
);

CREATE TABLE auth_shadow.authorization_grant (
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
    created_at pg_catalog.timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp()
);

CREATE INDEX authorization_grant_expires_idx
    ON auth_shadow.authorization_grant (expires_at);

CREATE TABLE auth_shadow.run_grant (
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
    CONSTRAINT run_grant_thread CHECK (length(thread_id) > 0),
    CONSTRAINT run_grant_no_write CHECK (allow_tenant_write = false)
);

CREATE INDEX run_grant_expires_idx ON auth_shadow.run_grant (expires_at);

CREATE TABLE auth_shadow.run_authorization (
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
    CONSTRAINT run_authorization_thread CHECK (length(thread_id) > 0),
    CONSTRAINT run_authorization_no_write CHECK (allow_tenant_write = false)
);

CREATE INDEX run_authorization_expires_idx
    ON auth_shadow.run_authorization (expires_at);
CREATE INDEX run_authorization_thread_idx
    ON auth_shadow.run_authorization (tenant_id, thread_id);

CREATE TABLE auth_shadow.transaction_context (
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
    consumed_at pg_catalog.timestamptz NOT NULL,
    CONSTRAINT transaction_context_run_fk
        FOREIGN KEY (run_id) REFERENCES auth_shadow.run_authorization (run_id)
        ON DELETE RESTRICT
);

CREATE INDEX transaction_context_run_idx
    ON auth_shadow.transaction_context (run_id);

CREATE TABLE auth_shadow.memory_record (
    id pg_catalog.uuid PRIMARY KEY,
    tenant_id pg_catalog.uuid NOT NULL,
    owner_id pg_catalog.uuid,
    scope pg_catalog.text NOT NULL,
    content pg_catalog.text NOT NULL,
    version pg_catalog.int4 NOT NULL,
    status pg_catalog.text NOT NULL DEFAULT 'active',
    thread_id pg_catalog.text,
    CONSTRAINT memory_record_scope CHECK (scope IN ('user', 'tenant')),
    CONSTRAINT memory_record_owner CHECK (
        (scope = 'user' AND owner_id IS NOT NULL)
        OR (scope = 'tenant' AND owner_id IS NULL)
    ),
    CONSTRAINT memory_record_version CHECK (version >= 1)
);

CREATE TABLE auth_shadow.knowledge_record (
    id pg_catalog.uuid PRIMARY KEY,
    tenant_id pg_catalog.uuid NOT NULL,
    owner_id pg_catalog.uuid NOT NULL,
    thread_id pg_catalog.text NOT NULL,
    content pg_catalog.text NOT NULL,
    CONSTRAINT knowledge_record_thread CHECK (length(thread_id) > 0)
);

ALTER TABLE auth_shadow.authorization_request OWNER TO agent_auth_shadow_grant_owner;
ALTER TABLE auth_shadow.authorization_grant OWNER TO agent_auth_shadow_grant_owner;
ALTER TABLE auth_shadow.run_grant OWNER TO agent_auth_shadow_grant_owner;
ALTER TABLE auth_shadow.run_authorization OWNER TO agent_auth_shadow_run_owner;
ALTER TABLE auth_shadow.transaction_context OWNER TO agent_auth_shadow_context_owner;
ALTER TABLE auth_shadow.memory_record OWNER TO agent_auth_shadow_data_owner;
ALTER TABLE auth_shadow.knowledge_record OWNER TO agent_auth_shadow_data_owner;

REVOKE ALL ON TABLE auth_shadow.authorization_request FROM PUBLIC;
REVOKE ALL ON TABLE auth_shadow.authorization_grant FROM PUBLIC;
REVOKE ALL ON TABLE auth_shadow.run_grant FROM PUBLIC;
REVOKE ALL ON TABLE auth_shadow.run_authorization FROM PUBLIC;
REVOKE ALL ON TABLE auth_shadow.transaction_context FROM PUBLIC;
REVOKE ALL ON TABLE auth_shadow.memory_record FROM PUBLIC;
REVOKE ALL ON TABLE auth_shadow.knowledge_record FROM PUBLIC;

GRANT INSERT ON TABLE auth_shadow.authorization_grant TO agent_auth_shadow_authorizer;
GRANT INSERT ON TABLE auth_shadow.run_grant TO agent_auth_shadow_authorizer;
GRANT SELECT, DELETE ON TABLE auth_shadow.authorization_grant TO agent_auth_shadow_context_owner;
GRANT SELECT, DELETE ON TABLE auth_shadow.run_grant TO agent_auth_shadow_run_owner;
GRANT SELECT ON TABLE auth_shadow.authorization_request TO agent_auth_shadow_context_owner;
GRANT SELECT ON TABLE auth_shadow.authorization_request TO agent_auth_shadow_run_owner;
GRANT SELECT ON TABLE auth_shadow.run_authorization TO agent_auth_shadow_context_owner;
GRANT REFERENCES ON TABLE auth_shadow.run_authorization TO agent_auth_shadow_context_owner;
GRANT UPDATE (run_id) ON TABLE auth_shadow.authorization_request TO agent_auth_shadow_run_owner;
GRANT SELECT, INSERT ON TABLE auth_shadow.transaction_context TO agent_auth_shadow_run_owner;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE auth_shadow.memory_record TO agent_auth_shadow_app;
GRANT SELECT ON TABLE auth_shadow.knowledge_record TO agent_auth_shadow_app;

CREATE FUNCTION auth_shadow.memory_claim_allowed(
    p_action pg_catalog.text,
    p_scope pg_catalog.text,
    p_read pg_catalog.bool,
    p_write pg_catalog.bool,
    p_memory pg_catalog.uuid,
    p_version pg_catalog.int4
) RETURNS pg_catalog.bool
LANGUAGE sql
IMMUTABLE
SET search_path = pg_catalog
AS $allowed$
    SELECT CASE p_action
        WHEN 'memory_create_user' THEN
            p_scope = 'user' AND NOT p_read AND NOT p_write
            AND p_memory IS NULL AND p_version IS NULL
        WHEN 'memory_create_tenant' THEN
            p_scope = 'tenant' AND p_write
            AND p_memory IS NULL AND p_version IS NULL
        WHEN 'memory_list_user' THEN
            p_scope = 'user' AND NOT p_read AND NOT p_write
            AND p_memory IS NULL AND p_version IS NULL
        WHEN 'memory_list_tenant' THEN
            p_scope = 'tenant' AND p_read AND NOT p_write
            AND p_memory IS NULL AND p_version IS NULL
        WHEN 'memory_list_visible' THEN
            p_scope IS NULL AND p_read AND NOT p_write
            AND p_memory IS NULL AND p_version IS NULL
        WHEN 'memory_get' THEN
            p_scope IS NULL AND NOT p_write
            AND p_memory IS NOT NULL AND p_version IS NULL
        WHEN 'memory_update' THEN
            p_scope IS NULL AND p_memory IS NOT NULL
            AND p_version IS NOT NULL AND p_version >= 1
        WHEN 'memory_archive' THEN
            p_scope IS NULL AND p_memory IS NOT NULL
            AND p_version IS NOT NULL AND p_version >= 1
        WHEN 'memory_delete' THEN
            p_scope IS NULL AND p_memory IS NOT NULL
            AND p_version IS NOT NULL AND p_version >= 1
        ELSE false
    END
$allowed$;

CREATE FUNCTION auth_shadow.run_claim_allowed(
    p_action pg_catalog.text,
    p_thread pg_catalog.text,
    p_read pg_catalog.bool
) RETURNS pg_catalog.bool
LANGUAGE sql
IMMUTABLE
SET search_path = pg_catalog
AS $runok$
    SELECT p_action IN ('knowledge_qa_stream', 'knowledge_qa_history')
        AND p_thread IS NOT NULL
        AND length(p_thread) > 0
        AND p_read IS NOT NULL
$runok$;

ALTER FUNCTION auth_shadow.memory_claim_allowed(pg_catalog.text, pg_catalog.text, pg_catalog.bool, pg_catalog.bool, pg_catalog.uuid, pg_catalog.int4)
    OWNER TO agent_auth_shadow_grant_owner;
ALTER FUNCTION auth_shadow.run_claim_allowed(pg_catalog.text, pg_catalog.text, pg_catalog.bool)
    OWNER TO agent_auth_shadow_grant_owner;
REVOKE ALL ON FUNCTION auth_shadow.memory_claim_allowed(pg_catalog.text, pg_catalog.text, pg_catalog.bool, pg_catalog.bool, pg_catalog.uuid, pg_catalog.int4) FROM PUBLIC;
REVOKE ALL ON FUNCTION auth_shadow.run_claim_allowed(pg_catalog.text, pg_catalog.text, pg_catalog.bool) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION auth_shadow.memory_claim_allowed(pg_catalog.text, pg_catalog.text, pg_catalog.bool, pg_catalog.bool, pg_catalog.uuid, pg_catalog.int4)
    TO agent_auth_shadow_context_owner;
GRANT EXECUTE ON FUNCTION auth_shadow.run_claim_allowed(pg_catalog.text, pg_catalog.text, pg_catalog.bool)
    TO agent_auth_shadow_run_owner;

CREATE FUNCTION auth_shadow.current_context()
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
    expected_version pg_catalog.int4
)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog
AS $ctx$
    SELECT
        ctx.xact_id,
        ctx.grant_id,
        ctx.run_id,
        ctx.tenant_id,
        ctx.actor_id,
        ctx.action,
        ctx.resource_type,
        ctx.resource_id,
        ctx.scope,
        ctx.allow_tenant_read,
        ctx.allow_tenant_write,
        ctx.thread_id,
        ctx.memory_id,
        ctx.expected_version
    FROM auth_shadow.transaction_context AS ctx
    LEFT JOIN auth_shadow.run_authorization AS run
        ON run.run_id = ctx.run_id
    WHERE ctx.xact_id = pg_catalog.pg_current_xact_id()
      AND (
          ctx.run_id IS NULL
          OR (
              run.run_id IS NOT NULL
              AND run.revoked_at IS NULL
              AND run.expires_at > pg_catalog.clock_timestamp()
              AND run.allow_tenant_write = false
              AND run.thread_id = ctx.thread_id
              AND run.tenant_id = ctx.tenant_id
              AND run.actor_id = ctx.actor_id
          )
      )
$ctx$;

CREATE FUNCTION auth_shadow.consume_grant(p_grant_id pg_catalog.uuid)
RETURNS TABLE (
    grant_id pg_catalog.uuid,
    action pg_catalog.text
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $consume$
DECLARE
    v_xact pg_catalog.xid8;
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
    IF p_grant_id IS NULL THEN
        RAISE EXCEPTION 'grant_id required' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    v_xact := pg_catalog.pg_current_xact_id();
    IF EXISTS (
        SELECT 1 FROM auth_shadow.transaction_context AS ctx WHERE ctx.xact_id = v_xact
    ) THEN
        RAISE EXCEPTION 'transaction already bound' USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;

    DELETE FROM auth_shadow.authorization_grant AS grant_row
    WHERE grant_row.grant_id = p_grant_id
      AND grant_row.expires_at > pg_catalog.clock_timestamp()
    RETURNING
        grant_row.request_id, grant_row.tenant_id, grant_row.actor_id, grant_row.action,
        grant_row.resource_type, grant_row.resource_id, grant_row.scope,
        grant_row.allow_tenant_read, grant_row.allow_tenant_write, grant_row.thread_id,
        grant_row.memory_id, grant_row.expected_version
    INTO
        v_request, v_tenant, v_actor, v_action, v_resource_type, v_resource_id, v_scope,
        v_read, v_write, v_thread, v_memory, v_version;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'grant not consumable' USING ERRCODE = 'invalid_authorization_specification';
    END IF;
    IF v_resource_type IS DISTINCT FROM 'memory'
       OR NOT auth_shadow.memory_claim_allowed(v_action, v_scope, v_read, v_write, v_memory, v_version)
       OR NOT EXISTS (
            SELECT 1
            FROM auth_shadow.authorization_request AS request_row
            WHERE request_row.grant_id = p_grant_id
              AND request_row.kind = 'memory'
              AND request_row.request_id IS NOT DISTINCT FROM v_request
              AND request_row.tenant_id IS NOT DISTINCT FROM v_tenant
              AND request_row.actor_id IS NOT DISTINCT FROM v_actor
              AND request_row.action IS NOT DISTINCT FROM v_action
              AND request_row.resource_type IS NOT DISTINCT FROM v_resource_type
              AND request_row.resource_id IS NOT DISTINCT FROM v_resource_id
              AND request_row.scope IS NOT DISTINCT FROM v_scope
              AND request_row.allow_tenant_read IS NOT DISTINCT FROM v_read
              AND request_row.allow_tenant_write IS NOT DISTINCT FROM v_write
              AND request_row.thread_id IS NOT DISTINCT FROM v_thread
              AND request_row.memory_id IS NOT DISTINCT FROM v_memory
              AND request_row.expected_version IS NOT DISTINCT FROM v_version
       ) THEN
        RAISE EXCEPTION 'grant not consumable' USING ERRCODE = 'invalid_authorization_specification';
    END IF;

    INSERT INTO auth_shadow.transaction_context (
        xact_id, grant_id, run_id, tenant_id, actor_id, action, resource_type, resource_id,
        scope, allow_tenant_read, allow_tenant_write, thread_id, memory_id, expected_version, consumed_at
    ) VALUES (
        v_xact, p_grant_id, NULL, v_tenant, v_actor, v_action, v_resource_type, v_resource_id,
        v_scope, v_read, v_write, v_thread, v_memory, v_version, pg_catalog.clock_timestamp()
    );
    RETURN QUERY SELECT p_grant_id, v_action;
END;
$consume$;

CREATE FUNCTION auth_shadow.issue_memory_grant(
    p_grant_id pg_catalog.uuid,
    p_request_id pg_catalog.text,
    p_tenant_id pg_catalog.uuid,
    p_actor_id pg_catalog.uuid,
    p_action pg_catalog.text,
    p_resource_type pg_catalog.text,
    p_resource_id pg_catalog.uuid,
    p_scope pg_catalog.text,
    p_allow_tenant_read pg_catalog.bool,
    p_allow_tenant_write pg_catalog.bool,
    p_thread_id pg_catalog.text,
    p_memory_id pg_catalog.uuid,
    p_expected_version pg_catalog.int4,
    p_expires_at pg_catalog.timestamptz
) RETURNS TABLE (
    grant_id pg_catalog.uuid,
    outcome pg_catalog.text
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $issue$
DECLARE
    v_existing auth_shadow.authorization_request%ROWTYPE;
BEGIN
    IF p_grant_id IS NULL OR p_request_id IS NULL OR length(p_request_id) < 1 OR length(p_request_id) > 128
       OR p_tenant_id IS NULL OR p_actor_id IS NULL OR p_resource_type IS DISTINCT FROM 'memory'
       OR p_expires_at IS NULL
       OR p_expires_at <= pg_catalog.clock_timestamp()
       OR p_expires_at > pg_catalog.clock_timestamp() + interval '3 minutes'
       OR NOT auth_shadow.memory_claim_allowed(
            p_action, p_scope, p_allow_tenant_read, p_allow_tenant_write, p_memory_id, p_expected_version
       ) THEN
        RAISE EXCEPTION 'memory grant rejected' USING ERRCODE = 'invalid_parameter_value';
    END IF;

    SELECT * INTO v_existing
    FROM auth_shadow.authorization_request AS request_row
    WHERE request_row.request_id = p_request_id;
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
           OR v_existing.expected_version IS DISTINCT FROM p_expected_version THEN
            RAISE EXCEPTION 'request claims differ' USING ERRCODE = 'unique_violation';
        END IF;
        IF EXISTS (
            SELECT 1 FROM auth_shadow.authorization_grant AS grant_row
            WHERE grant_row.grant_id = v_existing.grant_id
        ) THEN
            RETURN QUERY SELECT v_existing.grant_id, 'reused'::pg_catalog.text;
        ELSE
            RETURN QUERY SELECT v_existing.grant_id, 'consumed'::pg_catalog.text;
        END IF;
        RETURN;
    END IF;

    BEGIN
        INSERT INTO auth_shadow.authorization_request (
            request_id, kind, grant_id, tenant_id, actor_id, action, resource_type, resource_id,
            scope, allow_tenant_read, allow_tenant_write, thread_id, memory_id, expected_version
        ) VALUES (
            p_request_id, 'memory', p_grant_id, p_tenant_id, p_actor_id, p_action, p_resource_type,
            p_resource_id, p_scope, p_allow_tenant_read, p_allow_tenant_write, p_thread_id,
            p_memory_id, p_expected_version
        );
        INSERT INTO auth_shadow.authorization_grant (
            grant_id, request_id, tenant_id, actor_id, action, resource_type, resource_id, scope,
            allow_tenant_read, allow_tenant_write, thread_id, memory_id, expected_version, expires_at
        ) VALUES (
            p_grant_id, p_request_id, p_tenant_id, p_actor_id, p_action, p_resource_type, p_resource_id,
            p_scope, p_allow_tenant_read, p_allow_tenant_write, p_thread_id, p_memory_id,
            p_expected_version, p_expires_at
        );
    EXCEPTION WHEN unique_violation THEN
        SELECT * INTO v_existing
        FROM auth_shadow.authorization_request AS request_row
        WHERE request_row.request_id = p_request_id;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'grant id already used' USING ERRCODE = 'unique_violation';
        END IF;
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
           OR v_existing.expected_version IS DISTINCT FROM p_expected_version THEN
            RAISE EXCEPTION 'request claims differ' USING ERRCODE = 'unique_violation';
        END IF;
        IF EXISTS (
            SELECT 1 FROM auth_shadow.authorization_grant AS grant_row
            WHERE grant_row.grant_id = v_existing.grant_id
        ) THEN
            RETURN QUERY SELECT v_existing.grant_id, 'reused'::pg_catalog.text;
        ELSE
            RETURN QUERY SELECT v_existing.grant_id, 'consumed'::pg_catalog.text;
        END IF;
        RETURN;
    END;
    RETURN QUERY SELECT p_grant_id, 'issued'::pg_catalog.text;
END;
$issue$;

CREATE FUNCTION auth_shadow.issue_run_grant(
    p_grant_id pg_catalog.uuid,
    p_request_id pg_catalog.text,
    p_tenant_id pg_catalog.uuid,
    p_actor_id pg_catalog.uuid,
    p_action pg_catalog.text,
    p_thread_id pg_catalog.text,
    p_allow_tenant_read pg_catalog.bool,
    p_expires_at pg_catalog.timestamptz
) RETURNS TABLE (
    grant_id pg_catalog.uuid,
    outcome pg_catalog.text
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $issue_run$
DECLARE
    v_existing auth_shadow.authorization_request%ROWTYPE;
BEGIN
    IF p_grant_id IS NULL OR p_request_id IS NULL OR length(p_request_id) < 1 OR length(p_request_id) > 128
       OR p_tenant_id IS NULL OR p_actor_id IS NULL
       OR p_expires_at IS NULL
       OR p_expires_at <= pg_catalog.clock_timestamp()
       OR p_expires_at > pg_catalog.clock_timestamp() + interval '3 minutes'
       OR NOT auth_shadow.run_claim_allowed(p_action, p_thread_id, p_allow_tenant_read) THEN
        RAISE EXCEPTION 'run grant rejected' USING ERRCODE = 'invalid_parameter_value';
    END IF;

    SELECT * INTO v_existing
    FROM auth_shadow.authorization_request AS request_row
    WHERE request_row.request_id = p_request_id;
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
        IF EXISTS (
            SELECT 1 FROM auth_shadow.run_grant AS grant_row WHERE grant_row.grant_id = v_existing.grant_id
        ) THEN
            RETURN QUERY SELECT v_existing.grant_id, 'reused'::pg_catalog.text;
        ELSE
            RETURN QUERY SELECT v_existing.grant_id, 'consumed'::pg_catalog.text;
        END IF;
        RETURN;
    END IF;

    BEGIN
        INSERT INTO auth_shadow.authorization_request (
            request_id, kind, grant_id, tenant_id, actor_id, action, resource_type, resource_id,
            scope, allow_tenant_read, allow_tenant_write, thread_id, memory_id, expected_version
        ) VALUES (
            p_request_id, 'run', p_grant_id, p_tenant_id, p_actor_id, p_action, 'knowledge',
            NULL, NULL, p_allow_tenant_read, false, p_thread_id, NULL, NULL
        );
        INSERT INTO auth_shadow.run_grant (
            grant_id, request_id, tenant_id, actor_id, action, thread_id, allow_tenant_read, expires_at
        ) VALUES (
            p_grant_id, p_request_id, p_tenant_id, p_actor_id, p_action, p_thread_id,
            p_allow_tenant_read, p_expires_at
        );
    EXCEPTION WHEN unique_violation THEN
        SELECT * INTO v_existing
        FROM auth_shadow.authorization_request AS request_row
        WHERE request_row.request_id = p_request_id;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'grant id already used' USING ERRCODE = 'unique_violation';
        END IF;
        IF v_existing.kind IS DISTINCT FROM 'run'
           OR v_existing.tenant_id IS DISTINCT FROM p_tenant_id
           OR v_existing.actor_id IS DISTINCT FROM p_actor_id
           OR v_existing.action IS DISTINCT FROM p_action
           OR v_existing.thread_id IS DISTINCT FROM p_thread_id
           OR v_existing.allow_tenant_read IS DISTINCT FROM p_allow_tenant_read
           OR v_existing.allow_tenant_write IS DISTINCT FROM false THEN
            RAISE EXCEPTION 'request claims differ' USING ERRCODE = 'unique_violation';
        END IF;
        IF EXISTS (
            SELECT 1 FROM auth_shadow.run_grant AS grant_row WHERE grant_row.grant_id = v_existing.grant_id
        ) THEN
            RETURN QUERY SELECT v_existing.grant_id, 'reused'::pg_catalog.text;
        ELSE
            RETURN QUERY SELECT v_existing.grant_id, 'consumed'::pg_catalog.text;
        END IF;
        RETURN;
    END;
    RETURN QUERY SELECT p_grant_id, 'issued'::pg_catalog.text;
END;
$issue_run$;

CREATE FUNCTION auth_shadow.consume_run_grant(p_grant_id pg_catalog.uuid)
RETURNS TABLE (
    run_id pg_catalog.uuid,
    thread_id pg_catalog.text
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $consume_run$
DECLARE
    v_xact pg_catalog.xid8;
    v_run pg_catalog.uuid;
    v_request pg_catalog.text;
    v_tenant pg_catalog.uuid;
    v_actor pg_catalog.uuid;
    v_action pg_catalog.text;
    v_thread pg_catalog.text;
    v_read pg_catalog.bool;
    v_write pg_catalog.bool;
BEGIN
    IF p_grant_id IS NULL THEN
        RAISE EXCEPTION 'grant_id required' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    v_xact := pg_catalog.pg_current_xact_id();
    IF EXISTS (
        SELECT 1 FROM auth_shadow.transaction_context AS ctx WHERE ctx.xact_id = v_xact
    ) OR EXISTS (
        SELECT 1 FROM auth_shadow.run_authorization AS run_row WHERE run_row.created_xact = v_xact
    ) THEN
        RAISE EXCEPTION 'transaction already bound' USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;

    DELETE FROM auth_shadow.run_grant AS grant_row
    WHERE grant_row.grant_id = p_grant_id
      AND grant_row.expires_at > pg_catalog.clock_timestamp()
    RETURNING
        grant_row.request_id, grant_row.tenant_id, grant_row.actor_id, grant_row.action,
        grant_row.thread_id, grant_row.allow_tenant_read, grant_row.allow_tenant_write
    INTO v_request, v_tenant, v_actor, v_action, v_thread, v_read, v_write;

    IF NOT FOUND OR v_write IS DISTINCT FROM false
       OR NOT auth_shadow.run_claim_allowed(v_action, v_thread, v_read)
       OR NOT EXISTS (
            SELECT 1
            FROM auth_shadow.authorization_request AS request_row
            WHERE request_row.grant_id = p_grant_id
              AND request_row.kind = 'run'
              AND request_row.request_id IS NOT DISTINCT FROM v_request
              AND request_row.tenant_id IS NOT DISTINCT FROM v_tenant
              AND request_row.actor_id IS NOT DISTINCT FROM v_actor
              AND request_row.action IS NOT DISTINCT FROM v_action
              AND request_row.thread_id IS NOT DISTINCT FROM v_thread
              AND request_row.allow_tenant_read IS NOT DISTINCT FROM v_read
              AND request_row.allow_tenant_write = false
       ) THEN
        RAISE EXCEPTION 'grant not consumable' USING ERRCODE = 'invalid_authorization_specification';
    END IF;

    v_run := pg_catalog.gen_random_uuid();
    INSERT INTO auth_shadow.run_authorization (
        run_id, request_id, grant_id, tenant_id, actor_id, action, thread_id,
        allow_tenant_read, issued_at, expires_at, created_xact
    ) VALUES (
        v_run, v_request, p_grant_id, v_tenant, v_actor, v_action, v_thread,
        v_read, pg_catalog.clock_timestamp(),
        pg_catalog.clock_timestamp() + interval '15 minutes', v_xact
    );
    UPDATE auth_shadow.authorization_request AS request_row
    SET run_id = v_run
    WHERE request_row.grant_id = p_grant_id
      AND request_row.kind = 'run';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'grant not consumable' USING ERRCODE = 'invalid_authorization_specification';
    END IF;

    INSERT INTO auth_shadow.transaction_context (
        xact_id, grant_id, run_id, tenant_id, actor_id, action, resource_type, resource_id,
        scope, allow_tenant_read, allow_tenant_write, thread_id, memory_id, expected_version, consumed_at
    ) VALUES (
        v_xact, p_grant_id, v_run, v_tenant, v_actor, v_action, 'knowledge', NULL,
        NULL, v_read, false, v_thread, NULL, NULL, pg_catalog.clock_timestamp()
    );
    RETURN QUERY SELECT v_run, v_thread;
END;
$consume_run$;

CREATE FUNCTION auth_shadow.attach_run(p_run_id pg_catalog.uuid)
RETURNS TABLE (
    run_id pg_catalog.uuid,
    thread_id pg_catalog.text
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $attach$
DECLARE
    v_xact pg_catalog.xid8;
    v_bound pg_catalog.uuid;
    v_tenant pg_catalog.uuid;
    v_actor pg_catalog.uuid;
    v_action pg_catalog.text;
    v_thread pg_catalog.text;
    v_read pg_catalog.bool;
    v_grant pg_catalog.uuid;
BEGIN
    IF p_run_id IS NULL THEN
        RAISE EXCEPTION 'run_id required' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    v_xact := pg_catalog.pg_current_xact_id();
    SELECT ctx.run_id INTO v_bound
    FROM auth_shadow.transaction_context AS ctx
    WHERE ctx.xact_id = v_xact;
    IF FOUND THEN
        IF v_bound IS DISTINCT FROM p_run_id THEN
            RAISE EXCEPTION 'transaction already bound' USING ERRCODE = 'object_not_in_prerequisite_state';
        END IF;
        SELECT ctx.thread_id INTO v_thread
        FROM auth_shadow.transaction_context AS ctx
        WHERE ctx.xact_id = v_xact;
        RETURN QUERY SELECT p_run_id, v_thread;
        RETURN;
    END IF;

    SELECT
        run_row.grant_id, run_row.tenant_id, run_row.actor_id, run_row.action,
        run_row.thread_id, run_row.allow_tenant_read
    INTO v_grant, v_tenant, v_actor, v_action, v_thread, v_read
    FROM auth_shadow.run_authorization AS run_row
    WHERE run_row.run_id = p_run_id
      AND run_row.revoked_at IS NULL
      AND run_row.expires_at > pg_catalog.clock_timestamp()
      AND run_row.allow_tenant_write = false
      AND length(run_row.thread_id) > 0;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'run not attachable' USING ERRCODE = 'invalid_authorization_specification';
    END IF;

    INSERT INTO auth_shadow.transaction_context (
        xact_id, grant_id, run_id, tenant_id, actor_id, action, resource_type, resource_id,
        scope, allow_tenant_read, allow_tenant_write, thread_id, memory_id, expected_version, consumed_at
    ) VALUES (
        v_xact, v_grant, p_run_id, v_tenant, v_actor, v_action, 'knowledge', NULL,
        NULL, v_read, false, v_thread, NULL, NULL, pg_catalog.clock_timestamp()
    );
    RETURN QUERY SELECT p_run_id, v_thread;
END;
$attach$;

CREATE FUNCTION auth_shadow.revoke_run(p_run_id pg_catalog.uuid)
RETURNS pg_catalog.bool
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $revoke$
DECLARE
    v_found pg_catalog.uuid;
BEGIN
    IF p_run_id IS NULL THEN
        RAISE EXCEPTION 'run_id required' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    -- Update only a non-key column. That lock is compatible with the KEY SHARE
    -- held by an open transaction that inserted a context row.
    UPDATE auth_shadow.run_authorization AS run_row
    SET revoked_at = pg_catalog.clock_timestamp()
    WHERE run_row.run_id = p_run_id
      AND run_row.revoked_at IS NULL
    RETURNING run_row.run_id INTO v_found;
    IF FOUND THEN
        RETURN true;
    END IF;
    SELECT run_row.run_id INTO v_found
    FROM auth_shadow.run_authorization AS run_row
    WHERE run_row.run_id = p_run_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'run not found' USING ERRCODE = 'invalid_authorization_specification';
    END IF;
    RETURN true;
END;
$revoke$;

CREATE FUNCTION auth_shadow.cleanup_finished_contexts()
RETURNS pg_catalog.int8
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $clean_ctx$
DECLARE
    deleted pg_catalog.int8;
BEGIN
    DELETE FROM auth_shadow.transaction_context AS ctx
    WHERE ctx.xact_id < pg_catalog.pg_snapshot_xmin(pg_catalog.pg_current_snapshot());
    GET DIAGNOSTICS deleted = ROW_COUNT;
    RETURN deleted;
END;
$clean_ctx$;

CREATE FUNCTION auth_shadow.cleanup_expired_grants()
RETURNS pg_catalog.int8
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $clean_grants$
DECLARE
    deleted_memory pg_catalog.int8;
    deleted_run pg_catalog.int8;
BEGIN
    DELETE FROM auth_shadow.authorization_grant AS grant_row
    WHERE grant_row.expires_at <= pg_catalog.clock_timestamp();
    GET DIAGNOSTICS deleted_memory = ROW_COUNT;
    DELETE FROM auth_shadow.run_grant AS grant_row
    WHERE grant_row.expires_at <= pg_catalog.clock_timestamp();
    GET DIAGNOSTICS deleted_run = ROW_COUNT;
    RETURN deleted_memory + deleted_run;
END;
$clean_grants$;

CREATE FUNCTION auth_shadow.cleanup_finished_runs()
RETURNS pg_catalog.int8
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $clean_runs$
DECLARE
    deleted pg_catalog.int8;
BEGIN
    -- One day of grace. An open attacher holds KEY SHARE through the context FK,
    -- so a delete of its parent waits instead of removing the row underneath it.
    DELETE FROM auth_shadow.run_authorization AS run_row
    WHERE run_row.expires_at < pg_catalog.clock_timestamp() - interval '1 day'
      AND NOT EXISTS (
          SELECT 1
          FROM auth_shadow.transaction_context AS ctx
          WHERE ctx.run_id = run_row.run_id
      );
    GET DIAGNOSTICS deleted = ROW_COUNT;
    RETURN deleted;
END;
$clean_runs$;

ALTER FUNCTION auth_shadow.current_context() OWNER TO agent_auth_shadow_context_owner;
ALTER FUNCTION auth_shadow.consume_grant(pg_catalog.uuid) OWNER TO agent_auth_shadow_context_owner;
ALTER FUNCTION auth_shadow.cleanup_finished_contexts() OWNER TO agent_auth_shadow_context_owner;
ALTER FUNCTION auth_shadow.attach_run(pg_catalog.uuid) OWNER TO agent_auth_shadow_context_owner;
ALTER FUNCTION auth_shadow.issue_memory_grant(
    pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.text, pg_catalog.text,
    pg_catalog.uuid, pg_catalog.text, pg_catalog.bool, pg_catalog.bool, pg_catalog.text, pg_catalog.uuid,
    pg_catalog.int4, pg_catalog.timestamptz
) OWNER TO agent_auth_shadow_grant_owner;
ALTER FUNCTION auth_shadow.issue_run_grant(
    pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.text, pg_catalog.text,
    pg_catalog.bool, pg_catalog.timestamptz
) OWNER TO agent_auth_shadow_grant_owner;
ALTER FUNCTION auth_shadow.cleanup_expired_grants() OWNER TO agent_auth_shadow_grant_owner;
ALTER FUNCTION auth_shadow.consume_run_grant(pg_catalog.uuid) OWNER TO agent_auth_shadow_run_owner;
ALTER FUNCTION auth_shadow.revoke_run(pg_catalog.uuid) OWNER TO agent_auth_shadow_run_owner;
ALTER FUNCTION auth_shadow.cleanup_finished_runs() OWNER TO agent_auth_shadow_run_owner;

REVOKE ALL ON FUNCTION auth_shadow.current_context() FROM PUBLIC;
REVOKE ALL ON FUNCTION auth_shadow.consume_grant(pg_catalog.uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION auth_shadow.cleanup_finished_contexts() FROM PUBLIC;
REVOKE ALL ON FUNCTION auth_shadow.attach_run(pg_catalog.uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION auth_shadow.issue_memory_grant(
    pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.text, pg_catalog.text,
    pg_catalog.uuid, pg_catalog.text, pg_catalog.bool, pg_catalog.bool, pg_catalog.text, pg_catalog.uuid,
    pg_catalog.int4, pg_catalog.timestamptz
) FROM PUBLIC;
REVOKE ALL ON FUNCTION auth_shadow.issue_run_grant(
    pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.text, pg_catalog.text,
    pg_catalog.bool, pg_catalog.timestamptz
) FROM PUBLIC;
REVOKE ALL ON FUNCTION auth_shadow.cleanup_expired_grants() FROM PUBLIC;
REVOKE ALL ON FUNCTION auth_shadow.consume_run_grant(pg_catalog.uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION auth_shadow.revoke_run(pg_catalog.uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION auth_shadow.cleanup_finished_runs() FROM PUBLIC;

GRANT EXECUTE ON FUNCTION auth_shadow.current_context() TO agent_auth_shadow_app;
GRANT EXECUTE ON FUNCTION auth_shadow.consume_grant(pg_catalog.uuid) TO agent_auth_shadow_app;
GRANT EXECUTE ON FUNCTION auth_shadow.consume_run_grant(pg_catalog.uuid) TO agent_auth_shadow_app;
GRANT EXECUTE ON FUNCTION auth_shadow.attach_run(pg_catalog.uuid) TO agent_auth_shadow_app;
GRANT EXECUTE ON FUNCTION auth_shadow.issue_memory_grant(
    pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.text, pg_catalog.text,
    pg_catalog.uuid, pg_catalog.text, pg_catalog.bool, pg_catalog.bool, pg_catalog.text, pg_catalog.uuid,
    pg_catalog.int4, pg_catalog.timestamptz
) TO agent_auth_shadow_authorizer;
GRANT EXECUTE ON FUNCTION auth_shadow.issue_run_grant(
    pg_catalog.uuid, pg_catalog.text, pg_catalog.uuid, pg_catalog.uuid, pg_catalog.text, pg_catalog.text,
    pg_catalog.bool, pg_catalog.timestamptz
) TO agent_auth_shadow_authorizer;
GRANT EXECUTE ON FUNCTION auth_shadow.revoke_run(pg_catalog.uuid) TO agent_auth_shadow_authorizer;

ALTER TABLE auth_shadow.memory_record ENABLE ROW LEVEL SECURITY;
ALTER TABLE auth_shadow.memory_record FORCE ROW LEVEL SECURITY;
ALTER TABLE auth_shadow.knowledge_record ENABLE ROW LEVEL SECURITY;
ALTER TABLE auth_shadow.knowledge_record FORCE ROW LEVEL SECURITY;

CREATE POLICY memory_has_context ON auth_shadow.memory_record
AS PERMISSIVE FOR ALL
USING ((SELECT ctx.xact_id FROM auth_shadow.current_context() AS ctx) = pg_catalog.pg_current_xact_id())
WITH CHECK ((SELECT ctx.xact_id FROM auth_shadow.current_context() AS ctx) = pg_catalog.pg_current_xact_id());

CREATE POLICY memory_same_tenant ON auth_shadow.memory_record
AS RESTRICTIVE FOR ALL
USING (tenant_id = (SELECT ctx.tenant_id FROM auth_shadow.current_context() AS ctx))
WITH CHECK (tenant_id = (SELECT ctx.tenant_id FROM auth_shadow.current_context() AS ctx));

CREATE POLICY memory_resource_type ON auth_shadow.memory_record
AS RESTRICTIVE FOR ALL
USING ((SELECT ctx.resource_type FROM auth_shadow.current_context() AS ctx) = 'memory')
WITH CHECK ((SELECT ctx.resource_type FROM auth_shadow.current_context() AS ctx) = 'memory');

CREATE POLICY memory_resource_id ON auth_shadow.memory_record
AS RESTRICTIVE FOR ALL
USING (
    (SELECT ctx.resource_id FROM auth_shadow.current_context() AS ctx) IS NULL
    OR (SELECT ctx.resource_id FROM auth_shadow.current_context() AS ctx) = id
)
WITH CHECK (
    (SELECT ctx.resource_id FROM auth_shadow.current_context() AS ctx) IS NULL
    OR (SELECT ctx.resource_id FROM auth_shadow.current_context() AS ctx) = id
);

CREATE POLICY memory_id_pin ON auth_shadow.memory_record
AS RESTRICTIVE FOR ALL
USING (
    (SELECT ctx.memory_id FROM auth_shadow.current_context() AS ctx) IS NULL
    OR (SELECT ctx.memory_id FROM auth_shadow.current_context() AS ctx) = id
)
WITH CHECK (
    (SELECT ctx.memory_id FROM auth_shadow.current_context() AS ctx) IS NULL
    OR (SELECT ctx.memory_id FROM auth_shadow.current_context() AS ctx) = id
);

CREATE POLICY memory_thread_pin ON auth_shadow.memory_record
AS RESTRICTIVE FOR ALL
USING (
    (SELECT ctx.thread_id FROM auth_shadow.current_context() AS ctx) IS NULL
    OR (SELECT ctx.thread_id FROM auth_shadow.current_context() AS ctx) = thread_id
)
WITH CHECK (
    (SELECT ctx.thread_id FROM auth_shadow.current_context() AS ctx) IS NULL
    OR (SELECT ctx.thread_id FROM auth_shadow.current_context() AS ctx) = thread_id
);

CREATE POLICY memory_version_pin ON auth_shadow.memory_record
AS RESTRICTIVE FOR ALL
USING (
    (SELECT ctx.expected_version FROM auth_shadow.current_context() AS ctx) IS NULL
    OR (SELECT ctx.expected_version FROM auth_shadow.current_context() AS ctx) = version
)
WITH CHECK (
    (SELECT ctx.expected_version FROM auth_shadow.current_context() AS ctx) IS NULL
    OR version = (SELECT ctx.expected_version FROM auth_shadow.current_context() AS ctx)
    OR version = (SELECT ctx.expected_version FROM auth_shadow.current_context() AS ctx) + 1
);

CREATE POLICY memory_select_action ON auth_shadow.memory_record
AS RESTRICTIVE FOR SELECT
USING (
    (SELECT ctx.action FROM auth_shadow.current_context() AS ctx) IN (
        'memory_list_user', 'memory_list_tenant', 'memory_list_visible', 'memory_get',
        'memory_update', 'memory_archive', 'memory_delete'
    )
);

CREATE POLICY memory_select_scope ON auth_shadow.memory_record
AS RESTRICTIVE FOR SELECT
USING (
    CASE (SELECT ctx.action FROM auth_shadow.current_context() AS ctx)
        WHEN 'memory_list_user' THEN
            scope = 'user'
            AND owner_id = (SELECT ctx.actor_id FROM auth_shadow.current_context() AS ctx)
            AND NOT (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
        WHEN 'memory_list_tenant' THEN
            scope = 'tenant'
            AND (SELECT ctx.allow_tenant_read FROM auth_shadow.current_context() AS ctx)
            AND NOT (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
        WHEN 'memory_list_visible' THEN
            NOT (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
            AND (
                (scope = 'user' AND owner_id = (SELECT ctx.actor_id FROM auth_shadow.current_context() AS ctx))
                OR (
                    scope = 'tenant'
                    AND (SELECT ctx.allow_tenant_read FROM auth_shadow.current_context() AS ctx)
                )
            )
        WHEN 'memory_get' THEN
            NOT (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
            AND (SELECT ctx.memory_id FROM auth_shadow.current_context() AS ctx) IS NOT NULL
            AND (
                (scope = 'user' AND owner_id = (SELECT ctx.actor_id FROM auth_shadow.current_context() AS ctx))
                OR (
                    scope = 'tenant'
                    AND (SELECT ctx.allow_tenant_read FROM auth_shadow.current_context() AS ctx)
                )
            )
        WHEN 'memory_update' THEN
            (SELECT ctx.memory_id FROM auth_shadow.current_context() AS ctx) IS NOT NULL
            AND (SELECT ctx.expected_version FROM auth_shadow.current_context() AS ctx) IS NOT NULL
            AND (
                (
                    scope = 'user'
                    AND owner_id = (SELECT ctx.actor_id FROM auth_shadow.current_context() AS ctx)
                    AND NOT (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
                )
                OR (
                    scope = 'tenant'
                    AND (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
                )
            )
        WHEN 'memory_archive' THEN
            (SELECT ctx.memory_id FROM auth_shadow.current_context() AS ctx) IS NOT NULL
            AND (SELECT ctx.expected_version FROM auth_shadow.current_context() AS ctx) IS NOT NULL
            AND (
                (
                    scope = 'user'
                    AND owner_id = (SELECT ctx.actor_id FROM auth_shadow.current_context() AS ctx)
                    AND NOT (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
                )
                OR (
                    scope = 'tenant'
                    AND (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
                )
            )
        WHEN 'memory_delete' THEN
            (SELECT ctx.memory_id FROM auth_shadow.current_context() AS ctx) IS NOT NULL
            AND (SELECT ctx.expected_version FROM auth_shadow.current_context() AS ctx) IS NOT NULL
            AND (
                (
                    scope = 'user'
                    AND owner_id = (SELECT ctx.actor_id FROM auth_shadow.current_context() AS ctx)
                    AND NOT (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
                )
                OR (
                    scope = 'tenant'
                    AND (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
                )
            )
        ELSE false
    END
);

CREATE POLICY memory_insert_rule ON auth_shadow.memory_record
AS RESTRICTIVE FOR INSERT
WITH CHECK (
    (
        (SELECT ctx.action FROM auth_shadow.current_context() AS ctx) = 'memory_create_user'
        AND scope = 'user'
        AND owner_id = (SELECT ctx.actor_id FROM auth_shadow.current_context() AS ctx)
        AND NOT (SELECT ctx.allow_tenant_read FROM auth_shadow.current_context() AS ctx)
        AND NOT (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
    )
    OR (
        (SELECT ctx.action FROM auth_shadow.current_context() AS ctx) = 'memory_create_tenant'
        AND scope = 'tenant'
        AND owner_id IS NULL
        AND (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
    )
);

CREATE POLICY memory_update_command ON auth_shadow.memory_record
AS RESTRICTIVE FOR UPDATE
USING (
    status = 'active'
    AND (SELECT ctx.action FROM auth_shadow.current_context() AS ctx) IN ('memory_update', 'memory_archive')
)
WITH CHECK (
    (
        (SELECT ctx.action FROM auth_shadow.current_context() AS ctx) = 'memory_update'
        AND status = 'active'
    )
    OR (
        (SELECT ctx.action FROM auth_shadow.current_context() AS ctx) = 'memory_archive'
        AND status = 'archived'
    )
);

CREATE POLICY memory_update_scope ON auth_shadow.memory_record
AS RESTRICTIVE FOR UPDATE
USING (
    (
        scope = 'user'
        AND owner_id = (SELECT ctx.actor_id FROM auth_shadow.current_context() AS ctx)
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
        AND owner_id = (SELECT ctx.actor_id FROM auth_shadow.current_context() AS ctx)
        AND NOT (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
    )
    OR (
        scope = 'tenant'
        AND (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
    )
);

CREATE POLICY memory_delete_action ON auth_shadow.memory_record
AS RESTRICTIVE FOR DELETE
USING ((SELECT ctx.action FROM auth_shadow.current_context() AS ctx) = 'memory_delete');

CREATE POLICY memory_delete_scope ON auth_shadow.memory_record
AS RESTRICTIVE FOR DELETE
USING (
    (
        scope = 'user'
        AND owner_id = (SELECT ctx.actor_id FROM auth_shadow.current_context() AS ctx)
        AND NOT (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
    )
    OR (
        scope = 'tenant'
        AND (SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx)
    )
);

CREATE POLICY knowledge_has_context ON auth_shadow.knowledge_record
AS PERMISSIVE FOR SELECT
USING (
    (SELECT ctx.xact_id FROM auth_shadow.current_context() AS ctx) = pg_catalog.pg_current_xact_id()
    AND (SELECT ctx.resource_type FROM auth_shadow.current_context() AS ctx) = 'knowledge'
);

CREATE POLICY knowledge_same_tenant ON auth_shadow.knowledge_record
AS RESTRICTIVE FOR SELECT
USING (tenant_id = (SELECT ctx.tenant_id FROM auth_shadow.current_context() AS ctx));

CREATE POLICY knowledge_thread ON auth_shadow.knowledge_record
AS RESTRICTIVE FOR SELECT
USING (
    thread_id = (SELECT ctx.thread_id FROM auth_shadow.current_context() AS ctx)
    AND (SELECT ctx.thread_id FROM auth_shadow.current_context() AS ctx) IS NOT NULL
);

CREATE POLICY knowledge_actor ON auth_shadow.knowledge_record
AS RESTRICTIVE FOR SELECT
USING (owner_id = (SELECT ctx.actor_id FROM auth_shadow.current_context() AS ctx));

CREATE POLICY knowledge_no_write ON auth_shadow.knowledge_record
AS RESTRICTIVE FOR SELECT
USING ((SELECT ctx.allow_tenant_write FROM auth_shadow.current_context() AS ctx) = false);

CREATE POLICY knowledge_action ON auth_shadow.knowledge_record
AS RESTRICTIVE FOR SELECT
USING (
    (SELECT ctx.action FROM auth_shadow.current_context() AS ctx) IN (
        'knowledge_qa_stream', 'knowledge_qa_history'
    )
);

INSERT INTO auth_shadow.memory_record (id, tenant_id, owner_id, scope, content, version, thread_id) VALUES
    ('cccccccc-cccc-4ccc-8ccc-cccccccccc01', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11', 'user', 'a-personal', 1, 'thread-A'),
    ('cccccccc-cccc-4ccc-8ccc-cccccccccc02', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11', 'user', 'a-personal-v2', 2, 'thread-A2'),
    ('cccccccc-cccc-4ccc-8ccc-cccccccccc03', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa12', 'user', 'a-other-actor', 1, 'thread-A'),
    ('cccccccc-cccc-4ccc-8ccc-cccccccccc04', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1', NULL, 'tenant', 'a-shared', 1, 'thread-A'),
    ('cccccccc-cccc-4ccc-8ccc-cccccccccc05', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11', 'user', 'a-delete-me', 1, 'thread-A'),
    ('dddddddd-dddd-4ddd-8ddd-dddddddddd01', 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2', 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbb21', 'user', 'b-personal', 1, 'thread-B'),
    ('dddddddd-dddd-4ddd-8ddd-dddddddddd03', 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2', NULL, 'tenant', 'b-shared', 1, 'thread-B');

INSERT INTO auth_shadow.knowledge_record (id, tenant_id, owner_id, thread_id, content) VALUES
    ('eeeeeeee-eeee-4eee-8eee-eeeeeeeeee01', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11', 'thread-A', 'qa-thread-a'),
    ('eeeeeeee-eeee-4eee-8eee-eeeeeeeeee02', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11', 'thread-A2', 'qa-thread-a2'),
    ('eeeeeeee-eeee-4eee-8eee-eeeeeeeeee03', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa12', 'thread-A', 'qa-other-actor'),
    ('eeeeeeee-eeee-4eee-8eee-eeeeeeeeee04', 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2', 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbb21', 'thread-B', 'qa-tenant-b');
