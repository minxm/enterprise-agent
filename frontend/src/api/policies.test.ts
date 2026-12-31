import { beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.fn();
const post = vi.fn();

vi.mock('./request', () => ({
  request: {
    get: (...args: unknown[]) => get(...args),
    post: (...args: unknown[]) => post(...args),
  },
  RequestError: class RequestError extends Error {
    readonly code?: number;
    constructor(message: string, _status?: number, code?: number) {
      super(message);
      this.code = code;
    }
  },
}));

describe('policy api', () => {
  beforeEach(() => {
    get.mockReset();
    post.mockReset();
  });

  it('lists tenant policies', async () => {
    const { listPolicies } = await import('./policies');
    get.mockResolvedValue({
      data: {
        data: [{ id: 'policy-1', title: '账期制度', status: 'active' }],
      },
    });

    await expect(listPolicies()).resolves.toEqual([{ id: 'policy-1', title: '账期制度', status: 'active' }]);
    expect(get).toHaveBeenCalledWith('/api/v1/policies');
  });

  it('disables a policy through the tenant API', async () => {
    const { disablePolicy } = await import('./policies');
    post.mockResolvedValue({ data: { data: { id: 'policy-1', status: 'disabled' } } });

    await expect(disablePolicy('policy-1')).resolves.toEqual({ id: 'policy-1', status: 'disabled' });
    expect(post).toHaveBeenCalledWith('/api/v1/policies/policy-1/disable');
  });
});
