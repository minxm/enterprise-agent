import { Alert, Button, Select, Space, Table, Typography } from 'antd';
import { useEffect, useState } from 'react';
import {
  changeMemberRole,
  disableMember,
  listMembers,
  refreshMembersAfter,
  type EmployeeRoleCode,
  type MemberItem,
} from '../../api/members';
import { RequestError } from '../../api/request';

const ROLE_LABELS: Record<string, string> = {
  tenant_admin: '租户管理员',
  contract_manager: '合同管理员',
  approver: '审批人',
};

const STATUS_LABELS: Record<string, string> = {
  active: '启用',
  disabled: '停用',
};

export const EMPLOYEE_ROLE_OPTIONS: { value: EmployeeRoleCode; label: string }[] = [
  { value: 'contract_manager', label: '合同管理员' },
  { value: 'approver', label: '审批人' },
];

export function memberStatusLabel(status: string): string {
  return STATUS_LABELS[status] ?? status;
}

export function memberRoleLabels(member: MemberItem): string {
  return member.roles.map((role) => ROLE_LABELS[role.code] ?? role.name ?? role.code).join('、') || '—';
}

export function isTenantAdmin(member: MemberItem): boolean {
  return member.roles.some((role) => role.code === 'tenant_admin');
}

export function currentEmployeeRole(member: MemberItem): EmployeeRoleCode | undefined {
  const role = member.roles.find((item) => item.code === 'contract_manager' || item.code === 'approver');
  return role?.code === 'approver' ? 'approver' : role?.code === 'contract_manager' ? 'contract_manager' : undefined;
}

export function MembersScreen({
  allowed,
  items,
  error,
  drafts,
  onDraftRole,
  onChangeRole,
  onDisable,
}: {
  allowed: boolean;
  items: MemberItem[];
  error?: string;
  drafts?: Record<string, EmployeeRoleCode>;
  onDraftRole: (id: string, roleCode: EmployeeRoleCode) => void;
  onChangeRole: (id: string, roleCode: EmployeeRoleCode) => void;
  onDisable: (id: string) => void;
}) {
  if (!allowed) {
    return <Alert type="error" showIcon message="无权管理成员" />;
  }
  return (
    <Space direction="vertical" size={16} style={{ display: 'flex' }}>
      <Typography.Title level={4} style={{ margin: 0 }}>成员管理</Typography.Title>
      {error ? <Alert type="error" showIcon message={error} /> : null}
      <Table<MemberItem>
        rowKey="id"
        pagination={false}
        dataSource={items}
        columns={[
          { title: '登录账号', dataIndex: 'loginName' },
          { title: '姓名', dataIndex: 'displayName' },
          { title: '角色', dataIndex: 'roles', render: (_value, row) => memberRoleLabels(row) },
          { title: '账号状态', dataIndex: 'status', render: (value: string) => memberStatusLabel(value) },
          {
            title: '操作',
            dataIndex: 'id',
            render: (id: string, row) => {
              if (isTenantAdmin(row)) {
                return null;
              }
              const selected = drafts?.[id] ?? currentEmployeeRole(row) ?? 'contract_manager';
              return (
                <Space>
                  <Select
                    aria-label={`调整角色 ${row.loginName}`}
                    style={{ width: 140 }}
                    value={selected}
                    options={EMPLOYEE_ROLE_OPTIONS}
                    onChange={(value: EmployeeRoleCode) => onDraftRole(id, value)}
                  />
                  <Button onClick={() => onChangeRole(id, selected)}>调整角色</Button>
                  {row.status === 'active' ? <Button onClick={() => onDisable(id)}>停用</Button> : null}
                </Space>
              );
            },
          },
        ]}
      />
    </Space>
  );
}

export default function MembersPage() {
  const [access, setAccess] = useState<'loading' | 'ready' | 'forbidden'>('loading');
  const [items, setItems] = useState<MemberItem[]>([]);
  const [drafts, setDrafts] = useState<Record<string, EmployeeRoleCode>>({});
  const [error, setError] = useState<string>();

  const load = async () => {
    const rows = await listMembers();
    setItems(rows);
    setAccess('ready');
  };

  useEffect(() => {
    void load().catch((cause: unknown) => {
      if (cause instanceof RequestError && cause.status === 403) {
        setAccess('forbidden');
        return;
      }
      setError(cause instanceof Error ? cause.message : '成员列表加载失败');
      setAccess('ready');
    });
  }, []);

  if (access === 'loading') {
    return <Alert type="info" showIcon message="正在加载成员" />;
  }

  return (
    <MembersScreen
      allowed={access === 'ready'}
      items={items}
      error={error}
      drafts={drafts}
      onDraftRole={(id, roleCode) => {
        setDrafts((current) => ({ ...current, [id]: roleCode }));
      }}
      onChangeRole={(id, roleCode) => {
        setError(undefined);
        void refreshMembersAfter(() => changeMemberRole(id, roleCode)).then((rows) => {
          setItems(rows);
        }).catch((cause: unknown) => {
          setError(cause instanceof Error ? cause.message : '角色调整失败');
        });
      }}
      onDisable={(id) => {
        setError(undefined);
        void refreshMembersAfter(() => disableMember(id)).then((rows) => {
          setItems(rows);
        }).catch((cause: unknown) => {
          setError(cause instanceof Error ? cause.message : '停用失败');
        });
      }}
    />
  );
}
