import { AxiosError, type AxiosResponse, type InternalAxiosRequestConfig } from 'axios';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { readSseResponse } from './knowledgeQa';
import {
  clearAccessToken,
  currentAuthorization,
  rememberAccessToken,
  request,
  restoreAccessToken,
  setUnauthorizedHandler,
} from './request';

const originalAdapter = request.defaults.adapter;

afterEach(() => {
  request.defaults.adapter = originalAdapter;
  rememberAccessToken('reset-flag');
  clearAccessToken();
  setUnauthorizedHandler(() => undefined);
  vi.unstubAllGlobals();
});

describe('session expiry', () => {
  it('clears the sessionStorage token on logout', () => {
    const storage = memoryStorage();
    vi.stubGlobal('sessionStorage', storage);
    rememberAccessToken('saved-token');

    clearAccessToken();

    expect(storage.getItem('enterprise-agent.access-token')).toBeNull();
    expect(currentAuthorization()).toBeUndefined();
    expect(restoreAccessToken()).toBeUndefined();
  });

  it('clears the token once and notifies once when several requests return 401', async () => {
    const storage = memoryStorage();
    vi.stubGlobal('sessionStorage', storage);
    rememberAccessToken('saved-token');
    const notices: string[] = [];
    setUnauthorizedHandler(() => notices.push('login'));
    rejectWith(401, '/api/v1/contracts', { message: '未认证' });

    await expect(request.get('/api/v1/contracts')).rejects.toMatchObject({ status: 401, message: '未认证' });
    await expect(request.get('/api/v1/approvals')).rejects.toMatchObject({ status: 401, message: '未认证' });

    expect(storage.getItem('enterprise-agent.access-token')).toBeNull();
    expect(currentAuthorization()).toBeUndefined();
    expect(notices).toEqual(['login']);
  });

  it('keeps the token when the response is 403, 500, 502, or a network error', async () => {
    const storage = memoryStorage();
    vi.stubGlobal('sessionStorage', storage);
    const notices: string[] = [];
    setUnauthorizedHandler(() => notices.push('login'));

    for (const status of [403, 500, 502]) {
      rememberAccessToken('saved-token');
      rejectWith(status, '/api/v1/contracts', { message: status === 403 ? '无权查询合同' : '服务异常' });
      await expect(request.get('/api/v1/contracts')).rejects.toMatchObject({ status });
      expect(storage.getItem('enterprise-agent.access-token')).toBe('saved-token');
    }

    rememberAccessToken('saved-token');
    rejectWith(undefined, '/api/v1/contracts');
    await expect(request.get('/api/v1/contracts')).rejects.toMatchObject({ message: '网络异常，无法连接服务' });
    expect(storage.getItem('enterprise-agent.access-token')).toBe('saved-token');
    expect(notices).toEqual([]);
  });

  it('does not expire the session when the login API returns 401', async () => {
    const storage = memoryStorage();
    vi.stubGlobal('sessionStorage', storage);
    rememberAccessToken('saved-token');
    const notices: string[] = [];
    setUnauthorizedHandler(() => notices.push('login'));
    rejectWith(401, '/api/auth/login', { message: '用户名或密码错误' });

    await expect(request.post('/api/auth/login')).rejects.toMatchObject({ status: 401, message: '用户名或密码错误' });

    expect(storage.getItem('enterprise-agent.access-token')).toBe('saved-token');
    expect(notices).toEqual([]);
  });

  it('expires a knowledge stream once when Java returns 401 and still rejects the read', async () => {
    const storage = memoryStorage();
    vi.stubGlobal('sessionStorage', storage);
    rememberAccessToken('saved-token');
    const notices: string[] = [];
    setUnauthorizedHandler(() => notices.push('login'));
    const denied = () => new Response(JSON.stringify({ message: '未认证' }), { status: 401 });

    await expect(readSseResponse(denied(), () => undefined)).rejects.toMatchObject({ status: 401, message: '未认证' });
    await expect(readSseResponse(denied(), () => undefined)).rejects.toMatchObject({ status: 401 });

    expect(storage.getItem('enterprise-agent.access-token')).toBeNull();
    expect(notices).toEqual(['login']);
  });

  it('does not expire the session for a failed event stream that is not 401', async () => {
    const storage = memoryStorage();
    vi.stubGlobal('sessionStorage', storage);
    rememberAccessToken('saved-token');
    const notices: string[] = [];
    setUnauthorizedHandler(() => notices.push('login'));

    await expect(readSseResponse(new Response(JSON.stringify({ message: '无权执行该操作' }), { status: 403 }), () => undefined)).rejects.toMatchObject({
      status: 403,
    });
    await expect(readSseResponse(new Response('not-json', { status: 502 }), () => undefined)).rejects.toMatchObject({
      message: '事件数据无法解析',
    });

    expect(storage.getItem('enterprise-agent.access-token')).toBe('saved-token');
    expect(notices).toEqual([]);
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
