-- Policy disable only changes status. Rows and MinIO objects stay.
-- Default privileges grant DELETE on new business tables; revoke it because
-- the application never hard-deletes policy_document.

REVOKE DELETE ON business.policy_document FROM business_app;
