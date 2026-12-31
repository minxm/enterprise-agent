import type { ApiResponse } from '../types/api';
import { RequestError, request } from './request';

export const POLICIES_PATH = '/api/v1/policies';
export const POLICY_UPLOAD_TIMEOUT_MS = 120_000;

export interface PolicyItem {
  id: string;
  title: string;
  status: string;
  fileId: string;
  filename: string;
  mediaType: string;
  byteSize: number;
  extension: string;
  checksumSha256: string;
  createdBy: string;
  createdAt: string;
  updatedAt: string;
}

export async function listPolicies(): Promise<PolicyItem[]> {
  const response = await request.get<ApiResponse<PolicyItem[]>>(POLICIES_PATH);
  return response.data.data ?? [];
}

export async function createPolicy(title: string, file: Blob & { name?: string }): Promise<PolicyItem> {
  const body = new FormData();
  body.append('title', title);
  body.append('file', file, file.name);
  const response = await request.post<ApiResponse<PolicyItem>>(POLICIES_PATH, body, {
    timeout: POLICY_UPLOAD_TIMEOUT_MS,
  });
  if (!response.data.data?.id) {
    throw new RequestError(response.data.message || '条款保存失败', response.data.code);
  }
  return response.data.data;
}

export async function disablePolicy(policyId: string): Promise<PolicyItem> {
  const response = await request.post<ApiResponse<PolicyItem>>(`${POLICIES_PATH}/${policyId}/disable`);
  if (!response.data.data?.id) {
    throw new RequestError(response.data.message || '停用失败', response.data.code);
  }
  return response.data.data;
}

export async function downloadPolicy(policyId: string, filename: string): Promise<void> {
  const response = await request.get<Blob>(`${POLICIES_PATH}/${policyId}/download`, {
    responseType: 'blob',
    timeout: POLICY_UPLOAD_TIMEOUT_MS,
  });
  const blob = response.data;
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}
