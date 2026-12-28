import { describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { navigationItems } from '../../layouts/MainLayout';
import type { MemberItem } from '../../api/members';
import { EMPLOYEE_ROLE_OPTIONS, MembersScreen } from './index';

vi.mock('../../api/members', async () => {
  const actual = await vi.importActual<typeof import('../../api/members')>('../../api/members');
  return {
    ...actual,
    listMembers: vi.fn(),
    disableMember: vi.fn(),
    changeMemberRole: vi.fn(),
  };
});

const admin: MemberItem = {
  id: 'admin-1',
  loginName: 'owner',
  displayName: '管理员',
  status: 'active',
  roles: [{ code: 'tenant_admin', name: '租户管理员' }],
  createdAt: '2026-12-24T05:00:00Z',
};

const employee: MemberItem = {
  id: 'emp-1',
  loginName: 'clerk',
  displayName: '员工',
  status: 'active',
  roles: [{ code: 'contract_manager', name: '合同管理员' }],
  createdAt: '2026-12-24T05:00:00Z',
};

const disabledEmployee: MemberItem = {
  ...employee,
  id: 'emp-2',
  loginName: 'clerk2',
  status: 'disabled',
};

describe('member management screens', () => {
  it('shows the admin member list and employee actions', () => {
    const html = renderToStaticMarkup(
      <MembersScreen
        allowed
        items={[admin, employee, disabledEmployee]}
        onDraftRole={() => undefined}
        onChangeRole={() => undefined}
        onDisable={() => undefined}
      />,
    );

    expect(html).toContain('成员管理');
    expect(html).toContain('owner');
    expect(html).toContain('clerk');
    expect(html).toContain('租户管理员');
    expect(html).toContain('合同管理员');
    expect(html).toMatch(/调\s*整\s*角\s*色/);
    expect(html).toMatch(/停\s*用/);
    expect(navigationItems(false, true).map((item) => item.label)).toContain('成员管理');
    expect(navigationItems(true, true).map((item) => item.label)).toEqual(
      expect.arrayContaining(['成员管理', '员工邀请']),
    );
  });

  it('hides the member menu and page from an employee', () => {
    const html = renderToStaticMarkup(
      <MembersScreen
        allowed={false}
        items={[]}
        onDraftRole={() => undefined}
        onChangeRole={() => undefined}
        onDisable={() => undefined}
      />,
    );

    expect(html).toContain('无权管理成员');
    expect(html).not.toContain('调整角色');
    expect(navigationItems(false, false).map((item) => item.label)).not.toContain('成员管理');
    expect(navigationItems(true, false).map((item) => item.label)).not.toContain('成员管理');
  });

  it('limits role choices to the two employee roles', () => {
    expect(EMPLOYEE_ROLE_OPTIONS.map((option) => option.value)).toEqual(['contract_manager', 'approver']);
    expect(EMPLOYEE_ROLE_OPTIONS.map((option) => option.label)).toEqual(['合同管理员', '审批人']);
    const html = renderToStaticMarkup(
      <MembersScreen
        allowed
        items={[employee]}
        onDraftRole={() => undefined}
        onChangeRole={() => undefined}
        onDisable={() => undefined}
      />,
    );
    expect(html).toContain('合同管理员');
    expect(html).not.toContain('tenant_admin');
    expect(html).not.toContain('租户管理员');
  });

  it('does not offer role or disable actions on the admin row', () => {
    const html = renderToStaticMarkup(
      <MembersScreen
        allowed
        items={[admin]}
        onDraftRole={() => undefined}
        onChangeRole={() => undefined}
        onDisable={() => undefined}
      />,
    );

    expect(html).toContain('owner');
    expect(html).not.toMatch(/调\s*整\s*角\s*色/);
    expect(html).not.toContain('停 用');
  });

  it('hides disable on an already disabled employee and shows operation errors', () => {
    const disabledHtml = renderToStaticMarkup(
      <MembersScreen
        allowed
        items={[disabledEmployee]}
        onDraftRole={() => undefined}
        onChangeRole={() => undefined}
        onDisable={() => undefined}
      />,
    );
    expect(disabledHtml).toMatch(/调\s*整\s*角\s*色/);
    expect(disabledHtml).toContain('停用');
    expect(disabledHtml).not.toContain('停 用');

    const errorHtml = renderToStaticMarkup(
      <MembersScreen
        allowed
        items={[employee]}
        error="不能停用当前账号"
        onDraftRole={() => undefined}
        onChangeRole={() => undefined}
        onDisable={() => undefined}
      />,
    );
    expect(errorHtml).toContain('不能停用当前账号');
  });
});
