import { Alert, Button, Card, Form, Input, Typography } from 'antd';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { registerEnterprise, type RegistrationValues } from '../../auth/register';

type FormValues = RegistrationValues & { confirmPassword: string };

const accountPattern = /^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$/;
const passwordPattern = /^(?=.*[a-z])(?=.*[A-Z])(?=.*\d)(?=.*[^A-Za-z0-9])[!-~]+$/;

export default function RegisterPage() {
  const navigate = useNavigate();
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string>();

  const submit = async ({ confirmPassword: _confirmPassword, ...values }: FormValues) => {
    setSubmitting(true);
    setError(undefined);
    try {
      const created = await registerEnterprise(values);
      navigate('/login', {
        replace: true,
        state: { registrationComplete: true, tenantCode: created?.tenantCode, username: created?.loginName },
      });
    } catch (cause: unknown) {
      setError(cause instanceof Error ? cause.message : '注册失败，请稍后重试');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div style={{ minHeight: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 24, background: '#f5f5f5' }}>
      <Card title="注册企业" style={{ width: 460 }}>
        <Typography.Paragraph type="secondary">创建企业及首位管理员账号。注册后请使用企业编码和登录账号登录。</Typography.Paragraph>
        {error ? <Alert type="error" showIcon message={error} style={{ marginBottom: 16 }} /> : null}
        <Form<FormValues> layout="vertical" onFinish={(values) => void submit(values)} disabled={submitting}>
          <Form.Item name="enterpriseName" label="企业名称" rules={[{ required: true, whitespace: true, message: '请填写企业名称' }, { max: 120, message: '最多 120 个字符' }]}>
            <Input maxLength={120} autoComplete="organization" />
          </Form.Item>
          <Form.Item name="adminName" label="管理员姓名" rules={[{ required: true, whitespace: true, message: '请填写管理员姓名' }, { max: 80, message: '最多 80 个字符' }]}>
            <Input maxLength={80} autoComplete="name" />
          </Form.Item>
          <Form.Item name="loginName" label="登录账号" rules={[{ required: true, message: '请填写登录账号' }, { pattern: accountPattern, message: '使用 3 至 64 位字母、数字或 . _ -，并以字母或数字开头' }]}>
            <Input autoComplete="username" />
          </Form.Item>
          <Form.Item name="password" label="登录密码" rules={[{ required: true, message: '请填写密码' }, { min: 12, max: 72, message: '密码长度须为 12 至 72 个字符' }, { pattern: passwordPattern, message: '密码须为可见 ASCII 字符，并包含大小写字母、数字和符号' }]}>
            <Input.Password autoComplete="new-password" />
          </Form.Item>
          <Form.Item name="confirmPassword" label="确认密码" dependencies={['password']} rules={[{ required: true, message: '请再次输入密码' }, ({ getFieldValue }) => ({ validator(_, value) { return !value || getFieldValue('password') === value ? Promise.resolve() : Promise.reject(new Error('两次密码不一致')); } })]}>
            <Input.Password autoComplete="new-password" />
          </Form.Item>
          <Button type="primary" htmlType="submit" loading={submitting} block>创建企业账号</Button>
        </Form>
        <Typography.Paragraph style={{ marginTop: 16, marginBottom: 0, textAlign: 'center' }}>
          已有账号？ <Link to="/login">返回登录</Link>
        </Typography.Paragraph>
      </Card>
    </div>
  );
}
