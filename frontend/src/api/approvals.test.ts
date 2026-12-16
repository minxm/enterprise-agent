import { afterEach, describe, expect, it, vi } from 'vitest';
import { RequestError, request } from './request';
import {
  APPROVALS_PATH,
  approveApproval,
  fetchApproval,
  fetchApprovalAudits,
  fetchApprovalCenter,
  fetchPendingApprovals,
  rejectApproval,
} from './approvals';
import type { ApprovalAuditView, ApprovalView } from '../approval/catalog';

const task: ApprovalView = {
  approvalId: '00000000-0000-4000-8000-0000000000a1',
  contractId: '00000000-0000-4000-8000-0000000000c1',
  conversationId: null,
  status: 'pending',
  decision: null,
  reason: null,
  requestedBy: '00000000-0000-4000-8000-0000000000u1',
  decidedBy: null,
  version: 0,
  createdAt: '2026-12-03T09:00:00Z',
  decidedAt: null,
};

function ok<T>(data: T) {
  return { data: { code: 0, message: 'ok', data } };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('approval java client', () => {
  it('loads only pending tasks from the Java route', async () => {
    const get = vi.spyOn(request, 'get').mockResolvedValue(ok([task]));

    await expect(fetchPendingApprovals()).resolves.toEqual([task]);
    expect(get).toHaveBeenCalledWith(APPROVALS_PATH, { params: { status: 'pending' } });
    expect(APPROVALS_PATH).toBe('/api/v1/approval-tasks');
    expect(APPROVALS_PATH).not.toContain('/internal/');
    expect(APPROVALS_PATH).not.toContain('8000');
  });

  it('returns an empty list when Java has no pending tasks', async () => {
    vi.spyOn(request, 'get').mockResolvedValue(ok([]));

    await expect(fetchPendingApprovals()).resolves.toEqual([]);
  });

  it('loads the enriched recent approval center list', async () => {
    const centerItem = {
      approvalId: task.approvalId,
      contractId: task.contractId,
      contractNo: 'HT-001',
      contractTitle: '采购合同',
      status: 'pending',
      reportAvailable: true,
      reviewMethod: 'model_structured_partial',
      modelReviewStatus: 'partial',
      riskCount: 2,
      reviewConclusion: '部分审查结论',
      executionState: 'waiting_for_approval',
      latestExecutionEvent: 'approval_required',
      executionUpdatedAt: '2026-12-15T10:00:00Z',
    };
    const get = vi.spyOn(request, 'get').mockResolvedValue(ok([centerItem]));

    await expect(fetchApprovalCenter()).resolves.toEqual([centerItem]);
    expect(get).toHaveBeenCalledWith(APPROVALS_PATH, { params: { status: 'all' } });
  });

  it('loads persistent audit entries for the selected approval id', async () => {
    const audit: ApprovalAuditView = {
      auditId: 'audit-1',
      actorUserId: 'user-1',
      action: 'approval.create',
      detail: '{}',
      createdAt: '2026-12-15T10:00:00Z',
    };
    const get = vi.spyOn(request, 'get').mockResolvedValue(ok([audit]));

    await expect(fetchApprovalAudits(task.approvalId)).resolves.toEqual([audit]);
    expect(get).toHaveBeenCalledWith(`${APPROVALS_PATH}/${task.approvalId}/audits`);
  });

  it('surfaces a process-query error without discarding approval report fetches', async () => {
    vi.spyOn(request, 'get').mockRejectedValue(new RequestError('无权执行该操作', 403));

    await expect(fetchApprovalAudits(task.approvalId)).rejects.toMatchObject({
      status: 403,
      message: '无权执行该操作',
    });
  });

  it('surfaces a list failure without inventing rows', async () => {
    vi.spyOn(request, 'get').mockRejectedValue(new RequestError('网络异常，无法连接服务', 0));

    await expect(fetchPendingApprovals()).rejects.toMatchObject({ message: '网络异常，无法连接服务' });
  });

  it('loads one task by the public id', async () => {
    const get = vi.spyOn(request, 'get').mockResolvedValue(ok(task));

    await expect(fetchApproval(task.approvalId)).resolves.toEqual(task);
    expect(get).toHaveBeenCalledWith(`${APPROVALS_PATH}/${task.approvalId}`);
  });

  it('approves with the current version and returns the Java view', async () => {
    const post = vi.spyOn(request, 'post').mockResolvedValue(
      ok({ ...task, status: 'approved', decision: 'approve', version: 1 }),
    );

    await expect(approveApproval(task)).resolves.toMatchObject({ status: 'approved', version: 1 });
    expect(post).toHaveBeenCalledWith(`${APPROVALS_PATH}/${task.approvalId}/approve`, { version: 0 });
  });

  it('does not call reject when the reason is blank', async () => {
    const post = vi.spyOn(request, 'post').mockResolvedValue(ok(task));

    await expect(rejectApproval(task, '  ')).rejects.toMatchObject({ status: 400, message: '驳回必须填写原因' });
    expect(post).not.toHaveBeenCalled();
  });

  it('rejects with the version and trimmed reason', async () => {
    const post = vi.spyOn(request, 'post').mockResolvedValue(
      ok({ ...task, status: 'rejected', decision: 'reject', reason: '账期过长', version: 1 }),
    );

    await expect(rejectApproval(task, ' 账期过长 ')).resolves.toMatchObject({ status: 'rejected', reason: '账期过长' });
    expect(post).toHaveBeenCalledWith(`${APPROVALS_PATH}/${task.approvalId}/reject`, {
      version: 0,
      reason: '账期过长',
    });
  });
});
