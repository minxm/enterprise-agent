-- Tenant clause library. Bytes stay in stored_file / MinIO.
-- Disable keeps the row. This migration does not physically delete policies.

CREATE TABLE business.policy_document (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES business.tenant (id),
    title text NOT NULL,
    file_id uuid NOT NULL,
    status text NOT NULL,
    created_by uuid NOT NULL,
    updated_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT policy_document_id_tenant_unique UNIQUE (id, tenant_id),
    CONSTRAINT policy_document_file_unique UNIQUE (tenant_id, file_id),
    CONSTRAINT policy_document_title_check CHECK (length(title) BETWEEN 1 AND 200),
    CONSTRAINT policy_document_status_check CHECK (status IN ('active', 'disabled')),
    CONSTRAINT policy_document_file_fk FOREIGN KEY (file_id, tenant_id)
        REFERENCES business.stored_file (id, tenant_id),
    CONSTRAINT policy_document_creator_fk FOREIGN KEY (created_by, tenant_id)
        REFERENCES business.app_user (id, tenant_id),
    CONSTRAINT policy_document_updater_fk FOREIGN KEY (updated_by, tenant_id)
        REFERENCES business.app_user (id, tenant_id)
);

CREATE INDEX policy_document_tenant_idx ON business.policy_document (tenant_id, created_at DESC);
CREATE INDEX policy_document_tenant_status_idx ON business.policy_document (tenant_id, status);

ALTER TABLE business.policy_document ENABLE ROW LEVEL SECURITY;
ALTER TABLE business.policy_document FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON business.policy_document
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);

GRANT SELECT, INSERT, UPDATE ON business.policy_document TO business_app;
