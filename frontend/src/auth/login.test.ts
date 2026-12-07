import { afterEach, describe, expect, it, vi } from 'vitest';
import { currentAuthorization, rememberAccessToken, setAccessTokenReader, setUnauthorizedHandler } from '../api/request';
import { loginWithPassword } from './login';

afterEach(() => {
  setAccessTokenReader(() => undefined);
  setUnauthorizedHandler(() => undefined);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('login request', () => {
  it('stores the token returned by the Java login API', async () => {
    const storage = memoryStorage();
    vi.stubGlobal('sessionStorage', storage);
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ data: { token: 'issued-token' } }), { status: 200 })),
    );

    await expect(loginWithPassword({ tenantCode: 'acme', username: 'admin', password: 'secret' })).resolves.toBe(
      'issued-token',
    );

    expect(storage.getItem('enterprise-agent.access-token')).toBe('issued-token');
    expect(currentAuthorization()).toBe('Bearer issued-token');
    const [, init] = (fetch as unknown as { mock: { calls: [string, RequestInit][] } }).mock.calls[0];
    expect(JSON.parse(String(init.body))).toEqual({ tenantCode: 'acme', username: 'admin', password: 'secret' });
  });

  it('shows the server message and does not redirect when login itself returns 401', async () => {
    const storage = memoryStorage();
    vi.stubGlobal('sessionStorage', storage);
    rememberAccessToken('still-here');
    const notices: string[] = [];
    setUnauthorizedHandler(() => notices.push('login'));
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ message: '用户名或密码错误' }), { status: 401 })),
    );

    await expect(loginWithPassword({ tenantCode: 'acme', username: 'admin', password: 'bad' })).rejects.toThrow(
      '用户名或密码错误',
    );

    expect(notices).toEqual([]);
    expect(storage.getItem('enterprise-agent.access-token')).toBe('still-here');
    expect(currentAuthorization()).toBe('Bearer still-here');
  });
});

function memoryStorage(): Storage {
  const values = new Map<string, string>();
  return {
    get length() {
      return values.size;
    },
    clear() {
      values.clear();
    },
    getItem(key: string) {
      return values.get(key) ?? null;
    },
    key() {
      return null;
    },
    removeItem(key: string) {
      values.delete(key);
    },
    setItem(key: string, value: string) {
      values.set(key, value);
    },
  };
}
