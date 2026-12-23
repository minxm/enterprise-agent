import { Alert, Button, Form, Input, Select, Space, Table, Typography } from 'antd';
import { useEffect, useState } from 'react';
import { createInvitation, listInvitations, revokeInvitation, type InvitationCreated, type InvitationItem } from '../../api/invitations';
import { RequestError } from '../../api/request';

const ROLE_LABELS: Record<string, string> = {
  contract_manager: '合同管理员',
  approver: '审批人',
};

const STATUS_LABELS: Record<string, string> = {
  pending: '待接受',
  accepted: '已接受',
  revoked: '已撤销',
  expired: '已过期',
};

const accountPattern = /^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$/;

export function invitationStatusLabel(status: string): string {
  return STATUS_LABELS[status] ?? status;
}

export function InvitationsScreen({
  allowed,
  items,
  link,
  error,
  onCreate,
  onRevoke,
  onCopy,
}: {
  allowed: boolean;
  items: InvitationItem[];
  link?: string;
  error?: string;
  onCreate: (values: { loginName: string; roleCode: 'contract_manager' | 'approver' }) => void;
  onRevoke: (id: string) => void;
  onCopy: (link: string) => void;
}) {
  if (!allowed) {
    return <Alert type="error" showIcon message="无权管理员工邀请" />;
  }
  return (
    <Space direction="vertical" size={16} style={{ display: 'flex' }}>
      <Typography.Title level={4} style={{ margin: 0 }}>员工邀请</Typography.Title>
      {error ? <Alert type="error" showIcon message={error} /> : null}
      <Form<{ loginName: string; roleCode: 'contract_manager' | 'approver' }>
        layout="inline"
        onFinish={onCreate}
      >
        <Form.Item name="loginName" label="登录账号" rules={[{ required: true, message: '请填写登录账号' }, { pattern: accountPattern, message: '登录账号不合法' }]}>
          <Input autoComplete="off" />
        </Form.Item>
        <Form.Item name="roleCode" label="角色" rules={[{ required: true, message: '请选择角色' }]}>
          <Select
            style={{ width: 160 }}
            options={[
              { value: 'contract_manager', label: '合同管理员' },
              { value: 'approver', label: '审批人' },
            ]}
          />
        </Form.Item>
        <Button type="primary" htmlType="submit">创建邀请</Button>
      </Form>
      {link ? (
        <Space>
          <Input readOnly value={link} aria-label="邀请链接" />
          <Button onClick={() => onCopy(link)}>复制邀请链接</Button>
        </Space>
      ) : null}
      <Table<InvitationItem>
        rowKey="id"
        pagination={false}
        dataSource={items}
        columns={[
          { title: '登录账号', dataIndex: 'loginName' },
          { title: '角色', dataIndex: 'roleCode', render: (value: string) => ROLE_LABELS[value] ?? value },
          { title: '状态', dataIndex: 'status', render: (value: string) => invitationStatusLabel(value) },
          { title: '创建时间', dataIndex: 'createdAt' },
          { title: '过期时间', dataIndex: 'expiresAt' },
          { title: '接受时间', dataIndex: 'usedAt', render: (value?: string | null) => value || '—' },
          {
            title: '操作',
            dataIndex: 'id',
            render: (id: string, row) => row.status === 'pending'
              ? <Button onClick={() => onRevoke(id)}>撤销</Button>
              : null,
          },
        ]}
      />
    </Space>
  );
}

export default function InvitationsPage() {
  const [access, setAccess] = useState<'loading' | 'ready' | 'forbidden'>('loading');
  const [items, setItems] = useState<InvitationItem[]>([]);
  const [link, setLink] = useState<string>();
  const [error, setError] = useState<string>();

  const load = async () => {
    const rows = await listInvitations();
    setItems(rows);
    setAccess('ready');
  };

  useEffect(() => {
    void load().catch((cause: unknown) => {
      if (cause instanceof RequestError && cause.status === 403) {
        setAccess('forbidden');
        return;
      }
      setError(cause instanceof Error ? cause.message : '邀请列表加载失败');
    });
  }, []);

  const onCreate = (values: { loginName: string; roleCode: 'contract_manager' | 'approver' }) => {
    setError(undefined);
    void createInvitation(values).then((created: InvitationCreated) => {
      setLink(absoluteInviteLink(created.invitePath));
      return load();
    }).catch((cause: unknown) => {
      setError(cause instanceof Error ? cause.message : '创建邀请失败');
    });
  };

  if (access === 'loading') {
    return <Alert type="info" showIcon message="正在加载邀请" />;
  }

  return (
    <InvitationsScreen
      allowed={access === 'ready'}
      items={items}
      link={link}
      error={error}
      onCreate={onCreate}
      onRevoke={(id) => {
        setError(undefined);
        void revokeInvitation(id).then(load).catch((cause: unknown) => {
          setError(cause instanceof Error ? cause.message : '撤销失败');
        });
      }}
      onCopy={(value) => {
        void navigator.clipboard?.writeText(value);
      }}
    />
  );
}

export function absoluteInviteLink(path: string): string {
  if (typeof window === 'undefined' || window.location?.origin == null || window.location.origin === 'null') {
    return path;
  }
  return `${window.location.origin}${path}`;
}
