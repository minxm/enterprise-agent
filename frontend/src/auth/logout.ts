import { clearAccessToken, currentAuthorization, request } from '../api/request';

export type LogoutResult = 'revoked' | 'unconfirmed';

let logoutTask: Promise<LogoutResult> | null = null;

/** One server revocation at a time. A second click waits for the same request. */
export function logoutFromServer(): Promise<LogoutResult> {
  if (logoutTask) {
    return logoutTask;
  }
  logoutTask = revokeThenClear().finally(() => {
    logoutTask = null;
  });
  return logoutTask;
}

async function revokeThenClear(): Promise<LogoutResult> {
  let result: LogoutResult = 'unconfirmed';
  if (currentAuthorization()) {
    try {
      await request.post('/api/auth/logout');
      result = 'revoked';
    } catch {
      result = 'unconfirmed';
    }
  }
  clearAccessToken();
  return result;
}
