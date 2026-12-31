import {
  AuditOutlined,
  CheckSquareOutlined,
  DashboardOutlined,
  FileTextOutlined,
  ProfileOutlined,
  ReadOutlined,
  SnippetsOutlined,
  TeamOutlined,
  UserAddOutlined,
} from '@ant-design/icons';
import { Button, Layout, Menu } from 'antd';
import { useEffect, useState } from 'react';
import { Outlet, useLocation, useNavigate } from 'react-router-dom';
import { listInvitations } from '../api/invitations';
import { listMembers } from '../api/members';
import { listPolicies } from '../api/policies';
import { logoutFromServer } from '../auth/logout';
import { useAppStore } from '../stores/appStore';

const { Header, Sider, Content } = Layout;

const baseMenuItems = [
  { key: '/dashboard', icon: <DashboardOutlined />, label: '工作台' },
  { key: '/contracts', icon: <FileTextOutlined />, label: '合同管理' },
  { key: '/reviews', icon: <AuditOutlined />, label: '智能审核' },
  { key: '/approvals', icon: <CheckSquareOutlined />, label: '审批中心' },
  { key: '/knowledge', icon: <ReadOutlined />, label: '知识与合同' },
  { key: '/memories', icon: <ProfileOutlined />, label: '长期记忆' },
];

const memberMenuItem = { key: '/members', icon: <TeamOutlined />, label: '成员管理' };
const invitationMenuItem = { key: '/invitations', icon: <UserAddOutlined />, label: '员工邀请' };
const policyMenuItem = { key: '/policies', icon: <SnippetsOutlined />, label: '条款库' };

/** 没有对应管理权限时不放成员、邀请或条款库入口。页面和接口仍会拒绝直接访问。 */
export function navigationItems(
  canManageInvitations: boolean,
  canManageMembers = false,
  canManagePolicies = false,
) {
  const items = [...baseMenuItems];
  if (canManagePolicies) {
    items.push(policyMenuItem);
  }
  if (canManageMembers) {
    items.push(memberMenuItem);
  }
  if (canManageInvitations) {
    items.push(invitationMenuItem);
  }
  return items;
}

export default function MainLayout() {
  const navigate = useNavigate();
  const location = useLocation();
  const [logoutPending, setLogoutPending] = useState(false);
  const [canManageInvitations, setCanManageInvitations] = useState(false);
  const [canManageMembers, setCanManageMembers] = useState(false);
  const [canManagePolicies, setCanManagePolicies] = useState(false);
  const collapsed = useAppStore((state) => state.sidebarCollapsed);
  const setSidebarCollapsed = useAppStore((state) => state.setSidebarCollapsed);
  const menuItems = navigationItems(canManageInvitations, canManageMembers, canManagePolicies);
  const selectedKey =
    menuItems.find((item) => location.pathname === item.key || location.pathname.startsWith(`${item.key}/`))?.key ??
    '';

  useEffect(() => {
    let cancelled = false;
    void listInvitations()
      .then(() => {
        if (!cancelled) {
          setCanManageInvitations(true);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setCanManageInvitations(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    void listMembers()
      .then(() => {
        if (!cancelled) {
          setCanManageMembers(true);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setCanManageMembers(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    void listPolicies()
      .then(() => {
        if (!cancelled) {
          setCanManagePolicies(true);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setCanManagePolicies(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const logout = () => {
    if (logoutPending) {
      return;
    }
    setLogoutPending(true);
    void logoutFromServer().then((result) => {
      navigate('/login', {
        replace: true,
        state: result === 'revoked' ? undefined : { logoutUnconfirmed: true },
      });
    });
  };

  return (
    <Layout className="app-shell">
      <Sider className="app-sider" collapsible collapsed={collapsed} onCollapse={setSidebarCollapsed} theme="dark">
        <div
          style={{
            height: 64,
            display: 'flex',
            alignItems: 'center',
            justifyContent: collapsed ? 'center' : 'flex-start',
            paddingInline: collapsed ? 0 : 24,
            color: '#fff',
            fontWeight: 600,
          }}
        >
          {collapsed ? 'EA' : 'Enterprise Agent'}
        </div>
        <Menu
          theme="dark"
          mode="inline"
          selectedKeys={selectedKey ? [selectedKey] : []}
          items={menuItems}
          onClick={({ key }) => navigate(key)}
        />
      </Sider>
      <Layout className="app-main">
        <Header
          style={{
            background: '#fff',
            paddingInline: 24,
            fontSize: 16,
            fontWeight: 600,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
          }}
        >
          <span>Enterprise Agent</span>
          <Button onClick={logout} disabled={logoutPending}>退出</Button>
        </Header>
        <Content className="app-content">
          <Outlet />
        </Content>
      </Layout>
    </Layout>
  );
}
