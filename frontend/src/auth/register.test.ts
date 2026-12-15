import { afterEach, describe, expect, it, vi } from 'vitest';
import { registerEnterprise } from './register';

describe('registerEnterprise', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('posts only public registration fields and returns generated tenant identity', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      code: 200,
      message: 'success',
      data: { tenantCode: 'reg-example', loginName: 'admin' },
    }), { status: 200, headers: { 'Content-Type': 'application/json' } }));
    vi.stubGlobal('fetch', fetchMock);
    const values = { enterpriseName: 'Acme', adminName: 'Ada', loginName: 'admin', password: 'Strong-Password-2026!' };

    await expect(registerEnterprise(values)).resolves.toEqual({ tenantCode: 'reg-example', loginName: 'admin' });
    expect(JSON.parse(String(fetchMock.mock.calls[0]?.[1]?.body))).toEqual(values);
    expect(fetchMock.mock.calls[0]?.[0]).toBe('/api/auth/register');
  });

  it('surfaces API errors without exposing internal details', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ message: '请求参数不合法' }), { status: 400 })));
    await expect(registerEnterprise({ enterpriseName: '', adminName: '', loginName: '', password: '' })).rejects.toThrow('请求参数不合法');
  });
});
