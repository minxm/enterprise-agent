import { AxiosError, type AxiosResponse, type InternalAxiosRequestConfig } from 'axios';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { currentAuthorization, rememberAccessToken, request, setUnauthorizedHandler } from '../api/request';
import { logoutFromServer } from './logout';

const originalAdapter = request.defaults.adapter;

afterEach(() => {
  request.defaults.adapter = originalAdapter;
  rememberAccessToken('reset-flag');
  setUnauthorizedHandler(() => undefined);
  vi.unstubAllGlobals();
});

describe('server logout', () => {
  it('clears the token after the server accepts logout', async () => {
    const storage = memoryStorage();
    vi.stubGlobal('sessionStorage', storage);
    rememberAccessToken('saved-token');
    let calls = 0;
    request.defaults.adapter = (config) => {
      calls += 1;
      expect(config.url).toBe('/api/auth/logout');
      expect(config.headers.get('Authorization')).toBe('Bearer saved-token');
      return Promise.resolve({
        data: { code: 200, message: 'success', data: null },
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
      });
    };

    await expect(logoutFromServer()).resolves.toBe('revoked');

    expect(calls).toBe(1);
    expect(storage.getItem('enterprise-agent.access-token')).toBeNull();
    expect(currentAuthorization()).toBeUndefined();
  });

  it('clears the local token when the server fails and reports that revocation is unconfirmed', async () => {
    const storage = memoryStorage();
    vi.stubGlobal('sessionStorage', storage);
    rememberAccessToken('saved-token');
    const notices: string[] = [];
    setUnauthorizedHandler(() => notices.push('login'));
    rejectWith(undefined, '/api/auth/logout');

    await expect(logoutFromServer()).resolves.toBe('unconfirmed');

    expect(storage.getItem('enterprise-agent.access-token')).toBeNull();
    expect(notices).toEqual([]);
  });

  it('does not expire the session through the interceptor when logout returns 401', async () => {
    const storage = memoryStorage();
    vi.stubGlobal('sessionStorage', storage);
    rememberAccessToken('saved-token');
    const notices: string[] = [];
    setUnauthorizedHandler(() => notices.push('login'));
    rejectWith(401, '/api/auth/logout', { message: '未认证' });

    await expect(logoutFromServer()).resolves.toBe('unconfirmed');

    expect(storage.getItem('enterprise-agent.access-token')).toBeNull();
    expect(notices).toEqual([]);
  });

  it('sends one logout request when the action is triggered twice', async () => {
    const storage = memoryStorage();
    vi.stubGlobal('sessionStorage', storage);
    rememberAccessToken('saved-token');
    let calls = 0;
    let release: (() => void) | undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    request.defaults.adapter = async (config) => {
      calls += 1;
      await gate;
      return {
        data: { code: 200, message: 'success', data: null },
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
      };
    };

    const first = logoutFromServer();
    const second = logoutFromServer();
    release?.();

    await expect(first).resolves.toBe('revoked');
    await expect(second).resolves.toBe('revoked');
    expect(calls).toBe(1);
  });
});

function rejectWith(status: number | undefined, url: string, data: unknown = { message: '失败' }): void {
  request.defaults.adapter = (config) => {
    const error = new AxiosError('failed');
    error.config = { ...config, url } as InternalAxiosRequestConfig;
    if (status !== undefined) {
      error.response = {
        data,
        status,
        statusText: 'error',
        headers: {},
        config,
      } as AxiosResponse;
    }
    return Promise.reject(error);
  };
}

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
