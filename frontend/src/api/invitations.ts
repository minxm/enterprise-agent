import type { ApiResponse } from '../types/api';
import { request } from './request';

export interface InvitationItem {
  id: string;
  loginName: string;
  roleCode: string;
  status: string;
  expiresAt: string;
  usedAt?: string | null;
  revokedAt?: string | null;
  createdAt: string;
}

export interface InvitationCreated extends InvitationItem {
  invitePath: string;
}

const INVITATIONS_PATH = '/api/v1/invitations';

export async function listInvitations(): Promise<InvitationItem[]> {
  const response = await request.get<ApiResponse<InvitationItem[]>>(INVITATIONS_PATH);
  return response.data.data ?? [];
}

export async function createInvitation(body: { loginName: string; roleCode: 'contract_manager' | 'approver' }): Promise<InvitationCreated> {
  const response = await request.post<ApiResponse<InvitationCreated>>(INVITATIONS_PATH, body);
  if (!response.data.data) {
    throw new Error(response.data.message || '创建邀请失败');
  }
  return response.data.data;
}

export async function revokeInvitation(invitationId: string): Promise<void> {
  await request.post(`${INVITATIONS_PATH}/${invitationId}/revoke`);
}
