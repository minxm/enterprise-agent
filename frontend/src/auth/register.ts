import { createRequestId } from '../api/request';

export interface RegistrationValues {
  enterpriseName: string;
  adminName: string;
  loginName: string;
  password: string;
}

interface RegistrationResponse {
  message?: string;
  data?: { tenantCode?: string; loginName?: string };
}

export async function registerEnterprise(values: RegistrationValues): Promise<RegistrationResponse['data']> {
  const response = await fetch('/api/auth/register', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Request-ID': createRequestId() },
    body: JSON.stringify(values),
  });
  let body: RegistrationResponse;
  try {
    body = (await response.json()) as RegistrationResponse;
  } catch {
    throw new Error('注册失败，请稍后重试');
  }
  if (!response.ok || !body.data) {
    throw new Error(body.message || (response.status === 409 ? '账号或租户信息冲突' : '注册失败，请检查填写内容'));
  }
  return body.data;
}
