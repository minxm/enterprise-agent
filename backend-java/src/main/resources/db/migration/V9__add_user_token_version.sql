-- User-level JWT revocation. Existing rows keep every current column.
-- PostgreSQL fills token_version with 0, matching JWTs that have no ver claim.
-- RLS, table owner, and role grants stay as they are.
-- This is a business migration. It does not change authorization or Grant mode.

ALTER TABLE business.app_user
    ADD COLUMN token_version integer NOT NULL DEFAULT 0,
    ADD CONSTRAINT app_user_token_version_nonnegative CHECK (token_version >= 0);
