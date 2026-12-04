-- Day65 independent authorization prototype.
-- This file is not a migration. It does not alter agent or business objects.
-- Roles must already exist and CONNECT must already be granted.
-- Apply it as a superuser. Function owner is agent_auth_proto_context_owner.

CREATE SCHEMA auth_proto AUTHORIZATION agent_auth_proto_schema_owner;
REVOKE ALL ON SCHEMA auth_proto FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA auth_proto TO agent_auth_proto_schema_owner;
GRANT USAGE, CREATE ON SCHEMA auth_proto TO agent_auth_proto_grant_owner;
GRANT USAGE, CREATE ON SCHEMA auth_proto TO agent_auth_proto_context_owner;
GRANT USAGE, CREATE ON SCHEMA auth_proto TO agent_auth_proto_data_owner;
GRANT USAGE ON SCHEMA auth_proto TO agent_auth_proto_issuer;
GRANT USAGE ON SCHEMA auth_proto TO agent_auth_proto_app;

CREATE TABLE auth_proto.auth_grant (
    grant_id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL,
    actor_id uuid NOT NULL,
    action text NOT NULL,
    resource_type text NOT NULL,
    resource_id uuid,
    scope text NOT NULL,
    allow_tenant_read boolean NOT NULL,
    allow_tenant_write boolean NOT NULL,
    thread_id text,
    memory_id uuid,
    expected_version integer,
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
    CONSTRAINT auth_grant_action_check CHECK (
        action IN (
            'memory_read',
            'memory_list',
            'memory_update',
            'memory_delete',
            'memory_create_user',
            'memory_create_tenant'
        )
    ),
    CONSTRAINT auth_grant_scope_check CHECK (scope IN ('user', 'tenant')),
    CONSTRAINT auth_grant_version_check CHECK (
        expected_version IS NULL OR expected_version >= 1
    ),
    CONSTRAINT auth_grant_resource_type_check CHECK (char_length(resource_type) BETWEEN 1 AND 64)
);

CREATE TABLE auth_proto.tx_context (
    xact_id xid8 PRIMARY KEY,
    consumed_grant_id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    actor_id uuid NOT NULL,
    action text NOT NULL,
    resource_type text NOT NULL,
    resource_id uuid,
    scope text NOT NULL,
    allow_tenant_read boolean NOT NULL,
    allow_tenant_write boolean NOT NULL,
    thread_id text,
    memory_id uuid,
    expected_version integer,
    consumed_at timestamptz NOT NULL,
    CONSTRAINT tx_context_action_check CHECK (
        action IN (
            'memory_read',
            'memory_list',
            'memory_update',
            'memory_delete',
            'memory_create_user',
            'memory_create_tenant'
        )
    ),
    CONSTRAINT tx_context_scope_check CHECK (scope IN ('user', 'tenant')),
    CONSTRAINT tx_context_version_check CHECK (
        expected_version IS NULL OR expected_version >= 1
    )
);

CREATE TABLE auth_proto.test_records (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL,
    owner_id uuid NOT NULL,
    scope text NOT NULL,
    content text NOT NULL,
    thread_id text NOT NULL,
    resource_type text NOT NULL,
    version integer NOT NULL,
    CONSTRAINT test_records_scope_check CHECK (scope IN ('user', 'tenant')),
    CONSTRAINT test_records_version_check CHECK (version >= 1),
    CONSTRAINT test_records_resource_type_check CHECK (char_length(resource_type) BETWEEN 1 AND 64)
);

ALTER TABLE auth_proto.auth_grant OWNER TO agent_auth_proto_grant_owner;
ALTER TABLE auth_proto.tx_context OWNER TO agent_auth_proto_context_owner;
ALTER TABLE auth_proto.test_records OWNER TO agent_auth_proto_data_owner;

REVOKE ALL ON TABLE auth_proto.auth_grant FROM PUBLIC;
REVOKE ALL ON TABLE auth_proto.tx_context FROM PUBLIC;
REVOKE ALL ON TABLE auth_proto.test_records FROM PUBLIC;

GRANT INSERT ON TABLE auth_proto.auth_grant TO agent_auth_proto_issuer;
GRANT SELECT, DELETE ON TABLE auth_proto.auth_grant TO agent_auth_proto_context_owner;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE auth_proto.test_records TO agent_auth_proto_app;

