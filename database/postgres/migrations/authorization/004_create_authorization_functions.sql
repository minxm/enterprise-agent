-- Day73 formal authorization draft.
-- Not applied by Flyway or by agent-python/migrations.
-- Refuses databases enterprise, day71_auth_shadow, and day72_auth_shadow.
-- Requires this session to set auth.migration_confirm = formal-authorization-draft.
-- Removing that refusal is a separate approval. It is not granted by this file.
-- Function bodies are the Day72 lifecycle. Do not substitute the Day71 cleanup.

DO $guard$
BEGIN
    IF current_database() IN ('enterprise', 'day71_auth_shadow', 'day72_auth_shadow') THEN
        RAISE EXCEPTION 'formal authorization draft refuses database %', current_database();
    END IF;
    IF pg_catalog.current_setting('auth.migration_confirm', true) IS DISTINCT FROM 'formal-authorization-draft' THEN
        RAISE EXCEPTION 'set auth.migration_confirm = formal-authorization-draft for this session';
    END IF;
    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_roles
        WHERE rolname = current_user
          AND rolsuper
    ) THEN
        RAISE EXCEPTION 'formal authorization draft requires a superuser session';
    END IF;
END
$guard$;

DO $bundle$
BEGIN
    IF pg_catalog.current_setting('auth.phase1_bundle', true) IS DISTINCT FROM '002-005' THEN
        RAISE EXCEPTION '002, 003, 004, and 005 must run in one transaction';
    END IF;
END
$bundle$;
CREATE FUNCTION auth.retry_window()
RETURNS pg_catalog.interval
LANGUAGE sql IMMUTABLE SECURITY DEFINER SET search_path = pg_catalog
AS $retry_window$
    SELECT pg_catalog.interval '15 minutes';
$retry_window$;

CREATE FUNCTION auth.terminate_issued_request(
    p_request_id pg_catalog.text, p_strict pg_catalog.bool
) RETURNS pg_catalog.int4
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $terminate_request$
DECLARE
    v_status pg_catalog.text;
    v_grant pg_catalog.uuid;
    v_created pg_catalog.timestamptz;
    v_deleted pg_catalog.int4 := 0;
    v_step pg_catalog.int4;
BEGIN
    SELECT request_row.status, request_row.grant_id, request_row.created_at
    INTO v_status, v_grant, v_created
    FROM auth.authorization_request AS request_row
    WHERE request_row.request_id = p_request_id
    FOR UPDATE;
    IF NOT FOUND OR v_status IS DISTINCT FROM 'issued'
       OR v_created + auth.retry_window() > pg_catalog.clock_timestamp() THEN
        RETURN 0;
    END IF;
    IF EXISTS (
        SELECT 1 FROM auth.transaction_context AS ctx WHERE ctx.grant_id = v_grant
    ) OR EXISTS (
        SELECT 1 FROM auth.run_authorization AS run WHERE run.request_id = p_request_id
    ) THEN
        IF p_strict THEN
            RAISE EXCEPTION 'request still referenced' USING ERRCODE = 'object_not_in_prerequisite_state';
        END IF;
        RETURN 0;
    END IF;
    UPDATE auth.authorization_request
    SET status = 'terminated', terminated_at = pg_catalog.clock_timestamp()
    WHERE request_id = p_request_id AND status = 'issued';
    IF NOT FOUND THEN
        RETURN 0;
    END IF;
    DELETE FROM auth.authorization_grant WHERE request_id = p_request_id;
    GET DIAGNOSTICS v_step = ROW_COUNT;
    v_deleted := v_deleted + v_step;
    DELETE FROM auth.run_grant WHERE request_id = p_request_id;
    GET DIAGNOSTICS v_step = ROW_COUNT;
    v_deleted := v_deleted + v_step;
    DELETE FROM auth.expire_grant WHERE request_id = p_request_id;
    GET DIAGNOSTICS v_step = ROW_COUNT;
    RETURN v_deleted + v_step;
END;
$terminate_request$;

