-- One knowledge job per stored file. This table has no foreign key outside agent.
-- knowledge_document.status stays "ready"; processing and failure live here.

CREATE TABLE agent.knowledge_ingestion (
    tenant_id uuid NOT NULL,
    file_id uuid NOT NULL,
    contract_id uuid NOT NULL,
    checksum text NOT NULL,
    status text NOT NULL,
    stage text NOT NULL,
    error_message text,
    document_id uuid,
    attempt integer NOT NULL,
    lease_until timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, file_id),
    CONSTRAINT knowledge_ingestion_checksum_check CHECK (checksum ~ '^[0-9a-f]{64}$'),
    CONSTRAINT knowledge_ingestion_attempt_check CHECK (attempt >= 1),
    CONSTRAINT knowledge_ingestion_stage_check CHECK (
        stage IN ('fetch', 'parse', 'chunk', 'embed', 'store', 'done')
    ),
    CONSTRAINT knowledge_ingestion_state_check CHECK (
        (
            status = 'processing'
            AND stage <> 'done'
            AND error_message IS NULL
            AND lease_until IS NOT NULL
        )
        OR (
            status = 'ready'
            AND stage = 'done'
            AND error_message IS NULL
            AND document_id IS NOT NULL
            AND lease_until IS NULL
        )
        OR (
            status = 'failed'
            AND stage <> 'done'
            AND error_message IS NOT NULL
            AND char_length(error_message) BETWEEN 1 AND 500
            AND lease_until IS NULL
        )
    )
);

ALTER TABLE agent.knowledge_ingestion ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent.knowledge_ingestion FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON agent.knowledge_ingestion
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);

REVOKE ALL ON TABLE agent.knowledge_ingestion FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE agent.knowledge_ingestion TO agent_app;
