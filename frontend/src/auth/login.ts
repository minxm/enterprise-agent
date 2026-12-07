import { createRequestId, rememberAccessToken } from '../api/request';

export interface LoginValues {
  tenantCode: string;
  username: string;
  password: string;
}

interface LoginResponse {
  message?: string;
  data?: { token?: string };
}

/** 调用现有 Java 登录接口。失败时抛出服务端 message，不走带 JWT 的 axios 客户端。 */
export async function loginWithPassword(values: LoginValues): Promise<string> {
  const response = await fetch('/api/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Request-ID': createRequestId() },
    body: JSON.stringify(values),
  });
  let body: LoginResponse;
  try {
    body = (await response.json()) as LoginResponse;
  } catch {
    throw new Error('登录失败');
  }
  const token = body.data?.token;
  if (!response.ok || !token) {
    throw new Error(body.message || '登录失败');
  }
  rememberAccessToken(token);
  return token;
}
