-- PostgreSQL queues each row image for a deferred constraint trigger.
-- The accept claim marks the invitation accepted before the new user id exists,
-- so checking that intermediate image rejects a commit that later binds the user.
-- Re-read the row when the trigger fires and judge the final image.
-- A commit that still lacks the accepted user fails. A rolled-back claim never fires.

CREATE OR REPLACE FUNCTION business.employee_invitation_state_ok()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
    current_row business.employee_invitation%ROWTYPE;
BEGIN
    SELECT * INTO current_row
    FROM business.employee_invitation
    WHERE id = NEW.id;
    IF NOT FOUND THEN
        RETURN NEW;
    END IF;
    IF NOT (
        (current_row.status = 'pending' AND current_row.used_at IS NULL
            AND current_row.accepted_user_id IS NULL AND current_row.revoked_at IS NULL)
        OR (current_row.status = 'accepted' AND current_row.used_at IS NOT NULL
            AND current_row.accepted_user_id IS NOT NULL AND current_row.revoked_at IS NULL)
        OR (current_row.status = 'revoked' AND current_row.used_at IS NULL
            AND current_row.accepted_user_id IS NULL AND current_row.revoked_at IS NOT NULL)
        OR (current_row.status = 'expired' AND current_row.used_at IS NULL
            AND current_row.accepted_user_id IS NULL AND current_row.revoked_at IS NULL)
    ) THEN
        RAISE EXCEPTION 'employee_invitation state is inconsistent'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
