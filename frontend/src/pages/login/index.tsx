import { Alert, Button, Card, Form, Input, Typography } from 'antd';
import { useState } from 'react';
import { Link, Navigate, useLocation, useNavigate } from 'react-router-dom';
import { restoreAccessToken } from '../../api/request';
import { loginWithPassword, type LoginValues } from '../../auth/login';
import { safeNextPath } from '../../auth/redirect';

export default function LoginPage() {
  const navigate = useNavigate();
  const location = useLocation();
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string>();
  const [existingToken] = useState(() => restoreAccessToken());
  const logoutUnconfirmed = Boolean(
    (location.state as { logoutUnconfirmed?: boolean } | null)?.logoutUnconfirmed,
  );
  const registrationState = location.state as {
    registrationComplete?: boolean;
    invitationAccepted?: boolean;
    tenantCode?: string;
    username?: string;
  } | null;
  const registrationComplete = Boolean(registrationState?.registrationComplete);
  const invitationAccepted = Boolean(registrationState?.invitationAccepted);

  if (existingToken) {
    return <Navigate to="/dashboard" replace />;
  }

  const login = async (values: LoginValues) => {
    setSubmitting(true);
    setError(undefined);
    try {
      await loginWithPassword(values);
      const from = (location.state as { from?: unknown } | null)?.from;
      navigate(safeNextPath(from), { replace: true });
    } catch (cause: unknown) {
      setError(cause instanceof Error && cause.message ? cause.message : '登录失败');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div style={{ minHeight: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 24, background: '#f5f5f5' }}>
      <Card title="登录" style={{ width: 420 }}>
        <Typography.Paragraph type="secondary">使用企业账号登录。登录成功后进入刚才访问的页面。</Typography.Paragraph>
        {logoutUnconfirmed ? (
          <Alert type="warning" showIcon message="服务端撤销未确认，本地登录态已清除" style={{ marginBottom: 16 }} />
        ) : null}
        {registrationComplete ? (
          <Alert
            type="success"
            showIcon
            message="企业注册成功，请使用以下信息登录"
            description={`企业编码：${registrationState?.tenantCode ?? ''}；登录账号：${registrationState?.username ?? ''}`}
            style={{ marginBottom: 16 }}
          />
        ) : null}
        {invitationAccepted ? (
          <Alert
            type="success"
            showIcon
            message="邀请已接受，请使用以下信息登录"
            description={`企业编码：${registrationState?.tenantCode ?? ''}；登录账号：${registrationState?.username ?? ''}`}
            style={{ marginBottom: 16 }}
          />
        ) : null}
        {error ? <Alert type="error" showIcon message={error} style={{ marginBottom: 16 }} /> : null}
        <Form<LoginValues>
          layout="vertical"
          initialValues={{ tenantCode: registrationState?.tenantCode, username: registrationState?.username }}
          onFinish={(values) => void login(values)}
          disabled={submitting}
        >
          <Form.Item name="tenantCode" label="租户编码" rules={[{ required: true, message: '填写租户编码' }]}>
            <Input placeholder="租户编码" autoComplete="organization" />
          </Form.Item>
          <Form.Item name="username" label="用户名" rules={[{ required: true, message: '填写用户名' }]}>
            <Input placeholder="用户名" autoComplete="username" />
          </Form.Item>
          <Form.Item name="password" label="密码" rules={[{ required: true, message: '填写密码' }]}>
            <Input.Password placeholder="密码" autoComplete="current-password" />
          </Form.Item>
          <Button type="primary" htmlType="submit" loading={submitting} block>
            登录
          </Button>
        </Form>
        <Typography.Paragraph style={{ marginTop: 16, marginBottom: 0, textAlign: 'center' }}>
          新企业？ <Link to="/register">注册企业</Link>
        </Typography.Paragraph>
      </Card>
    </div>
  );
}
