-- Memory candidates. Model extraction may insert pending rows only.
-- A confirmed candidate is the only path from extracted text into memory_item.
-- Pending and rejected rows are never recalled.
--
-- Isolation follows agent.memory_item: transaction GUC values are not
-- credentials. Grant-mode databases keep consuming the existing memory
-- grants. This script does not change authorization functions.

ALTER TABLE agent.memory_audit
    DROP CONSTRAINT memory_audit_action_check;

ALTER TABLE agent.memory_audit
    ADD CONSTRAINT memory_audit_action_check CHECK (
        action IN (
            'create', 'update', 'archive', 'expire', 'delete',
            'candidate_propose', 'candidate_confirm', 'candidate_reject'
        )
    );

CREATE TABLE agent.memory_candidate (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    user_id uuid,
    scope text NOT NULL,
    memory_type text NOT NULL,
    content text NOT NULL,
    source text NOT NULL,
    source_conversation_id uuid,
    status text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    created_by uuid NOT NULL,
    updated_by uuid,
    version integer NOT NULL DEFAULT 1,
    content_sha256 text NOT NULL,
    confirmed_memory_id uuid,
    CONSTRAINT memory_candidate_scope_check CHECK (scope IN ('user', 'tenant')),
    CONSTRAINT memory_candidate_scope_owner_check CHECK (
        (scope = 'user' AND user_id IS NOT NULL)
        OR (scope = 'tenant' AND user_id IS NULL)
    ),
    CONSTRAINT memory_candidate_type_check CHECK (
        memory_type IN ('preference', 'format', 'work_scope', 'organization_practice')
    ),
    CONSTRAINT memory_candidate_source_check CHECK (source = 'model_extract'),
    CONSTRAINT memory_candidate_status_check CHECK (
        status IN ('pending', 'confirmed', 'rejected')
    ),
    CONSTRAINT memory_candidate_version_check CHECK (version >= 1),
    CONSTRAINT memory_candidate_sha_check CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    CONSTRAINT memory_candidate_lifecycle_check CHECK (
        (
            status = 'pending'
            AND content = btrim(content)
            AND char_length(content) BETWEEN 1 AND 1000
            AND confirmed_memory_id IS NULL
        )
        OR (
            status = 'confirmed'
            AND content = ''
            AND confirmed_memory_id IS NOT NULL
        )
        OR (
            status = 'rejected'
            AND content = ''
            AND confirmed_memory_id IS NULL
        )
    )
);

CREATE INDEX memory_candidate_user_idx
    ON agent.memory_candidate (tenant_id, user_id, updated_at DESC)
    WHERE scope = 'user' AND status = 'pending';

CREATE INDEX memory_candidate_tenant_idx
    ON agent.memory_candidate (tenant_id, updated_at DESC)
    WHERE scope = 'tenant' AND status = 'pending';

ALTER TABLE agent.memory_candidate ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent.memory_candidate FORCE ROW LEVEL SECURITY;

CREATE POLICY memory_candidate_user ON agent.memory_candidate
    USING (
        tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
        AND scope = 'user'
        AND user_id = NULLIF(current_setting('app.actor_id', true), '')::uuid
    )
    WITH CHECK (
        tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
        AND scope = 'user'
        AND user_id = NULLIF(current_setting('app.actor_id', true), '')::uuid
    );

CREATE POLICY memory_candidate_tenant_read ON agent.memory_candidate
    FOR SELECT
    USING (
        tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
        AND scope = 'tenant'
        AND (
            current_setting('app.tenant_memory_read', true) = 'on'
            OR current_setting('app.tenant_memory_write', true) = 'on'
        )
    );

CREATE POLICY memory_candidate_tenant_insert ON agent.memory_candidate
    FOR INSERT
    WITH CHECK (
        tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
        AND scope = 'tenant'
        AND current_setting('app.tenant_memory_write', true) = 'on'
    );

CREATE POLICY memory_candidate_tenant_update ON agent.memory_candidate
    FOR UPDATE
    USING (
        tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
        AND scope = 'tenant'
        AND current_setting('app.tenant_memory_write', true) = 'on'
    )
    WITH CHECK (
        tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
        AND scope = 'tenant'
        AND current_setting('app.tenant_memory_write', true) = 'on'
    );

CREATE POLICY memory_candidate_maintainer ON agent.memory_candidate
    USING (current_user = 'agent_migrator')
    WITH CHECK (current_user = 'agent_migrator');

REVOKE ALL ON TABLE agent.memory_candidate FROM PUBLIC;
REVOKE ALL ON TABLE agent.memory_candidate FROM agent_app;
GRANT SELECT, INSERT, UPDATE ON TABLE agent.memory_candidate TO agent_app;
