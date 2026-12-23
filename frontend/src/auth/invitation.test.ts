import { afterEach, describe, expect, it, vi } from 'vitest';
import { request } from '../api/request';
import { createInvitation, revokeInvitation } from '../api/invitations';
import { acceptInvitation, parseInviteHash, passwordConfirmationError, previewInvitation } from './invitation';

const token = 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQ';

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('invitation client', () => {
  it('reads the token from the hash and keeps it out of storage', () => {
    const storage = new Map<string, string>();
    vi.stubGlobal('sessionStorage', {
      get length() {
        return storage.size;
      },
      getItem: (key: string) => storage.get(key) ?? null,
      setItem: (key: string, value: string) => storage.set(key, value),
      removeItem: (key: string) => storage.delete(key),
      clear: () => storage.clear(),
      key: () => null,
    });

    expect(parseInviteHash(`#reg-example.${token}`)).toEqual({ tenantCode: 'reg-example', token });
    expect(parseInviteHash('#not-a-link')).toBeNull();
    expect(storage.size).toBe(0);
  });

  it('blocks mismatched password confirmation before submit', () => {
    expect(passwordConfirmationError('Accept-Strong-2026!', 'Accept-Strong-2026!')).toBeUndefined();
    expect(passwordConfirmationError('Accept-Strong-2026!', 'different')).toBe('两次密码不一致');
  });

  it('previews and accepts without sending a bearer token or tenant id', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({
        data: { tenantName: '示例企业', loginName: 'invited.user', roleName: '审批人', expiresAt: '2026-12-25T00:00:00Z' },
      }), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({
        data: { tenantCode: 'reg-example', loginName: 'invited.user' },
      }), { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);

    await previewInvitation('reg-example', token);
    await acceptInvitation({ tenantCode: 'reg-example', token, displayName: '李四', password: 'Accept-Strong-2026!' });

    const previewBody = JSON.parse(String(fetchMock.mock.calls[0]?.[1]?.body)) as Record<string, unknown>;
    const acceptBody = JSON.parse(String(fetchMock.mock.calls[1]?.[1]?.body)) as Record<string, unknown>;
    expect(previewBody).toEqual({ tenantCode: 'reg-example', token });
    expect(acceptBody).not.toHaveProperty('tenantId');
    expect(acceptBody).not.toHaveProperty('roleCode');
    expect(String(fetchMock.mock.calls[0]?.[1]?.headers?.Authorization ?? '')).toBe('');
  });

  it('creates and revokes through the tenant invitation API', async () => {
    const post = vi.spyOn(request, 'post')
      .mockResolvedValueOnce({
        data: {
          code: 200,
          message: 'success',
          data: {
            id: 'invite-1',
            loginName: 'invited.user',
            roleCode: 'approver',
            status: 'pending',
            expiresAt: '2026-12-25T00:00:00Z',
            createdAt: '2026-12-18T00:00:00Z',
            invitePath: `/invite#reg-example.${token}`,
          },
        },
      } as never)
      .mockResolvedValueOnce({ data: { code: 200, message: 'success', data: null } } as never);

    const created = await createInvitation({ loginName: 'invited.user', roleCode: 'approver' });
    await revokeInvitation('invite-1');

    expect(created.invitePath).toContain('/invite#');
    expect(JSON.stringify(post.mock.calls[0]?.[1])).not.toContain('tenantId');
    expect(post.mock.calls[1]?.[0]).toBe('/api/v1/invitations/invite-1/revoke');
  });

  it('surfaces an expired invitation', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ message: '邀请已过期' }), { status: 409 })));
    await expect(previewInvitation('reg-example', token)).rejects.toThrow('邀请已过期');
  });
});
