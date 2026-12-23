import { Alert, Button, Card, Form, Input, Typography } from 'antd';
import { useEffect, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import {
  acceptInvitation,
  parseInviteHash,
  passwordConfirmationError,
  previewInvitation,
  type InvitationPreview,
} from '../../auth/invitation';

const passwordPattern = /^(?=.*[a-z])(?=.*[A-Z])(?=.*\d)(?=.*[^A-Za-z0-9])[!-~]+$/;

type Phase = 'loading' | 'invalid' | 'ready' | 'error';

export function InviteScreen({
  phase,
  message,
  preview,
  submitting,
  onSubmit,
}: {
  phase: Phase;
  message?: string;
  preview?: InvitationPreview;
  submitting?: boolean;
  onSubmit: (values: { displayName: string; password: string; confirmPassword: string }) => void;
}) {
  if (phase === 'invalid') {
    return <Alert type="error" showIcon message="邀请链接无效" />;
  }
  if (phase === 'error') {
    return <Alert type="error" showIcon message={message || '邀请无效'} />;
  }
  if (phase === 'loading' || !preview) {
    return <Alert type="info" showIcon message="正在核对邀请" />;
  }
  return (
    <Card title="接受邀请" style={{ width: 460 }}>
      <Typography.Paragraph>企业：{preview.tenantName}</Typography.Paragraph>
      <Typography.Paragraph>登录账号：{preview.loginName}</Typography.Paragraph>
      <Typography.Paragraph>角色：{preview.roleName}</Typography.Paragraph>
      <Typography.Paragraph type="secondary">过期时间：{preview.expiresAt}</Typography.Paragraph>
      {message ? <Alert type="error" showIcon message={message} style={{ marginBottom: 16 }} /> : null}
      <Form layout="vertical" onFinish={onSubmit} disabled={submitting}>
        <Form.Item name="displayName" label="姓名" rules={[{ required: true, whitespace: true, message: '请填写姓名' }, { max: 80, message: '最多 80 个字符' }]}>
          <Input maxLength={80} autoComplete="name" />
        </Form.Item>
        <Form.Item name="password" label="密码" rules={[{ required: true, message: '请填写密码' }, { min: 12, max: 72, message: '密码长度须为 12 至 72 个字符' }, { pattern: passwordPattern, message: '密码须包含大小写字母、数字和符号' }]}>
          <Input.Password autoComplete="new-password" />
        </Form.Item>
        <Form.Item
          name="confirmPassword"
          label="确认密码"
          dependencies={['password']}
          rules={[
            { required: true, message: '请再次输入密码' },
            ({ getFieldValue }) => ({
              validator(_, value: string) {
                const mismatch = passwordConfirmationError(String(getFieldValue('password') ?? ''), value ?? '');
                return mismatch && value ? Promise.reject(new Error(mismatch)) : Promise.resolve();
              },
            }),
          ]}
        >
          <Input.Password autoComplete="new-password" />
        </Form.Item>
        <Button type="primary" htmlType="submit" loading={submitting} block>接受邀请</Button>
      </Form>
    </Card>
  );
}

export default function InvitePage() {
  const location = useLocation();
  const navigate = useNavigate();
  const [phase, setPhase] = useState<Phase>('loading');
  const [message, setMessage] = useState<string>();
  const [preview, setPreview] = useState<InvitationPreview>();
  const [submitting, setSubmitting] = useState(false);
  const parsed = parseInviteHash(location.hash);

  useEffect(() => {
    const current = parseInviteHash(location.hash);
    if (!current) {
      setPhase('invalid');
      return;
    }
    let cancelled = false;
    void previewInvitation(current.tenantCode, current.token).then((value) => {
      if (cancelled) {
        return;
      }
      setPreview(value);
      setPhase('ready');
    }).catch((cause: unknown) => {
      if (cancelled) {
        return;
      }
      setMessage(cause instanceof Error ? cause.message : '邀请无效');
      setPhase('error');
    });
    return () => {
      cancelled = true;
    };
  }, [location.hash]);

  return (
    <div style={{ minHeight: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 24, background: '#f5f5f5' }}>
      <InviteScreen
        phase={parsed ? phase : 'invalid'}
        message={message}
        preview={preview}
        submitting={submitting}
        onSubmit={(values) => {
          const mismatch = passwordConfirmationError(values.password, values.confirmPassword);
          if (!parsed || mismatch) {
            setMessage(mismatch);
            return;
          }
          setSubmitting(true);
          setMessage(undefined);
          void acceptInvitation({
            tenantCode: parsed.tenantCode,
            token: parsed.token,
            displayName: values.displayName,
            password: values.password,
          }).then((accepted) => {
            navigate('/login', {
              replace: true,
              state: { invitationAccepted: true, tenantCode: accepted.tenantCode, username: accepted.loginName },
            });
          }).catch((cause: unknown) => {
            setMessage(cause instanceof Error ? cause.message : '邀请无效');
            setPhase('error');
          }).finally(() => setSubmitting(false));
        }}
      />
    </div>
  );
}
