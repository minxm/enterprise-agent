/** 未登录访问业务路由时，只跳到登录页，并把当前地址交给登录成功后的回跳。 */
export function loginRedirect(pathname: string, search = ''): { pathname: '/login'; state: { from: string } } {
  return { pathname: '/login', state: { from: `${pathname}${search}` } };
}

/** 只接受站内路径，避免把登录回跳到外部地址或再次打开登录页。 */
export function safeNextPath(from: unknown): string {
  if (typeof from !== 'string') {
    return '/dashboard';
  }
  const path = from.trim();
  if (path === '' || path === '/' || path === '/login' || path.startsWith('/login?') || path.startsWith('/login/')) {
    return '/dashboard';
  }
  if (!path.startsWith('/') || path.startsWith('//') || path.includes('://') || path.includes('\\')) {
    return '/dashboard';
  }
  return path;
}
