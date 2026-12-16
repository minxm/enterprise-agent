import type { ApiResponse } from '../types/api';
import {
  approveBody,
  rejectBody,
  type ApprovalAuditView,
  type ApprovalCenterView,
  type ApprovalView,
} from '../approval/catalog';
import { RequestError, request } from './request';

export const APPROVALS_PATH = '/api/v1/approval-tasks';

export function approvalPath(approvalId: string): string {
  return `${APPROVALS_PATH}/${approvalId}`;
}

export async function fetchPendingApprovals(): Promise<ApprovalView[]> {
  const response = await request.get<ApiResponse<ApprovalView[]>>(APPROVALS_PATH, {
    params: { status: 'pending' },
  });
  const data = response.data.data;
  return Array.isArray(data) ? data : [];
}

export async function fetchApprovalCenter(): Promise<ApprovalCenterView[]> {
  const response = await request.get<ApiResponse<ApprovalCenterView[]>>(APPROVALS_PATH, {
    params: { status: 'all' },
  });
  if (!Array.isArray(response.data.data)) {
    throw new RequestError(response.data.message || '审批列表格式不正确', response.data.code);
  }
  return response.data.data;
}

export async function fetchApproval(approvalId: string): Promise<ApprovalView> {
  const response = await request.get<ApiResponse<ApprovalView>>(approvalPath(approvalId));
  return requireApproval(response.data, '没有返回审批任务');
}

export async function fetchApprovalAudits(approvalId: string): Promise<ApprovalAuditView[]> {
  const response = await request.get<ApiResponse<ApprovalAuditView[]>>(`${approvalPath(approvalId)}/audits`);
  if (!Array.isArray(response.data.data)) {
    throw new RequestError(response.data.message || '审批过程记录格式不正确', response.data.code);
  }
  return response.data.data;
}

export async function approveApproval(task: Pick<ApprovalView, 'approvalId' | 'version'>): Promise<ApprovalView> {
  const response = await request.post<ApiResponse<ApprovalView>>(
    `${approvalPath(task.approvalId)}/approve`,
    approveBody(task),
  );
  return requireApproval(response.data, '没有返回审批结果');
}

export async function rejectApproval(
  task: Pick<ApprovalView, 'approvalId' | 'version'>,
  reason: string,
): Promise<ApprovalView> {
  const response = await request.post<ApiResponse<ApprovalView>>(
    `${approvalPath(task.approvalId)}/reject`,
    rejectBody(task, reason),
  );
  return requireApproval(response.data, '没有返回审批结果');
}

function requireApproval(body: ApiResponse<ApprovalView>, fallback: string): ApprovalView {
  if (!body.data?.approvalId) {
    throw new RequestError(body.message || fallback, body.code);
  }
  return body.data;
}