CREATE FUNCTION auth_proto.current_context()
RETURNS TABLE (
    xact_id pg_catalog.xid8,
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
    FROM auth_proto.tx_context AS ctx
    WHERE ctx.xact_id = pg_catalog.pg_current_xact_id()
$ctx$;

CREATE FUNCTION auth_proto.consume_grant(p_grant_id pg_catalog.uuid)
RETURNS TABLE (
    grant_id pg_catalog.uuid,
    action pg_catalog.text
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $fn$
DECLARE
    v_xact pg_catalog.xid8;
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
        RAISE EXCEPTION 'grant_id required'
            USING ERRCODE = 'invalid_parameter_value';
    END IF;

    v_xact := pg_catalog.pg_current_xact_id();

    IF EXISTS (
        SELECT 1
        FROM auth_proto.tx_context AS ctx
        WHERE ctx.xact_id = v_xact
    ) THEN
        RAISE EXCEPTION 'transaction already bound'
            USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;

    DELETE FROM auth_proto.auth_grant AS g
    WHERE g.grant_id = p_grant_id
      AND g.expires_at > pg_catalog.clock_timestamp()
    RETURNING
        g.tenant_id,
        g.actor_id,
        g.action,
        g.resource_type,
        g.resource_id,
        g.scope,
        g.allow_tenant_read,
        g.allow_tenant_write,
        g.thread_id,
        g.memory_id,
        g.expected_version
    INTO
        v_tenant,
        v_actor,
        v_action,
        v_resource_type,
        v_resource_id,
        v_scope,
        v_read,
        v_write,
        v_thread,
        v_memory,
        v_version;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'grant not consumable'
            USING ERRCODE = 'invalid_authorization_specification';
    END IF;

    INSERT INTO auth_proto.tx_context (
        xact_id,
        consumed_grant_id,
        tenant_id,
        actor_id,
        action,
        resource_type,
        resource_id,
        scope,
        allow_tenant_read,
        allow_tenant_write,
        thread_id,
        memory_id,
        expected_version,
        consumed_at
    ) VALUES (
        v_xact,
        p_grant_id,
        v_tenant,
        v_actor,
        v_action,
        v_resource_type,
        v_resource_id,
        v_scope,
        v_read,
        v_write,
        v_thread,
        v_memory,
        v_version,
        pg_catalog.clock_timestamp()
    );

    RETURN QUERY SELECT p_grant_id, v_action;
END;
$fn$;

CREATE FUNCTION auth_proto.cleanup_finished_contexts()
RETURNS pg_catalog.int8
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $clean$
DECLARE
    deleted pg_catalog.int8;
BEGIN
    -- xid < snapshot xmin is finished. In-progress xids are never less than xmin,
    -- and this statement cannot see another transaction's uncommitted context row.
    DELETE FROM auth_proto.tx_context AS ctx
    WHERE ctx.xact_id < pg_catalog.pg_snapshot_xmin(pg_catalog.pg_current_snapshot());
    GET DIAGNOSTICS deleted = ROW_COUNT;
    RETURN deleted;
END;
$clean$;

ALTER FUNCTION auth_proto.current_context() OWNER TO agent_auth_proto_context_owner;
ALTER FUNCTION auth_proto.consume_grant(pg_catalog.uuid) OWNER TO agent_auth_proto_context_owner;
ALTER FUNCTION auth_proto.cleanup_finished_contexts() OWNER TO agent_auth_proto_context_owner;

REVOKE ALL ON FUNCTION auth_proto.current_context() FROM PUBLIC;
REVOKE ALL ON FUNCTION auth_proto.consume_grant(pg_catalog.uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION auth_proto.cleanup_finished_contexts() FROM PUBLIC;

GRANT EXECUTE ON FUNCTION auth_proto.current_context() TO agent_auth_proto_app;
GRANT EXECUTE ON FUNCTION auth_proto.consume_grant(pg_catalog.uuid) TO agent_auth_proto_app;

ALTER TABLE auth_proto.test_records ENABLE ROW LEVEL SECURITY;
ALTER TABLE auth_proto.test_records FORCE ROW LEVEL SECURITY;

-- One permissive policy establishes that a context row exists for this transaction.
-- Every additional restriction is RESTRICTIVE, so the checks are AND-ed.
-- There is no second permissive policy that could widen access with OR.

CREATE POLICY records_has_context ON auth_proto.test_records
AS PERMISSIVE
FOR ALL
USING (
    (SELECT ctx.xact_id FROM auth_proto.current_context() AS ctx)
        = pg_catalog.pg_current_xact_id()
)
WITH CHECK (
    (SELECT ctx.xact_id FROM auth_proto.current_context() AS ctx)
        = pg_catalog.pg_current_xact_id()
);

CREATE POLICY records_same_tenant ON auth_proto.test_records
AS RESTRICTIVE
FOR ALL
USING (
    tenant_id = (SELECT ctx.tenant_id FROM auth_proto.current_context() AS ctx)
)
WITH CHECK (
    tenant_id = (SELECT ctx.tenant_id FROM auth_proto.current_context() AS ctx)
);

CREATE POLICY records_resource ON auth_proto.test_records
AS RESTRICTIVE
FOR ALL
USING (
    (SELECT ctx.xact_id FROM auth_proto.current_context() AS ctx) IS NOT NULL
    AND (SELECT ctx.resource_type FROM auth_proto.current_context() AS ctx) = resource_type
    AND (
        (SELECT ctx.resource_id FROM auth_proto.current_context() AS ctx) IS NULL
        OR id = (SELECT ctx.resource_id FROM auth_proto.current_context() AS ctx)
    )
    AND (
        (SELECT ctx.memory_id FROM auth_proto.current_context() AS ctx) IS NULL
        OR id = (SELECT ctx.memory_id FROM auth_proto.current_context() AS ctx)
    )
)
WITH CHECK (
    (SELECT ctx.xact_id FROM auth_proto.current_context() AS ctx) IS NOT NULL
    AND (SELECT ctx.resource_type FROM auth_proto.current_context() AS ctx) = resource_type
    AND (
        (SELECT ctx.resource_id FROM auth_proto.current_context() AS ctx) IS NULL
        OR id = (SELECT ctx.resource_id FROM auth_proto.current_context() AS ctx)
    )
    AND (
        (SELECT ctx.memory_id FROM auth_proto.current_context() AS ctx) IS NULL
        OR id = (SELECT ctx.memory_id FROM auth_proto.current_context() AS ctx)
    )
);

CREATE POLICY records_thread ON auth_proto.test_records
AS RESTRICTIVE
FOR ALL
USING (
    (SELECT ctx.xact_id FROM auth_proto.current_context() AS ctx) IS NOT NULL
    AND (
        (SELECT ctx.thread_id FROM auth_proto.current_context() AS ctx) IS NULL
        OR thread_id = (SELECT ctx.thread_id FROM auth_proto.current_context() AS ctx)
    )
)
WITH CHECK (
    (SELECT ctx.xact_id FROM auth_proto.current_context() AS ctx) IS NOT NULL
    AND (
        (SELECT ctx.thread_id FROM auth_proto.current_context() AS ctx) IS NULL
        OR thread_id = (SELECT ctx.thread_id FROM auth_proto.current_context() AS ctx)
    )
);

CREATE POLICY records_version ON auth_proto.test_records
AS RESTRICTIVE
FOR ALL
USING (
    (SELECT ctx.xact_id FROM auth_proto.current_context() AS ctx) IS NOT NULL
    AND (
        (SELECT ctx.expected_version FROM auth_proto.current_context() AS ctx) IS NULL
        OR version = (SELECT ctx.expected_version FROM auth_proto.current_context() AS ctx)
    )
)
WITH CHECK (
    (SELECT ctx.xact_id FROM auth_proto.current_context() AS ctx) IS NOT NULL
    AND (
        (SELECT ctx.expected_version FROM auth_proto.current_context() AS ctx) IS NULL
        OR version = (SELECT ctx.expected_version FROM auth_proto.current_context() AS ctx)
    )
);

-- PostgreSQL also applies SELECT policies while choosing rows for UPDATE and DELETE.
-- This policy therefore allows every action that must be able to see a row.
-- The command-specific policies below still reject a read grant that tries to write.
CREATE POLICY records_select_action ON auth_proto.test_records
AS RESTRICTIVE
FOR SELECT
USING (
    (SELECT ctx.action FROM auth_proto.current_context() AS ctx) IN (
        'memory_read', 'memory_list', 'memory_update', 'memory_delete'
    )
);

CREATE POLICY records_select_scope ON auth_proto.test_records
AS RESTRICTIVE
FOR SELECT
USING (
    (
        scope = 'user'
        AND owner_id = (SELECT ctx.actor_id FROM auth_proto.current_context() AS ctx)
    )
    OR (
        scope = 'tenant'
        AND (
            (SELECT ctx.allow_tenant_read FROM auth_proto.current_context() AS ctx)
            OR (SELECT ctx.allow_tenant_write FROM auth_proto.current_context() AS ctx)
        )
    )
);

CREATE POLICY records_insert_rule ON auth_proto.test_records
AS RESTRICTIVE
FOR INSERT
WITH CHECK (
    (
        (SELECT ctx.action FROM auth_proto.current_context() AS ctx) = 'memory_create_user'
        AND scope = 'user'
        AND owner_id = (SELECT ctx.actor_id FROM auth_proto.current_context() AS ctx)
    )
    OR (
        (SELECT ctx.action FROM auth_proto.current_context() AS ctx) = 'memory_create_tenant'
        AND scope = 'tenant'
        AND (SELECT ctx.allow_tenant_write FROM auth_proto.current_context() AS ctx)
    )
);

CREATE POLICY records_update_action ON auth_proto.test_records
AS RESTRICTIVE
FOR UPDATE
USING (
    (SELECT ctx.action FROM auth_proto.current_context() AS ctx) = 'memory_update'
)
WITH CHECK (
    (SELECT ctx.action FROM auth_proto.current_context() AS ctx) = 'memory_update'
);

CREATE POLICY records_update_scope ON auth_proto.test_records
AS RESTRICTIVE
FOR UPDATE
USING (
    (
        scope = 'user'
        AND owner_id = (SELECT ctx.actor_id FROM auth_proto.current_context() AS ctx)
    )
    OR (
        scope = 'tenant'
        AND (SELECT ctx.allow_tenant_write FROM auth_proto.current_context() AS ctx)
    )
)
WITH CHECK (
    (
        scope = 'user'
        AND owner_id = (SELECT ctx.actor_id FROM auth_proto.current_context() AS ctx)
    )
    OR (
        scope = 'tenant'
        AND (SELECT ctx.allow_tenant_write FROM auth_proto.current_context() AS ctx)
    )
);

CREATE POLICY records_delete_action ON auth_proto.test_records
AS RESTRICTIVE
FOR DELETE
USING (
    (SELECT ctx.action FROM auth_proto.current_context() AS ctx) = 'memory_delete'
);

CREATE POLICY records_delete_scope ON auth_proto.test_records
AS RESTRICTIVE
FOR DELETE
USING (
    (
        scope = 'user'
        AND owner_id = (SELECT ctx.actor_id FROM auth_proto.current_context() AS ctx)
    )
    OR (
        scope = 'tenant'
        AND (SELECT ctx.allow_tenant_write FROM auth_proto.current_context() AS ctx)
    )
);

INSERT INTO auth_proto.test_records (
    id, tenant_id, owner_id, scope, content, thread_id, resource_type, version
) VALUES
    (
        'cccccccc-cccc-4ccc-8ccc-cccccccccc01',
        'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1',
        'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11',
        'user', 'a-personal-thread-a', 'thread-A', 'memory', 1
    ),
    (
        'cccccccc-cccc-4ccc-8ccc-cccccccccc02',
        'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1',
        'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11',
        'user', 'a-personal-thread-a2', 'thread-A2', 'memory', 2
    ),
    (
        'cccccccc-cccc-4ccc-8ccc-cccccccccc03',
        'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1',
        'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa12',
        'user', 'a-other-actor', 'thread-A', 'memory', 1
    ),
    (
        'cccccccc-cccc-4ccc-8ccc-cccccccccc04',
        'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1',
        'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11',
        'tenant', 'a-shared', 'thread-A', 'memory', 1
    ),
    (
        'cccccccc-cccc-4ccc-8ccc-cccccccccc05',
        'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1',
        'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11',
        'user', 'a-delete-me', 'thread-A', 'memory', 1
    ),
    (
        'dddddddd-dddd-4ddd-8ddd-dddddddddd01',
        'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2',
        'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbb21',
        'user', 'b-personal', 'thread-B', 'memory', 1
    ),
    (
        'dddddddd-dddd-4ddd-8ddd-dddddddddd02',
        'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2',
        'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbb22',
        'user', 'b-other-actor', 'thread-B', 'memory', 1
    ),
    (
        'dddddddd-dddd-4ddd-8ddd-dddddddddd03',
        'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2',
        'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbb21',
        'tenant', 'b-shared', 'thread-B', 'memory', 1
    );
