-- Employee invitations for an existing tenant.
-- One app_user still belongs to one tenant. This migration does not add a membership table.
-- The token column stores SHA-256 hex only. Plaintext tokens are never written.
-- PostgreSQL cannot mark a CHECK constraint DEFERRABLE.
-- A deferred constraint trigger carries the same state rule: a conditional accept may mark the row
-- before the new user id exists, and commit still requires that accepted rows reference that user.
-- A failed create or role assignment rolls the claim back.

CREATE TABLE business.employee_invitation (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES business.tenant (id),
    login_name text NOT NULL,
    role_code text NOT NULL,
    token_hash char(64) NOT NULL,
    created_by uuid NOT NULL,
    status text NOT NULL,
    expires_at timestamptz NOT NULL,
    used_at timestamptz,
    revoked_at timestamptz,
    accepted_user_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT employee_invitation_id_tenant_unique UNIQUE (id, tenant_id),
    CONSTRAINT employee_invitation_token_hash_unique UNIQUE (token_hash),
    CONSTRAINT employee_invitation_login_check CHECK (login_name ~ '^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$'),
    CONSTRAINT employee_invitation_role_check CHECK (role_code IN ('contract_manager', 'approver')),
    CONSTRAINT employee_invitation_token_hash_check CHECK (token_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT employee_invitation_status_check CHECK (status IN ('pending', 'accepted', 'revoked', 'expired')),
    CONSTRAINT employee_invitation_creator_fk FOREIGN KEY (created_by, tenant_id)
        REFERENCES business.app_user (id, tenant_id),
    CONSTRAINT employee_invitation_accepted_user_fk FOREIGN KEY (accepted_user_id, tenant_id)
        REFERENCES business.app_user (id, tenant_id)
);

CREATE INDEX employee_invitation_tenant_created_idx
    ON business.employee_invitation (tenant_id, created_at DESC);

CREATE UNIQUE INDEX employee_invitation_one_pending
    ON business.employee_invitation (tenant_id, login_name)
    WHERE status = 'pending';

CREATE FUNCTION business.employee_invitation_state_ok()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF NOT (
        (NEW.status = 'pending' AND NEW.used_at IS NULL AND NEW.accepted_user_id IS NULL AND NEW.revoked_at IS NULL)
        OR (NEW.status = 'accepted' AND NEW.used_at IS NOT NULL AND NEW.accepted_user_id IS NOT NULL AND NEW.revoked_at IS NULL)
        OR (NEW.status = 'revoked' AND NEW.used_at IS NULL AND NEW.accepted_user_id IS NULL AND NEW.revoked_at IS NOT NULL)
        OR (NEW.status = 'expired' AND NEW.used_at IS NULL AND NEW.accepted_user_id IS NULL AND NEW.revoked_at IS NULL)
    ) THEN
        RAISE EXCEPTION 'employee_invitation state is inconsistent'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE CONSTRAINT TRIGGER employee_invitation_state_check
    AFTER INSERT OR UPDATE ON business.employee_invitation
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW
    EXECUTE FUNCTION business.employee_invitation_state_ok();

REVOKE ALL ON FUNCTION business.employee_invitation_state_ok() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION business.employee_invitation_state_ok() TO business_app;

ALTER TABLE business.employee_invitation ENABLE ROW LEVEL SECURITY;
ALTER TABLE business.employee_invitation FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON business.employee_invitation
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);

CREATE TABLE business.employee_invitation_audit (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES business.tenant (id),
    invitation_id uuid NOT NULL,
    actor_user_id uuid NOT NULL,
    action text NOT NULL,
    detail jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT employee_invitation_audit_invitation_fk FOREIGN KEY (invitation_id, tenant_id)
        REFERENCES business.employee_invitation (id, tenant_id),
    CONSTRAINT employee_invitation_audit_actor_fk FOREIGN KEY (actor_user_id, tenant_id)
        REFERENCES business.app_user (id, tenant_id),
    CONSTRAINT employee_invitation_audit_action_check CHECK (action IN (
        'invitation.create', 'invitation.revoke', 'invitation.accept'))
);

CREATE INDEX employee_invitation_audit_tenant_idx
    ON business.employee_invitation_audit (tenant_id, created_at DESC);

ALTER TABLE business.employee_invitation_audit ENABLE ROW LEVEL SECURITY;
ALTER TABLE business.employee_invitation_audit FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON business.employee_invitation_audit
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);

REVOKE ALL ON business.employee_invitation FROM PUBLIC;
REVOKE ALL ON business.employee_invitation_audit FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON business.employee_invitation TO business_app;
REVOKE DELETE ON business.employee_invitation FROM business_app;
GRANT SELECT, INSERT ON business.employee_invitation_audit TO business_app;
REVOKE UPDATE, DELETE ON business.employee_invitation_audit FROM business_app;
