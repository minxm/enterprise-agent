import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { clearAccessToken, rememberAccessToken } from '../api/request';
import RequireAuth from './RequireAuth';

const businessPaths = ['/dashboard', '/contracts', '/reviews', '/approvals', '/knowledge', '/memories', '/members', '/invitations', '/policies'];

afterEach(() => {
  clearAccessToken();
  vi.unstubAllGlobals();
});

describe('require auth', () => {
  it('sends every business path to the single login page when no token is stored', () => {
    vi.stubGlobal('sessionStorage', memoryStorage());

    for (const path of businessPaths) {
      expect(renderAt(path)).not.toContain(`页面${path}`);
    }
  });

  it('renders the business page after the token is restored', () => {
    const storage = memoryStorage();
    vi.stubGlobal('sessionStorage', storage);
    rememberAccessToken('saved-token');

    for (const path of businessPaths) {
      expect(renderAt(path)).toContain(`页面${path}`);
    }
  });
});

function renderAt(path: string): string {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/login" element={<div>登录页</div>} />
        <Route element={<RequireAuth />}>
          {businessPaths.map((businessPath) => (
            <Route key={businessPath} path={businessPath} element={<div>{`页面${businessPath}`}</div>} />
          ))}
        </Route>
      </Routes>
    </MemoryRouter>,
  );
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
