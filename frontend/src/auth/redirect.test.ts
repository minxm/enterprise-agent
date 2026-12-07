import { describe, expect, it } from 'vitest';
import { loginRedirect, safeNextPath } from './redirect';

describe('login redirect', () => {
  it('sends every business path to the single login page and keeps the original route', () => {
    for (const path of ['/dashboard', '/contracts', '/reviews', '/approvals', '/knowledge', '/memories']) {
      expect(loginRedirect(path)).toEqual({ pathname: '/login', state: { from: path } });
    }
    expect(loginRedirect('/contracts/abc', '?approvalId=1')).toEqual({
      pathname: '/login',
      state: { from: '/contracts/abc?approvalId=1' },
    });
  });
});

describe('safe next path', () => {
  it('returns the business route the user originally opened', () => {
    expect(safeNextPath('/dashboard')).toBe('/dashboard');
    expect(safeNextPath('/contracts')).toBe('/contracts');
    expect(safeNextPath('/approvals')).toBe('/approvals');
    expect(safeNextPath('/knowledge')).toBe('/knowledge');
    expect(safeNextPath('/memories')).toBe('/memories');
    expect(safeNextPath('/contracts/abc?approvalId=1')).toBe('/contracts/abc?approvalId=1');
  });

  it('falls back to the dashboard when no internal route was requested', () => {
    expect(safeNextPath(undefined)).toBe('/dashboard');
    expect(safeNextPath('')).toBe('/dashboard');
    expect(safeNextPath('/')).toBe('/dashboard');
    expect(safeNextPath('/login')).toBe('/dashboard');
    expect(safeNextPath('//example.test')).toBe('/dashboard');
    expect(safeNextPath('https://example.test/contracts')).toBe('/dashboard');
  });
});