CREATE FUNCTION auth.finish_existing_request(
    p_request_id pg_catalog.text, p_expires_at pg_catalog.timestamptz
) RETURNS TABLE (grant_id pg_catalog.uuid, outcome pg_catalog.text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $finish_request$
DECLARE
    v_request auth.authorization_request%ROWTYPE;
    v_deadline pg_catalog.timestamptz;
    v_expires pg_catalog.timestamptz;
    v_alive pg_catalog.bool;
BEGIN
    IF p_expires_at IS NULL OR p_expires_at <= pg_catalog.clock_timestamp()
       OR p_expires_at > pg_catalog.clock_timestamp() + pg_catalog.interval '3 minutes' THEN
        RAISE EXCEPTION 'grant expiry rejected' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    SELECT * INTO v_request
    FROM auth.authorization_request
    WHERE request_id = p_request_id
    FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'request missing' USING ERRCODE = 'invalid_authorization_specification';
    END IF;
    IF v_request.status = 'consumed' THEN
        RETURN QUERY SELECT v_request.grant_id, 'consumed'::pg_catalog.text;
        RETURN;
    END IF;
    IF v_request.status = 'revoked' THEN
        RETURN QUERY SELECT v_request.grant_id, 'revoked'::pg_catalog.text;
        RETURN;
    END IF;
    IF v_request.status = 'terminated' THEN
        RETURN QUERY SELECT v_request.grant_id, 'terminated'::pg_catalog.text;
        RETURN;
    END IF;
    IF v_request.status IS DISTINCT FROM 'issued' THEN
        RAISE EXCEPTION 'request status rejected' USING ERRCODE = 'invalid_authorization_specification';
    END IF;
    v_deadline := v_request.created_at + auth.retry_window();
    IF v_deadline <= pg_catalog.clock_timestamp() THEN
        PERFORM auth.terminate_issued_request(p_request_id, true);
        RETURN QUERY SELECT v_request.grant_id, 'terminated'::pg_catalog.text;
        RETURN;
    END IF;
    v_expires := least(p_expires_at, v_deadline);
    IF v_request.kind = 'memory' THEN
        UPDATE auth.authorization_grant AS grant_row
        SET expires_at = v_expires
        WHERE grant_row.grant_id = v_request.grant_id
          AND grant_row.expires_at <= pg_catalog.clock_timestamp();
        SELECT EXISTS (
            SELECT 1 FROM auth.authorization_grant AS grant_row WHERE grant_row.grant_id = v_request.grant_id
        ) INTO v_alive;
        IF NOT v_alive THEN
            INSERT INTO auth.authorization_grant (
                grant_id, request_id, tenant_id, actor_id, action, resource_type, resource_id, scope,
                allow_tenant_read, allow_tenant_write, thread_id, memory_id, expected_version,
                caller_proof_sha256, expires_at
            ) VALUES (
                v_request.grant_id, v_request.request_id, v_request.tenant_id, v_request.actor_id, v_request.action,
                v_request.resource_type, v_request.resource_id, v_request.scope, v_request.allow_tenant_read,
                v_request.allow_tenant_write, v_request.thread_id, v_request.memory_id, v_request.expected_version,
                v_request.caller_proof_sha256, v_expires
            );
        END IF;
    ELSIF v_request.kind = 'run' THEN
        UPDATE auth.run_grant AS grant_row
        SET expires_at = v_expires
        WHERE grant_row.grant_id = v_request.grant_id
          AND grant_row.expires_at <= pg_catalog.clock_timestamp();
        SELECT EXISTS (
            SELECT 1 FROM auth.run_grant AS grant_row WHERE grant_row.grant_id = v_request.grant_id
        ) INTO v_alive;
        IF NOT v_alive THEN
            INSERT INTO auth.run_grant (
                grant_id, request_id, tenant_id, actor_id, action, thread_id, allow_tenant_read,
                caller_proof_sha256, expires_at
            ) VALUES (
                v_request.grant_id, v_request.request_id, v_request.tenant_id, v_request.actor_id, v_request.action,
                v_request.thread_id, v_request.allow_tenant_read, v_request.caller_proof_sha256, v_expires
            );
        END IF;
    ELSIF v_request.kind = 'expire' THEN
        UPDATE auth.expire_grant AS grant_row
        SET expires_at = v_expires
        WHERE grant_row.grant_id = v_request.grant_id
          AND grant_row.expires_at <= pg_catalog.clock_timestamp();
        SELECT EXISTS (
            SELECT 1 FROM auth.expire_grant AS grant_row WHERE grant_row.grant_id = v_request.grant_id
        ) INTO v_alive;
        IF NOT v_alive THEN
            INSERT INTO auth.expire_grant (
                grant_id, request_id, tenant_id, actor_id, action, batch_limit, allow_tenant_read,
                caller_proof_sha256, expires_at
            ) VALUES (
                v_request.grant_id, v_request.request_id, v_request.tenant_id, v_request.actor_id, v_request.action,
                v_request.batch_limit, v_request.allow_tenant_read, v_request.caller_proof_sha256, v_expires
            );
        END IF;
    ELSE
        RAISE EXCEPTION 'request kind rejected' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    RETURN QUERY SELECT v_request.grant_id, 'reused'::pg_catalog.text;
END;
$finish_request$;

CREATE FUNCTION auth.lock_consumable_request(
    p_grant_id pg_catalog.uuid, p_kind pg_catalog.text
) RETURNS pg_catalog.void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $lock_request$
DECLARE
    v_status pg_catalog.text;
    v_created pg_catalog.timestamptz;
BEGIN
    SELECT request_row.status, request_row.created_at
    INTO v_status, v_created
    FROM auth.authorization_request AS request_row
    WHERE request_row.grant_id = p_grant_id AND request_row.kind = p_kind
    FOR UPDATE;
    IF NOT FOUND OR v_status IS DISTINCT FROM 'issued'
       OR v_created + auth.retry_window() <= pg_catalog.clock_timestamp() THEN
        RAISE EXCEPTION 'grant not consumable' USING ERRCODE = 'invalid_authorization_specification';
    END IF;
END;
$lock_request$;

CREATE FUNCTION auth.mark_request_consumed(
    p_grant_id pg_catalog.uuid, p_kind pg_catalog.text
) RETURNS pg_catalog.void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $mark_consumed$
DECLARE
    v_status pg_catalog.text;
    v_created pg_catalog.timestamptz;
BEGIN
    SELECT request_row.status, request_row.created_at
    INTO v_status, v_created
    FROM auth.authorization_request AS request_row
    WHERE request_row.grant_id = p_grant_id AND request_row.kind = p_kind
    FOR UPDATE;
    IF NOT FOUND OR v_status IS DISTINCT FROM 'issued'
       OR v_created + auth.retry_window() <= pg_catalog.clock_timestamp() THEN
        RAISE EXCEPTION 'grant not consumable' USING ERRCODE = 'invalid_authorization_specification';
    END IF;
    UPDATE auth.authorization_request
    SET status = 'consumed'
    WHERE grant_id = p_grant_id AND kind = p_kind AND status = 'issued';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'grant not consumable' USING ERRCODE = 'invalid_authorization_specification';
    END IF;
END;
$mark_consumed$;

CREATE FUNCTION auth.revoke_unconsumed_grant(p_grant_id pg_catalog.uuid)
RETURNS pg_catalog.bool
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $revoke_grant$
DECLARE
    v_request pg_catalog.text;
    v_status pg_catalog.text;
BEGIN
    IF p_grant_id IS NULL THEN
        RAISE EXCEPTION 'grant_id required' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    SELECT request_row.request_id, request_row.status
    INTO v_request, v_status
    FROM auth.authorization_request AS request_row
    WHERE request_row.grant_id = p_grant_id
    FOR UPDATE;
    IF NOT FOUND OR v_status IS DISTINCT FROM 'issued' THEN
        RETURN false;
    END IF;
    IF EXISTS (
        SELECT 1 FROM auth.transaction_context AS ctx WHERE ctx.grant_id = p_grant_id
    ) OR EXISTS (
        SELECT 1 FROM auth.run_authorization AS run WHERE run.request_id = v_request
    ) THEN
        RETURN false;
    END IF;
    DELETE FROM auth.authorization_grant WHERE grant_id = p_grant_id;
    DELETE FROM auth.run_grant WHERE grant_id = p_grant_id;
    DELETE FROM auth.expire_grant WHERE grant_id = p_grant_id;
    UPDATE auth.authorization_request
    SET status = 'revoked', revoked_at = pg_catalog.clock_timestamp()
    WHERE request_id = v_request AND status = 'issued';
    RETURN FOUND;
END;
$revoke_grant$;

CREATE FUNCTION auth.memory_claim_allowed(
    p_action pg_catalog.text, p_scope pg_catalog.text, p_read pg_catalog.bool,
    p_write pg_catalog.bool, p_memory pg_catalog.uuid, p_version pg_catalog.int4
) RETURNS pg_catalog.bool
LANGUAGE sql IMMUTABLE SECURITY DEFINER SET search_path = pg_catalog
AS $allowed$
    SELECT CASE p_action
        WHEN 'memory_create_user' THEN p_scope = 'user' AND NOT p_read AND NOT p_write AND p_memory IS NULL AND p_version IS NULL
        WHEN 'memory_create_tenant' THEN p_scope = 'tenant' AND p_write AND p_memory IS NULL AND p_version IS NULL
        WHEN 'memory_list_user' THEN p_scope = 'user' AND NOT p_read AND NOT p_write AND p_memory IS NULL AND p_version IS NULL
        WHEN 'memory_list_tenant' THEN p_scope = 'tenant' AND p_read AND NOT p_write AND p_memory IS NULL AND p_version IS NULL
        WHEN 'memory_list_visible' THEN p_scope IS NULL AND p_read AND NOT p_write AND p_memory IS NULL AND p_version IS NULL
        WHEN 'memory_get' THEN p_scope IS NULL AND NOT p_write AND p_memory IS NOT NULL AND p_version IS NULL
        WHEN 'memory_update' THEN p_scope IS NULL AND p_memory IS NOT NULL AND p_version IS NOT NULL AND p_version >= 1
        WHEN 'memory_archive' THEN p_scope IS NULL AND p_memory IS NOT NULL AND p_version IS NOT NULL AND p_version >= 1
        WHEN 'memory_delete' THEN p_scope IS NULL AND p_memory IS NOT NULL AND p_version IS NOT NULL AND p_version >= 1
        ELSE false
    END;
$allowed$;

CREATE FUNCTION auth.run_claim_allowed(
    p_action pg_catalog.text, p_thread pg_catalog.text, p_read pg_catalog.bool
) RETURNS pg_catalog.bool
LANGUAGE sql IMMUTABLE SECURITY DEFINER SET search_path = pg_catalog
AS $runok$
    SELECT p_action IN ('knowledge_qa_stream', 'knowledge_qa_history')
       AND p_thread IS NOT NULL AND length(p_thread) > 0 AND p_read IS NOT NULL;
$runok$;

CREATE FUNCTION auth.caller_proof_digest(p_proof pg_catalog.text)
RETURNS pg_catalog.text
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog
AS $proof$
    SELECT CASE
        WHEN p_proof IS NULL
          OR pg_catalog.length(p_proof) < 43
          OR pg_catalog.length(p_proof) > 128
          OR p_proof !~ '^[A-Za-z0-9_-]+$'
        THEN NULL::pg_catalog.text
        ELSE pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(p_proof, 'UTF8')), 'hex')
    END;
