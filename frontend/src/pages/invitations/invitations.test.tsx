import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { navigationItems } from '../../layouts/MainLayout';
import LoginPage from '../login';
import RegisterPage from '../register';
import { InviteScreen } from '../invite';
import { InvitationsScreen } from './index';

const preview = {
  tenantName: '示例企业',
  loginName: 'invited.user',
  roleName: '审批人',
  expiresAt: '2026-12-25T06:00:00Z',
};

describe('employee invitation screens', () => {
  it('shows the admin list, status, copy action, and revoke action', () => {
    const html = renderToStaticMarkup(
      <InvitationsScreen
        allowed
        link="/invite#reg-example.token"
        items={[{
          id: 'invite-1',
          loginName: 'invited.user',
          roleCode: 'approver',
          status: 'pending',
          expiresAt: '2026-12-25T06:00:00Z',
          usedAt: null,
          revokedAt: null,
          createdAt: '2026-12-18T06:00:00Z',
        }]}
        onCreate={() => undefined}
        onRevoke={() => undefined}
        onCopy={() => undefined}
      />,
    );

    expect(html).toContain('创建邀请');
    expect(html).toContain('复制邀请链接');
    expect(html).toContain('待接受');
    expect(html).toMatch(/撤\s*销/);
    expect(html).toContain('审批人');
    expect(html).not.toContain('租户管理员');
  });

  it('hides the management entry and form from an employee', () => {
    const html = renderToStaticMarkup(
      <InvitationsScreen allowed={false} items={[]} onCreate={() => undefined} onRevoke={() => undefined} onCopy={() => undefined} />,
    );

    expect(html).toContain('无权管理员工邀请');
    expect(html).not.toContain('创建邀请');
    expect(navigationItems(false).map((item) => item.label)).not.toContain('员工邀请');
    expect(navigationItems(true).map((item) => item.label)).toContain('员工邀请');
  });

  it('loads the acceptance form without a tenant or role editor', () => {
    const html = renderToStaticMarkup(
      <InviteScreen phase="ready" preview={preview} onSubmit={() => undefined} />,
    );

    expect(html).toContain('接受邀请');
    expect(html).toContain('示例企业');
    expect(html).toContain('invited.user');
    expect(html).toContain('审批人');
    expect(html).toContain('确认密码');
    expect(html).not.toContain('租户编码');
    expect(html).not.toContain('tenant_admin');
  });

  it('shows invalid and expired invitations', () => {
    expect(renderToStaticMarkup(<InviteScreen phase="invalid" onSubmit={() => undefined} />)).toContain('邀请链接无效');
    expect(renderToStaticMarkup(
      <InviteScreen phase="error" message="邀请已过期" onSubmit={() => undefined} />,
    )).toContain('邀请已过期');
  });

  it('keeps login and enterprise registration pages available', () => {
    const login = renderToStaticMarkup(
      <MemoryRouter>
        <LoginPage />
      </MemoryRouter>,
    );
    const register = renderToStaticMarkup(
      <MemoryRouter>
        <RegisterPage />
      </MemoryRouter>,
    );
    const accepted = renderToStaticMarkup(
      <MemoryRouter initialEntries={[{ pathname: '/login', state: { invitationAccepted: true, tenantCode: 'reg-example', username: 'invited.user' } }]}>
        <LoginPage />
      </MemoryRouter>,
    );

    expect(login).toContain('注册企业');
    expect(login).not.toContain('企业注册成功');
    expect(register).toContain('创建企业账号');
    expect(accepted).toContain('邀请已接受，请使用以下信息登录');
    expect(accepted).toContain('注册企业');
  });
});
