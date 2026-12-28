import { beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.fn();
const post = vi.fn();

vi.mock('./request', () => ({
  request: {
    get: (...args: unknown[]) => get(...args),
    post: (...args: unknown[]) => post(...args),
  },
}));

describe('member api refresh', () => {
  beforeEach(() => {
    get.mockReset();
    post.mockReset();
  });

  it('reloads the member list after a successful disable', async () => {
    const { disableMember, refreshMembersAfter } = await import('./members');
    post.mockResolvedValue({ data: { data: { id: 'emp-1', status: 'disabled' } } });
    get.mockResolvedValue({
      data: {
        data: [{
          id: 'emp-1',
          loginName: 'clerk',
          displayName: '员工',
          status: 'disabled',
          roles: [{ code: 'approver', name: '审批人' }],
          createdAt: '2026-12-24T05:00:00Z',
        }],
      },
    });

    const rows = await refreshMembersAfter(() => disableMember('emp-1'));

    expect(post).toHaveBeenCalledWith('/api/v1/members/emp-1/disable');
    expect(get).toHaveBeenCalledWith('/api/v1/members');
    expect(rows[0]?.status).toBe('disabled');
  });

  it('does not reload the list when disable fails', async () => {
    const { disableMember, refreshMembersAfter } = await import('./members');
    post.mockRejectedValue(new Error('不能停用当前账号'));

    await expect(refreshMembersAfter(() => disableMember('admin-1'))).rejects.toThrow('不能停用当前账号');
    expect(get).not.toHaveBeenCalled();
  });
});