$proof$;

CREATE FUNCTION auth.issue_memory_grant(
    p_grant_id pg_catalog.uuid, p_request_id pg_catalog.text, p_tenant_id pg_catalog.uuid,
    p_actor_id pg_catalog.uuid, p_action pg_catalog.text, p_resource_type pg_catalog.text,
    p_resource_id pg_catalog.uuid, p_scope pg_catalog.text, p_allow_tenant_read pg_catalog.bool,
    p_allow_tenant_write pg_catalog.bool, p_thread_id pg_catalog.text, p_memory_id pg_catalog.uuid,
    p_expected_version pg_catalog.int4, p_expires_at pg_catalog.timestamptz,
    p_caller_proof pg_catalog.text
) RETURNS TABLE (grant_id pg_catalog.uuid, outcome pg_catalog.text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $issue_memory$
DECLARE
    v_existing auth.authorization_request%ROWTYPE;
    v_proof pg_catalog.text := auth.caller_proof_digest(p_caller_proof);
BEGIN
    IF p_grant_id IS NULL OR p_request_id IS NULL OR length(p_request_id) < 1 OR length(p_request_id) > 128
       OR p_tenant_id IS NULL OR p_actor_id IS NULL OR p_resource_type IS DISTINCT FROM 'memory'
       OR p_expires_at IS NULL OR p_expires_at <= pg_catalog.clock_timestamp()
       OR p_expires_at > pg_catalog.clock_timestamp() + interval '3 minutes'
       OR v_proof IS NULL
       OR NOT auth.memory_claim_allowed(
            p_action, p_scope, p_allow_tenant_read, p_allow_tenant_write, p_memory_id, p_expected_version
       ) THEN
        RAISE EXCEPTION 'memory grant rejected' USING ERRCODE = 'invalid_parameter_value';
    END IF;

    SELECT * INTO v_existing FROM auth.authorization_request WHERE request_id = p_request_id FOR UPDATE;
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
           OR v_existing.expected_version IS DISTINCT FROM p_expected_version
           OR v_existing.caller_proof_sha256 IS DISTINCT FROM v_proof
           OR v_existing.batch_limit IS NOT NULL THEN
            RAISE EXCEPTION 'request claims differ' USING ERRCODE = 'unique_violation';
        END IF;
        RETURN QUERY SELECT * FROM auth.finish_existing_request(p_request_id, p_expires_at);
        RETURN;
    END IF;

    BEGIN
        INSERT INTO auth.authorization_request (
            request_id, kind, grant_id, tenant_id, actor_id, action, resource_type, resource_id,
            scope, allow_tenant_read, allow_tenant_write, thread_id, memory_id, expected_version,
            batch_limit, caller_proof_sha256
        ) VALUES (
            p_request_id, 'memory', p_grant_id, p_tenant_id, p_actor_id, p_action, p_resource_type, p_resource_id,
            p_scope, p_allow_tenant_read, p_allow_tenant_write, p_thread_id, p_memory_id, p_expected_version,
            NULL, v_proof
        );
        INSERT INTO auth.authorization_grant (
            grant_id, request_id, tenant_id, actor_id, action, resource_type, resource_id, scope,
            allow_tenant_read, allow_tenant_write, thread_id, memory_id, expected_version,
            caller_proof_sha256, expires_at
        ) VALUES (
            p_grant_id, p_request_id, p_tenant_id, p_actor_id, p_action, p_resource_type, p_resource_id, p_scope,
            p_allow_tenant_read, p_allow_tenant_write, p_thread_id, p_memory_id, p_expected_version,
            v_proof, p_expires_at
        );
        RETURN QUERY SELECT p_grant_id, 'issued'::pg_catalog.text;
    EXCEPTION WHEN unique_violation THEN
        SELECT * INTO v_existing FROM auth.authorization_request WHERE request_id = p_request_id FOR UPDATE;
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
           OR v_existing.expected_version IS DISTINCT FROM p_expected_version
           OR v_existing.caller_proof_sha256 IS DISTINCT FROM v_proof
           OR v_existing.batch_limit IS NOT NULL THEN
            RAISE EXCEPTION 'request claims differ' USING ERRCODE = 'unique_violation';
        END IF;
        RETURN QUERY SELECT * FROM auth.finish_existing_request(p_request_id, p_expires_at);
    END;
END;
$issue_memory$;

CREATE FUNCTION auth.issue_run_grant(
    p_grant_id pg_catalog.uuid, p_request_id pg_catalog.text, p_tenant_id pg_catalog.uuid,
    p_actor_id pg_catalog.uuid, p_action pg_catalog.text, p_thread_id pg_catalog.text,
    p_allow_tenant_read pg_catalog.bool, p_expires_at pg_catalog.timestamptz,
    p_caller_proof pg_catalog.text
) RETURNS TABLE (grant_id pg_catalog.uuid, outcome pg_catalog.text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $issue_run$
DECLARE
    v_existing auth.authorization_request%ROWTYPE;
    v_proof pg_catalog.text := auth.caller_proof_digest(p_caller_proof);
BEGIN
    IF p_grant_id IS NULL OR p_request_id IS NULL OR length(p_request_id) < 1 OR length(p_request_id) > 128
       OR p_tenant_id IS NULL OR p_actor_id IS NULL
       OR p_expires_at IS NULL OR p_expires_at <= pg_catalog.clock_timestamp()
       OR p_expires_at > pg_catalog.clock_timestamp() + interval '3 minutes'
       OR v_proof IS NULL
       OR NOT auth.run_claim_allowed(p_action, p_thread_id, p_allow_tenant_read) THEN
        RAISE EXCEPTION 'run grant rejected' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    SELECT * INTO v_existing FROM auth.authorization_request WHERE request_id = p_request_id FOR UPDATE;
    IF FOUND THEN
        IF v_existing.kind IS DISTINCT FROM 'run'
           OR v_existing.tenant_id IS DISTINCT FROM p_tenant_id
           OR v_existing.actor_id IS DISTINCT FROM p_actor_id
           OR v_existing.action IS DISTINCT FROM p_action
           OR v_existing.thread_id IS DISTINCT FROM p_thread_id
           OR v_existing.allow_tenant_read IS DISTINCT FROM p_allow_tenant_read
           OR v_existing.allow_tenant_write IS DISTINCT FROM false
           OR v_existing.caller_proof_sha256 IS DISTINCT FROM v_proof THEN
            RAISE EXCEPTION 'request claims differ' USING ERRCODE = 'unique_violation';
        END IF;
        RETURN QUERY SELECT * FROM auth.finish_existing_request(p_request_id, p_expires_at);
        RETURN;
    END IF;
    BEGIN
        INSERT INTO auth.authorization_request (
            request_id, kind, grant_id, tenant_id, actor_id, action, resource_type,
            scope, allow_tenant_read, allow_tenant_write, thread_id, memory_id, expected_version,
            batch_limit, caller_proof_sha256
        ) VALUES (
            p_request_id, 'run', p_grant_id, p_tenant_id, p_actor_id, p_action, 'knowledge',
            NULL, p_allow_tenant_read, false, p_thread_id, NULL, NULL, NULL, v_proof
        );
        INSERT INTO auth.run_grant (
            grant_id, request_id, tenant_id, actor_id, action, thread_id, allow_tenant_read,
            caller_proof_sha256, expires_at
        ) VALUES (
            p_grant_id, p_request_id, p_tenant_id, p_actor_id, p_action, p_thread_id,
            p_allow_tenant_read, v_proof, p_expires_at
        );
        RETURN QUERY SELECT p_grant_id, 'issued'::pg_catalog.text;
    EXCEPTION WHEN unique_violation THEN
        SELECT * INTO v_existing FROM auth.authorization_request WHERE request_id = p_request_id FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'grant id already used' USING ERRCODE = 'unique_violation';
        END IF;
        IF v_existing.kind IS DISTINCT FROM 'run'
           OR v_existing.tenant_id IS DISTINCT FROM p_tenant_id
           OR v_existing.actor_id IS DISTINCT FROM p_actor_id
           OR v_existing.action IS DISTINCT FROM p_action
           OR v_existing.thread_id IS DISTINCT FROM p_thread_id
           OR v_existing.allow_tenant_read IS DISTINCT FROM p_allow_tenant_read
           OR v_existing.allow_tenant_write IS DISTINCT FROM false
           OR v_existing.caller_proof_sha256 IS DISTINCT FROM v_proof THEN
            RAISE EXCEPTION 'request claims differ' USING ERRCODE = 'unique_violation';
        END IF;
        RETURN QUERY SELECT * FROM auth.finish_existing_request(p_request_id, p_expires_at);
    END;
END;
$issue_run$;

CREATE FUNCTION auth.issue_expire_grant(
    p_grant_id pg_catalog.uuid, p_request_id pg_catalog.text, p_tenant_id pg_catalog.uuid,
    p_actor_id pg_catalog.uuid, p_batch_limit pg_catalog.int4, p_expires_at pg_catalog.timestamptz,
    p_caller_proof pg_catalog.text
) RETURNS TABLE (grant_id pg_catalog.uuid, outcome pg_catalog.text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $issue_expire$
DECLARE
    v_existing auth.authorization_request%ROWTYPE;
    v_proof pg_catalog.text := auth.caller_proof_digest(p_caller_proof);
BEGIN
    IF p_grant_id IS NULL OR p_request_id IS NULL OR length(p_request_id) < 1 OR length(p_request_id) > 128
       OR p_tenant_id IS NULL
       OR p_actor_id IS DISTINCT FROM auth.maintenance_actor()
       OR p_batch_limit IS NULL OR p_batch_limit < 1 OR p_batch_limit > 100
       OR p_expires_at IS NULL OR p_expires_at <= pg_catalog.clock_timestamp()
       OR p_expires_at > pg_catalog.clock_timestamp() + interval '3 minutes'
       OR v_proof IS NULL THEN
        RAISE EXCEPTION 'expire grant rejected' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    SELECT * INTO v_existing FROM auth.authorization_request WHERE request_id = p_request_id FOR UPDATE;
    IF FOUND THEN
        IF v_existing.kind IS DISTINCT FROM 'expire'
           OR v_existing.tenant_id IS DISTINCT FROM p_tenant_id
           OR v_existing.actor_id IS DISTINCT FROM p_actor_id
           OR v_existing.batch_limit IS DISTINCT FROM p_batch_limit
           OR v_existing.allow_tenant_read IS DISTINCT FROM false
           OR v_existing.allow_tenant_write IS DISTINCT FROM false
           OR v_existing.caller_proof_sha256 IS DISTINCT FROM v_proof THEN
            RAISE EXCEPTION 'request claims differ' USING ERRCODE = 'unique_violation';
        END IF;
        RETURN QUERY SELECT * FROM auth.finish_existing_request(p_request_id, p_expires_at);
        RETURN;
    END IF;
    BEGIN
        INSERT INTO auth.authorization_request (
            request_id, kind, grant_id, tenant_id, actor_id, action, resource_type,
            scope, allow_tenant_read, allow_tenant_write, thread_id, memory_id, expected_version,
            batch_limit, caller_proof_sha256
        ) VALUES (
            p_request_id, 'expire', p_grant_id, p_tenant_id, p_actor_id, 'memory_expire_due', 'memory',
            NULL, false, false, NULL, NULL, NULL, p_batch_limit, v_proof
        );
        INSERT INTO auth.expire_grant (
            grant_id, request_id, tenant_id, actor_id, action, batch_limit, allow_tenant_read,
            caller_proof_sha256, expires_at
        ) VALUES (
            p_grant_id, p_request_id, p_tenant_id, p_actor_id, 'memory_expire_due', p_batch_limit,
            false, v_proof, p_expires_at
        );
        RETURN QUERY SELECT p_grant_id, 'issued'::pg_catalog.text;
    EXCEPTION WHEN unique_violation THEN
        SELECT * INTO v_existing FROM auth.authorization_request WHERE request_id = p_request_id FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'grant id already used' USING ERRCODE = 'unique_violation';
        END IF;
        IF v_existing.kind IS DISTINCT FROM 'expire'
           OR v_existing.tenant_id IS DISTINCT FROM p_tenant_id
           OR v_existing.actor_id IS DISTINCT FROM p_actor_id
           OR v_existing.batch_limit IS DISTINCT FROM p_batch_limit
           OR v_existing.caller_proof_sha256 IS DISTINCT FROM v_proof THEN
            RAISE EXCEPTION 'request claims differ' USING ERRCODE = 'unique_violation';
        END IF;
        RETURN QUERY SELECT * FROM auth.finish_existing_request(p_request_id, p_expires_at);
    END;
END;
$issue_expire$;

CREATE FUNCTION auth.current_context()
RETURNS TABLE (
    xact_id pg_catalog.xid8, grant_id pg_catalog.uuid, run_id pg_catalog.uuid,
    tenant_id pg_catalog.uuid, actor_id pg_catalog.uuid, action pg_catalog.text,
    resource_type pg_catalog.text, resource_id pg_catalog.uuid, scope pg_catalog.text,
    allow_tenant_read pg_catalog.bool, allow_tenant_write pg_catalog.bool,
    thread_id pg_catalog.text, memory_id pg_catalog.uuid, expected_version pg_catalog.int4,
    batch_limit pg_catalog.int4
)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $ctx$
    SELECT ctx.xact_id, ctx.grant_id, ctx.run_id, ctx.tenant_id, ctx.actor_id, ctx.action,
           ctx.resource_type, ctx.resource_id, ctx.scope, ctx.allow_tenant_read, ctx.allow_tenant_write,
           ctx.thread_id, ctx.memory_id, ctx.expected_version, ctx.batch_limit
    FROM auth.transaction_context AS ctx
    LEFT JOIN auth.run_authorization AS run ON run.run_id = ctx.run_id
    WHERE ctx.xact_id = pg_catalog.pg_current_xact_id()
      AND (
          ctx.run_id IS NULL
          OR (
              run.run_id IS NOT NULL AND run.revoked_at IS NULL
              AND run.expires_at > pg_catalog.clock_timestamp()
              AND run.allow_tenant_write = false
              AND run.thread_id = ctx.thread_id
              AND run.tenant_id = ctx.tenant_id
              AND run.actor_id = ctx.actor_id
          )
      );
$ctx$;

CREATE FUNCTION auth.consume_grant(p_grant_id pg_catalog.uuid, p_caller_proof pg_catalog.text)
RETURNS TABLE (grant_id pg_catalog.uuid, action pg_catalog.text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $consume$
DECLARE
    v_xact pg_catalog.xid8 := pg_catalog.pg_current_xact_id();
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
    IF EXISTS (SELECT 1 FROM auth.transaction_context WHERE xact_id = v_xact) THEN
        RAISE EXCEPTION 'transaction already bound' USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;
    PERFORM auth.lock_consumable_request(p_grant_id, 'memory');
    IF auth.caller_proof_digest(p_caller_proof) IS DISTINCT FROM (
        SELECT grant_row.caller_proof_sha256
        FROM auth.authorization_grant AS grant_row
        WHERE grant_row.grant_id = p_grant_id
    ) THEN
        RAISE EXCEPTION 'grant not consumable' USING ERRCODE = 'invalid_authorization_specification';
    END IF;
    DELETE FROM auth.authorization_grant AS grant_row
    WHERE grant_row.grant_id = p_grant_id AND grant_row.expires_at > pg_catalog.clock_timestamp()
    RETURNING grant_row.request_id, grant_row.tenant_id, grant_row.actor_id, grant_row.action,
              grant_row.resource_type, grant_row.resource_id, grant_row.scope,
              grant_row.allow_tenant_read, grant_row.allow_tenant_write, grant_row.thread_id,
              grant_row.memory_id, grant_row.expected_version
    INTO v_request, v_tenant, v_actor, v_action, v_resource_type, v_resource_id, v_scope,
         v_read, v_write, v_thread, v_memory, v_version;
    IF NOT FOUND OR v_resource_type IS DISTINCT FROM 'memory'
       OR NOT auth.memory_claim_allowed(v_action, v_scope, v_read, v_write, v_memory, v_version)
       OR NOT EXISTS (
            SELECT 1 FROM auth.authorization_request AS request_row
            WHERE request_row.grant_id = p_grant_id AND request_row.kind = 'memory'
              AND request_row.request_id IS NOT DISTINCT FROM v_request
              AND request_row.tenant_id IS NOT DISTINCT FROM v_tenant
              AND request_row.actor_id IS NOT DISTINCT FROM v_actor
              AND request_row.action IS NOT DISTINCT FROM v_action
       ) THEN
        RAISE EXCEPTION 'grant not consumable' USING ERRCODE = 'invalid_authorization_specification';
    END IF;
    PERFORM auth.mark_request_consumed(p_grant_id, 'memory');
    INSERT INTO auth.transaction_context (
        xact_id, grant_id, run_id, tenant_id, actor_id, action, resource_type, resource_id,
        scope, allow_tenant_read, allow_tenant_write, thread_id, memory_id, expected_version,
        batch_limit, consumed_at
    ) VALUES (
        v_xact, p_grant_id, NULL, v_tenant, v_actor, v_action, 'memory', v_resource_id,
        v_scope, v_read, v_write, v_thread, v_memory, v_version, NULL, pg_catalog.clock_timestamp()
    );
    RETURN QUERY SELECT p_grant_id, v_action;
END;
$consume$;

CREATE FUNCTION auth.consume_run_grant(p_grant_id pg_catalog.uuid, p_caller_proof pg_catalog.text)
RETURNS TABLE (run_id pg_catalog.uuid, thread_id pg_catalog.text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $consume_run$
DECLARE
    v_xact pg_catalog.xid8 := pg_catalog.pg_current_xact_id();
    v_run pg_catalog.uuid;
    v_request pg_catalog.text;
    v_tenant pg_catalog.uuid;
    v_actor pg_catalog.uuid;
    v_action pg_catalog.text;
    v_thread pg_catalog.text;
    v_read pg_catalog.bool;
    v_write pg_catalog.bool;
BEGIN
    IF EXISTS (SELECT 1 FROM auth.transaction_context WHERE xact_id = v_xact) THEN
        RAISE EXCEPTION 'transaction already bound' USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;
    PERFORM auth.lock_consumable_request(p_grant_id, 'run');
    IF auth.caller_proof_digest(p_caller_proof) IS DISTINCT FROM (
        SELECT grant_row.caller_proof_sha256
        FROM auth.run_grant AS grant_row
        WHERE grant_row.grant_id = p_grant_id
    ) THEN
        RAISE EXCEPTION 'grant not consumable' USING ERRCODE = 'invalid_authorization_specification';
    END IF;
    DELETE FROM auth.run_grant AS grant_row
    WHERE grant_row.grant_id = p_grant_id AND grant_row.expires_at > pg_catalog.clock_timestamp()
    RETURNING grant_row.request_id, grant_row.tenant_id, grant_row.actor_id, grant_row.action,
              grant_row.thread_id, grant_row.allow_tenant_read, grant_row.allow_tenant_write
    INTO v_request, v_tenant, v_actor, v_action, v_thread, v_read, v_write;
    IF NOT FOUND OR v_write IS DISTINCT FROM false
       OR NOT auth.run_claim_allowed(v_action, v_thread, v_read)
       OR NOT EXISTS (
            SELECT 1 FROM auth.authorization_request AS request_row
            WHERE request_row.grant_id = p_grant_id AND request_row.kind = 'run'
              AND request_row.request_id IS NOT DISTINCT FROM v_request
              AND request_row.action IS NOT DISTINCT FROM v_action
       ) THEN
        RAISE EXCEPTION 'grant not consumable' USING ERRCODE = 'invalid_authorization_specification';
    END IF;
    PERFORM auth.mark_request_consumed(p_grant_id, 'run');
    v_run := pg_catalog.gen_random_uuid();
    INSERT INTO auth.run_authorization (
        run_id, request_id, grant_id, tenant_id, actor_id, action, thread_id,
        allow_tenant_read, issued_at, expires_at, created_xact
    ) VALUES (
        v_run, v_request, p_grant_id, v_tenant, v_actor, v_action, v_thread,
        v_read, pg_catalog.clock_timestamp(), pg_catalog.clock_timestamp() + interval '15 minutes', v_xact
    );
    UPDATE auth.authorization_request SET run_id = v_run WHERE grant_id = p_grant_id AND kind = 'run';
    INSERT INTO auth.transaction_context (
        xact_id, grant_id, run_id, tenant_id, actor_id, action, resource_type,
        allow_tenant_read, allow_tenant_write, thread_id, batch_limit, consumed_at
    ) VALUES (
        v_xact, p_grant_id, v_run, v_tenant, v_actor, v_action, 'knowledge',
        v_read, false, v_thread, NULL, pg_catalog.clock_timestamp()
    );
    RETURN QUERY SELECT v_run, v_thread;
END;
$consume_run$;

CREATE FUNCTION auth.attach_run(p_run_id pg_catalog.uuid)
RETURNS TABLE (run_id pg_catalog.uuid, thread_id pg_catalog.text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $attach$
DECLARE
    v_xact pg_catalog.xid8 := pg_catalog.pg_current_xact_id();
    v_bound pg_catalog.uuid;
    v_thread pg_catalog.text;
    v_grant pg_catalog.uuid;
    v_tenant pg_catalog.uuid;
    v_actor pg_catalog.uuid;
    v_action pg_catalog.text;
    v_read pg_catalog.bool;
BEGIN
    IF p_run_id IS NULL THEN
        RAISE EXCEPTION 'run_id required' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    SELECT ctx.run_id, ctx.thread_id INTO v_bound, v_thread
    FROM auth.transaction_context AS ctx
    WHERE ctx.xact_id = v_xact;
    IF FOUND THEN
        IF v_bound IS DISTINCT FROM p_run_id THEN
            RAISE EXCEPTION 'transaction already bound' USING ERRCODE = 'object_not_in_prerequisite_state';
        END IF;
        RETURN QUERY SELECT p_run_id, v_thread;
        RETURN;
    END IF;
    SELECT run_row.grant_id, run_row.tenant_id, run_row.actor_id, run_row.action, run_row.thread_id, run_row.allow_tenant_read
    INTO v_grant, v_tenant, v_actor, v_action, v_thread, v_read
    FROM auth.run_authorization AS run_row
    WHERE run_row.run_id = p_run_id AND run_row.revoked_at IS NULL
      AND run_row.expires_at > pg_catalog.clock_timestamp()
      AND run_row.allow_tenant_write = false
      AND length(run_row.thread_id) > 0;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'run not attachable' USING ERRCODE = 'invalid_authorization_specification';
    END IF;
    INSERT INTO auth.transaction_context (
        xact_id, grant_id, run_id, tenant_id, actor_id, action, resource_type,
        allow_tenant_read, allow_tenant_write, thread_id, batch_limit, consumed_at
    ) VALUES (
        v_xact, v_grant, p_run_id, v_tenant, v_actor, v_action, 'knowledge',
        v_read, false, v_thread, NULL, pg_catalog.clock_timestamp()
    );
    RETURN QUERY SELECT p_run_id, v_thread;
END;
$attach$;

CREATE FUNCTION auth.revoke_run(p_run_id pg_catalog.uuid)
RETURNS pg_catalog.bool
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $revoke$
BEGIN
    UPDATE auth.run_authorization
    SET revoked_at = pg_catalog.clock_timestamp()
    WHERE run_id = p_run_id AND revoked_at IS NULL;
    RETURN FOUND;
END;
$revoke$;

CREATE FUNCTION auth.consume_expire_grant(p_grant_id pg_catalog.uuid, p_caller_proof pg_catalog.text)
RETURNS pg_catalog.uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $consume_expire$
DECLARE
    v_xact pg_catalog.xid8 := pg_catalog.pg_current_xact_id();
    v_request pg_catalog.text;
    v_tenant pg_catalog.uuid;
    v_actor pg_catalog.uuid;
    v_batch pg_catalog.int4;
    v_read pg_catalog.bool;
    v_write pg_catalog.bool;
BEGIN
    IF EXISTS (SELECT 1 FROM auth.transaction_context WHERE xact_id = v_xact) THEN
        RAISE EXCEPTION 'transaction already bound' USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;
    PERFORM auth.lock_consumable_request(p_grant_id, 'expire');
    IF auth.caller_proof_digest(p_caller_proof) IS DISTINCT FROM (
        SELECT grant_row.caller_proof_sha256
        FROM auth.expire_grant AS grant_row
        WHERE grant_row.grant_id = p_grant_id
    ) THEN
        RAISE EXCEPTION 'grant not consumable' USING ERRCODE = 'invalid_authorization_specification';
    END IF;
    DELETE FROM auth.expire_grant AS grant_row
    WHERE grant_row.grant_id = p_grant_id AND grant_row.expires_at > pg_catalog.clock_timestamp()
    RETURNING grant_row.request_id, grant_row.tenant_id, grant_row.actor_id, grant_row.batch_limit,
              grant_row.allow_tenant_read, grant_row.allow_tenant_write
    INTO v_request, v_tenant, v_actor, v_batch, v_read, v_write;
    IF NOT FOUND OR v_read IS DISTINCT FROM false OR v_write IS DISTINCT FROM false
       OR v_actor IS DISTINCT FROM auth.maintenance_actor()
       OR v_batch IS NULL OR v_batch < 1 OR v_batch > 100
       OR NOT EXISTS (
            SELECT 1 FROM auth.authorization_request AS request_row
            WHERE request_row.grant_id = p_grant_id AND request_row.kind = 'expire'
              AND request_row.batch_limit IS NOT DISTINCT FROM v_batch
              AND request_row.tenant_id IS NOT DISTINCT FROM v_tenant
              AND request_row.allow_tenant_read = false
              AND request_row.allow_tenant_write = false
       ) THEN
        RAISE EXCEPTION 'grant not consumable' USING ERRCODE = 'invalid_authorization_specification';
    END IF;
    PERFORM auth.mark_request_consumed(p_grant_id, 'expire');
    INSERT INTO auth.transaction_context (
        xact_id, grant_id, tenant_id, actor_id, action, resource_type,
        allow_tenant_read, allow_tenant_write, batch_limit, consumed_at
    ) VALUES (
        v_xact, p_grant_id, v_tenant, v_actor, 'memory_expire_due', 'memory',
        false, false, v_batch, pg_catalog.clock_timestamp()
    );
    RETURN p_grant_id;
END;
$consume_expire$;

CREATE FUNCTION auth.claim_expire_slot()
RETURNS pg_catalog.void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $slot$
BEGIN
    UPDATE auth.transaction_context AS ctx
    SET applied = ctx.applied + 1
    WHERE ctx.xact_id = pg_catalog.pg_current_xact_id()
      AND ctx.action = 'memory_expire_due'
      AND ctx.applied < ctx.batch_limit;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'expire batch exceeded' USING ERRCODE = 'insufficient_privilege';
    END IF;
END;
$slot$;

CREATE FUNCTION auth.cleanup_expired_grants()
RETURNS pg_catalog.int4
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $clean_grants$
DECLARE
    v_count pg_catalog.int4 := 0;
    v_step pg_catalog.int4;
    v_id pg_catalog.text;
BEGIN
    -- Only requests past the retry window are terminated. Expired grants inside
    -- that window stay in place so the same request_id can refresh.
    FOR v_id IN
        SELECT request_row.request_id
        FROM auth.authorization_request AS request_row
        WHERE request_row.status = 'issued'
          AND request_row.created_at + auth.retry_window() <= pg_catalog.clock_timestamp()
        ORDER BY request_row.created_at, request_row.request_id
        LIMIT 500
        FOR UPDATE SKIP LOCKED
    LOOP
        v_step := auth.terminate_issued_request(v_id, false);
        v_count := v_count + v_step;
    END LOOP;

    WITH doomed AS (
        SELECT grant_row.grant_id
        FROM auth.authorization_grant AS grant_row
        JOIN auth.authorization_request AS request_row ON request_row.request_id = grant_row.request_id
        WHERE grant_row.expires_at <= pg_catalog.clock_timestamp()
          AND request_row.status IN ('terminated', 'revoked', 'consumed')
          AND NOT EXISTS (
              SELECT 1 FROM auth.transaction_context AS ctx WHERE ctx.grant_id = grant_row.grant_id
          )
          AND NOT EXISTS (
              SELECT 1 FROM auth.run_authorization AS run WHERE run.request_id = request_row.request_id
          )
        ORDER BY grant_row.expires_at, grant_row.grant_id
        LIMIT 500
        FOR UPDATE OF grant_row SKIP LOCKED
    )
    DELETE FROM auth.authorization_grant AS grant_row
    USING doomed
    WHERE grant_row.grant_id = doomed.grant_id;
    GET DIAGNOSTICS v_step = ROW_COUNT;
    v_count := v_count + v_step;

    WITH doomed AS (
        SELECT grant_row.grant_id
        FROM auth.run_grant AS grant_row
        JOIN auth.authorization_request AS request_row ON request_row.request_id = grant_row.request_id
        WHERE grant_row.expires_at <= pg_catalog.clock_timestamp()
          AND request_row.status IN ('terminated', 'revoked', 'consumed')
          AND NOT EXISTS (
              SELECT 1 FROM auth.transaction_context AS ctx WHERE ctx.grant_id = grant_row.grant_id
          )
          AND NOT EXISTS (
              SELECT 1 FROM auth.run_authorization AS run WHERE run.request_id = request_row.request_id
          )
        ORDER BY grant_row.expires_at, grant_row.grant_id
        LIMIT 500
        FOR UPDATE OF grant_row SKIP LOCKED
    )
    DELETE FROM auth.run_grant AS grant_row
    USING doomed
    WHERE grant_row.grant_id = doomed.grant_id;
    GET DIAGNOSTICS v_step = ROW_COUNT;
    v_count := v_count + v_step;

    WITH doomed AS (
        SELECT grant_row.grant_id
        FROM auth.expire_grant AS grant_row
        JOIN auth.authorization_request AS request_row ON request_row.request_id = grant_row.request_id
        WHERE grant_row.expires_at <= pg_catalog.clock_timestamp()
          AND request_row.status IN ('terminated', 'revoked', 'consumed')
          AND NOT EXISTS (
              SELECT 1 FROM auth.transaction_context AS ctx WHERE ctx.grant_id = grant_row.grant_id
          )
        ORDER BY grant_row.expires_at, grant_row.grant_id
        LIMIT 500
        FOR UPDATE OF grant_row SKIP LOCKED
    )
    DELETE FROM auth.expire_grant AS grant_row
    USING doomed
    WHERE grant_row.grant_id = doomed.grant_id;
    GET DIAGNOSTICS v_step = ROW_COUNT;
    v_count := v_count + v_step;
    RETURN v_count;
END;
$clean_grants$;

CREATE FUNCTION auth.cleanup_finished_contexts()
RETURNS pg_catalog.int4
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
SET statement_timeout = '2s'
AS $clean_ctx$
DECLARE
    v_count pg_catalog.int4;
    v_current pg_catalog.xid8;
    v_xmin pg_catalog.xid8;
BEGIN
    -- A context row is eligible only after its transaction is finished.
    -- xmin is the oldest transaction id still running in this snapshot, so
    -- every id below it has committed or aborted. The current transaction is
    -- excluded as well. There is no extra age delay: this table is the
    -- binding for one transaction, and memory_audit keeps the business
    -- history. Rows are removed 500 at a time, oldest consumed_at first.
    -- SKIP LOCKED lets a concurrent cleanup or a lock holder keep its row
    -- for the next call. This statement does not update grant or memory rows.
    -- The function statement_timeout is 2 seconds. A timeout aborts this
    -- statement, so the caller must run it in its own transaction and retry.
    v_current := pg_catalog.pg_current_xact_id();
    v_xmin := pg_catalog.pg_snapshot_xmin(pg_catalog.pg_current_snapshot());
    WITH doomed AS (
        SELECT ctx.xact_id
        FROM auth.transaction_context AS ctx
        WHERE ctx.xact_id <> v_current
          AND ctx.xact_id < v_xmin
          AND ctx.consumed_at <= pg_catalog.clock_timestamp() - interval '0 seconds'
        ORDER BY ctx.consumed_at, ctx.xact_id
        LIMIT 500
        FOR UPDATE SKIP LOCKED
    )
    DELETE FROM auth.transaction_context AS ctx
    USING doomed
    WHERE ctx.xact_id = doomed.xact_id;
    GET DIAGNOSTICS v_count = ROW_COUNT;
    RETURN v_count;
END;
$clean_ctx$;

CREATE FUNCTION auth.cleanup_finished_runs()
RETURNS pg_catalog.int4
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $clean_runs$
DECLARE
    v_count pg_catalog.int4;
BEGIN
    DELETE FROM auth.run_authorization AS run
    WHERE run.expires_at < pg_catalog.clock_timestamp() - interval '1 day'
      AND NOT EXISTS (
          SELECT 1 FROM auth.transaction_context AS ctx WHERE ctx.run_id = run.run_id
      );
    GET DIAGNOSTICS v_count = ROW_COUNT;
    RETURN v_count;
END;
$clean_runs$;

CREATE FUNCTION auth.cleanup_retired_requests()
RETURNS pg_catalog.int4
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $clean_requests$
DECLARE
    v_count pg_catalog.int4;
BEGIN
    -- Issued rows stay even after 30 days. Deleting them would let the same
    -- request_id be issued again before termination is recorded.
    WITH doomed AS (
        SELECT request_row.request_id
        FROM auth.authorization_request AS request_row
        WHERE request_row.created_at < pg_catalog.clock_timestamp() - interval '30 days'
          AND request_row.status IN ('consumed', 'revoked', 'terminated')
          AND NOT EXISTS (
              SELECT 1 FROM auth.authorization_grant AS grant_row
              WHERE grant_row.request_id = request_row.request_id
          )
          AND NOT EXISTS (
              SELECT 1 FROM auth.run_grant AS grant_row
              WHERE grant_row.request_id = request_row.request_id
          )
          AND NOT EXISTS (
              SELECT 1 FROM auth.expire_grant AS grant_row
              WHERE grant_row.request_id = request_row.request_id
          )
          AND NOT EXISTS (
              SELECT 1 FROM auth.run_authorization AS run
              WHERE run.request_id = request_row.request_id
          )
          AND NOT EXISTS (
              SELECT 1 FROM auth.transaction_context AS ctx
              WHERE ctx.grant_id = request_row.grant_id
          )
        ORDER BY request_row.created_at, request_row.request_id
        LIMIT 500
        FOR UPDATE SKIP LOCKED
    )
    DELETE FROM auth.authorization_request AS request_row
    USING doomed
    WHERE request_row.request_id = doomed.request_id;
    GET DIAGNOSTICS v_count = ROW_COUNT;
    RETURN v_count;
END;
$clean_requests$;
