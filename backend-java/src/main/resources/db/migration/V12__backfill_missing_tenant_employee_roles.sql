-- Backfill missing contract_manager and approver roles for existing tenants.
-- Existing roles and role_permission rows stay unchanged.
-- Permission codes follow IdentityService, not the permission catalog as a whole.
--
-- role and role_permission use FORCE ROW LEVEL SECURITY, so the migrator
-- cannot see other tenants' rows while the policies are on. They are
-- disabled only for this backfill, then forced back on in the same migration.

DO $$
BEGIN
    IF (
        SELECT count(*)
        FROM business.permission
        WHERE code IN (
            'contract:read',
            'contract:write',
            'contract:submit',
            'approval:decide'
        )
    ) <> 4 THEN
        RAISE EXCEPTION 'required employee role permission codes are missing';
    END IF;
END $$;

ALTER TABLE business.role DISABLE ROW LEVEL SECURITY;
ALTER TABLE business.role_permission DISABLE ROW LEVEL SECURITY;

WITH missing AS (
    SELECT tenant.id AS tenant_id, wanted.code, wanted.name
    FROM business.tenant tenant
    CROSS JOIN (
        VALUES
            ('contract_manager', '合同管理员'),
            ('approver', '审批人')
    ) AS wanted(code, name)
    WHERE NOT EXISTS (
        SELECT 1
        FROM business.role existing
        WHERE existing.tenant_id = tenant.id
          AND existing.code = wanted.code
    )
),
inserted AS (
    INSERT INTO business.role (id, tenant_id, code, name)
    SELECT gen_random_uuid(), tenant_id, code, name
    FROM missing
    ON CONFLICT ON CONSTRAINT role_code_unique DO NOTHING
    RETURNING id, tenant_id, code
)
INSERT INTO business.role_permission (role_id, permission_id, tenant_id)
SELECT inserted.id, permission.id, inserted.tenant_id
FROM inserted
JOIN business.permission permission
  ON (
        (inserted.code = 'contract_manager'
            AND permission.code IN ('contract:read', 'contract:write', 'contract:submit'))
        OR (inserted.code = 'approver'
            AND permission.code IN ('contract:read', 'approval:decide'))
     )
ON CONFLICT ON CONSTRAINT role_permission_pkey DO NOTHING;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM business.tenant tenant
        CROSS JOIN (
            VALUES
                ('contract_manager'),
                ('approver')
        ) AS wanted(code)
        WHERE NOT EXISTS (
            SELECT 1
            FROM business.role existing
            WHERE existing.tenant_id = tenant.id
              AND existing.code = wanted.code
        )
    ) THEN
        RAISE EXCEPTION 'employee role backfill left a tenant without contract_manager or approver';
    END IF;
END $$;

ALTER TABLE business.role ENABLE ROW LEVEL SECURITY;
ALTER TABLE business.role FORCE ROW LEVEL SECURITY;
ALTER TABLE business.role_permission ENABLE ROW LEVEL SECURITY;
ALTER TABLE business.role_permission FORCE ROW LEVEL SECURITY;
