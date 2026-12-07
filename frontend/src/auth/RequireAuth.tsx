import { Navigate, Outlet, useLocation } from 'react-router-dom';
import { restoreAccessToken } from '../api/request';
import { loginRedirect } from './redirect';

/** 业务路由唯一的认证入口。未登录时只跳转，不渲染登录表单。 */
export default function RequireAuth() {
  const location = useLocation();
  const token = restoreAccessToken();
  if (!token) {
    const redirect = loginRedirect(location.pathname, location.search);
    return <Navigate to={redirect.pathname} replace state={redirect.state} />;
  }
  return <Outlet />;
}
