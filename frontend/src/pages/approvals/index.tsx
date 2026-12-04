import { Alert, Button, Card, Form, Input, Space, Table, Tag, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { fetchPendingApprovals } from '../../api/approvals';
import { rememberAccessToken, restoreAccessToken } from '../../api/request';
import {
  approvalErrorText,
  approvalPageGate,
  approvalStatusLabel,
  formatApprovalTime,
  type ApprovalView,
} from '../../approval/catalog';

export default function ApprovalsPage() {
  const navigate = useNavigate();
  const [token, setToken] = useState<string | undefined>(() => restoreAccessToken());
  const [items, setItems] = useState<ApprovalView[]>([]);
  const [loading, setLoading] = useState(() => approvalPageGate(token) === 'ready');
  const [pageError, setPageError] = useState<string>();

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setItems(await fetchPendingApprovals());
      setPageError(undefined);
    } catch (error: unknown) {
      setItems([]);
      setPageError(approvalErrorText(error));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (approvalPageGate(token) === 'login') {
      setItems([]);
      setLoading(false);
      return;
    }
    void load();
  }, [load, token]);

  const login = async (values: { tenantCode: string; username: string; password: string }) => {
    setPageError(undefined);
    const response = await fetch('/api/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Request-ID': crypto.randomUUID() },
      body: JSON.stringify(values),
    });
    const body = (await response.json()) as { message?: string; data?: { token?: string } };
    if (!response.ok || !body.data?.token) {
      setPageError(body.message || '登录失败');
      return;
    }
    rememberAccessToken(body.data.token);
    setToken(body.data.token);
  };

  const columns: ColumnsType<ApprovalView> = [
    { title: '审批任务', dataIndex: 'approvalId', ellipsis: true, width: 240 },
    { title: '合同', dataIndex: 'contractId', ellipsis: true, width: 240 },
    {
      title: '状态',
      dataIndex: 'status',
      width: 100,
      render: (value: string) => <Tag>{approvalStatusLabel(value)}</Tag>,
    },
    { title: '版本', dataIndex: 'version', width: 72 },
    {
      title: '创建时间',
      dataIndex: 'createdAt',
      width: 168,
      render: (value: string | null | undefined) => formatApprovalTime(value),
    },
    {
      title: '操作',
      key: 'open',
      width: 90,
      fixed: 'right',
      render: (_value, task) => (
        <Button type="link" onClick={() => navigate(`/approvals/${task.approvalId}`)}>
          详情
        </Button>
      ),
    },
  ];

  return (
    <Space direction="vertical" size={16} style={{ display: 'flex' }}>
      <Typography.Title level={3} style={{ margin: 0 }}>
        审批中心
      </Typography.Title>
      <Typography.Paragraph type="secondary" style={{ margin: 0 }}>
        这里只显示待审批任务。合同信息使用服务端返回的合同标识，批准或驳回的结果以服务端为准。
      </Typography.Paragraph>
      {approvalPageGate(token) === 'login' ? (
        <Card title="登录">
          {pageError ? <Alert type="error" showIcon message={pageError} style={{ marginBottom: 16 }} /> : null}
          <Form<{ tenantCode: string; username: string; password: string }>
            layout="inline"
            onFinish={(values) => void login(values)}
          >
            <Form.Item name="tenantCode" rules={[{ required: true, message: '填写租户编码' }]}>
              <Input placeholder="租户编码" />
            </Form.Item>
            <Form.Item name="username" rules={[{ required: true, message: '填写用户名' }]}>
              <Input placeholder="用户名" />
            </Form.Item>
            <Form.Item name="password" rules={[{ required: true, message: '填写密码' }]}>
              <Input.Password placeholder="密码" />
            </Form.Item>
            <Button type="primary" htmlType="submit">
              登录
            </Button>
          </Form>
        </Card>
      ) : (
        <Card>
          <Space direction="vertical" size={16} style={{ display: 'flex' }}>
            <Button onClick={() => void load()} disabled={loading}>
              刷新
            </Button>
            {pageError ? <Alert type="error" showIcon message={pageError} /> : null}
            <Table
              rowKey="approvalId"
              columns={columns}
              dataSource={items}
              loading={loading}
              pagination={false}
              scroll={{ x: 910 }}
              locale={{ emptyText: pageError ? '列表没有加载成功' : '没有待审批任务' }}
            />
          </Space>
        </Card>
      )}
    </Space>
  );
}
