import type { ApiResponse } from '../types/api';
import { request } from './request';

export interface MemberRole {
  code: string;
  name: string;
}

export interface MemberItem {
  id: string;
  loginName: string;
  displayName: string;
  status: string;
  roles: MemberRole[];
  createdAt: string;
}

export type EmployeeRoleCode = 'contract_manager' | 'approver';

const MEMBERS_PATH = '/api/v1/members';

export async function listMembers(): Promise<MemberItem[]> {
  const response = await request.get<ApiResponse<MemberItem[]>>(MEMBERS_PATH);
  return response.data.data ?? [];
}

export async function getMember(userId: string): Promise<MemberItem> {
  const response = await request.get<ApiResponse<MemberItem>>(`${MEMBERS_PATH}/${userId}`);
  if (!response.data.data) {
    throw new Error(response.data.message || '成员详情加载失败');
  }
  return response.data.data;
}

export async function changeMemberRole(userId: string, roleCode: EmployeeRoleCode): Promise<MemberItem> {
  const response = await request.post<ApiResponse<MemberItem>>(`${MEMBERS_PATH}/${userId}/role`, { roleCode });
  if (!response.data.data) {
    throw new Error(response.data.message || '角色调整失败');
  }
  return response.data.data;
}

export async function disableMember(userId: string): Promise<MemberItem> {
  const response = await request.post<ApiResponse<MemberItem>>(`${MEMBERS_PATH}/${userId}/disable`);
  if (!response.data.data) {
    throw new Error(response.data.message || '停用失败');
  }
  return response.data.data;
}

export async function refreshMembersAfter(action: () => Promise<unknown>): Promise<MemberItem[]> {
  await action();
  return listMembers();
}
