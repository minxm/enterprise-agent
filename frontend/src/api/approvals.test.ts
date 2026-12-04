import { afterEach, describe, expect, it, vi } from 'vitest';
import { RequestError, request } from './request';
import { APPROVALS_PATH, approveApproval, fetchApproval, fetchPendingApprovals, rejectApproval } from './approvals';
import type { ApprovalView } from '../approval/catalog';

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
