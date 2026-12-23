import { createRequestId } from '../api/request';

export interface InvitationPreview {
  tenantName: string;
  loginName: string;
  roleName: string;
  expiresAt: string;
}

export interface InvitationAccepted {
  tenantCode: string;
  loginName: string;
}

/** 从 hash 取出租户编码和令牌。令牌不进入路径、query 或本地存储。 */
export function parseInviteHash(hash: string): { tenantCode: string; token: string } | null {
  const raw = hash.startsWith('#') ? hash.slice(1) : hash;
  const dot = raw.indexOf('.');
  if (dot <= 0 || dot !== raw.lastIndexOf('.')) {
    return null;
  }
  const tenantCode = raw.slice(0, dot);
  const token = raw.slice(dot + 1);
  if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$/.test(tenantCode) || !/^[A-Za-z0-9_-]{43}$/.test(token)) {
    return null;
  }
  return { tenantCode, token };
}

export function passwordConfirmationError(password: string, confirmation: string): string | undefined {
  if (!confirmation) {
    return '请再次输入密码';
  }
  if (password !== confirmation) {
    return '两次密码不一致';
  }
  return undefined;
}

export async function previewInvitation(tenantCode: string, token: string): Promise<InvitationPreview> {
  return publicPost<InvitationPreview>('/api/auth/invitations/preview', { tenantCode, token });
}

export async function acceptInvitation(body: {
  tenantCode: string;
  token: string;
  displayName: string;
  password: string;
}): Promise<InvitationAccepted> {
  return publicPost<InvitationAccepted>('/api/auth/invitations/accept', body);
}

async function publicPost<T>(path: string, payload: object): Promise<T> {
  const response = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Request-ID': createRequestId() },
    body: JSON.stringify(payload),
  });
  let body: { message?: string; data?: T };
  try {
    body = (await response.json()) as { message?: string; data?: T };
  } catch {
    throw new Error('邀请处理失败');
  }
  if (!response.ok || !body.data) {
    throw new Error(body.message || '邀请无效');
  }
  return body.data;
}
