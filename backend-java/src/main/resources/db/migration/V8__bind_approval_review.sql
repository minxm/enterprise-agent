-- Bind one approval to the contract version that was reviewed.
-- Existing tasks stay valid with null file, version, and review columns.
-- This is a business migration. It does not change authorization or Grant mode.

ALTER TABLE business.approval_task
    ADD COLUMN file_id uuid,
    ADD COLUMN version_id uuid,
    ADD COLUMN review_result jsonb;

ALTER TABLE business.approval_task
    ADD CONSTRAINT approval_task_file_fk FOREIGN KEY (file_id, tenant_id)
        REFERENCES business.stored_file (id, tenant_id),
    ADD CONSTRAINT approval_task_version_fk FOREIGN KEY (version_id, tenant_id)
        REFERENCES business.contract_version (id, tenant_id),
    ADD CONSTRAINT approval_task_review_binding_check CHECK (
        (file_id IS NULL AND version_id IS NULL)
        OR (file_id IS NOT NULL AND version_id IS NOT NULL)
    );
