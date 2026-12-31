import { Navigate, createBrowserRouter } from 'react-router-dom';
import { setUnauthorizedHandler } from '../api/request';
import RequireAuth from '../auth/RequireAuth';
import MainLayout from '../layouts/MainLayout';
import NotFound from '../pages/NotFound';
import ApprovalDetailPage from '../pages/approvals/detail';
import ApprovalsPage from '../pages/approvals';
import ContractsPage from '../pages/contracts';
import ContractDetailPage from '../pages/contracts/detail';
import DashboardPage from '../pages/dashboard';
import KnowledgeQaPage from '../pages/knowledge';
import InvitePage from '../pages/invite';
import InvitationsPage from '../pages/invitations';
import MembersPage from '../pages/members';
import PoliciesPage from '../pages/policies';
import LoginPage from '../pages/login';
import MemoryPage from '../pages/memory';
import ReviewsPage from '../pages/reviews';
import RegisterPage from '../pages/register';

export const router = createBrowserRouter([
  { path: '/login', element: <LoginPage /> },
  { path: '/register', element: <RegisterPage /> },
  { path: '/invite', element: <InvitePage /> },
  {
    path: '/',
    element: <RequireAuth />,
    children: [
      {
        element: <MainLayout />,
        children: [
          { index: true, element: <Navigate to="/dashboard" replace /> },
          { path: 'dashboard', element: <DashboardPage /> },
          { path: 'contracts', element: <ContractsPage /> },
          { path: 'contracts/:contractId', element: <ContractDetailPage /> },
          { path: 'reviews', element: <ReviewsPage /> },
          { path: 'approvals', element: <ApprovalsPage /> },
          { path: 'approvals/:approvalId', element: <ApprovalDetailPage /> },
          { path: 'knowledge', element: <KnowledgeQaPage /> },
          { path: 'memories', element: <MemoryPage /> },
          { path: 'members', element: <MembersPage /> },
          { path: 'invitations', element: <InvitationsPage /> },
          { path: 'policies', element: <PoliciesPage /> },
          { path: '*', element: <NotFound /> },
        ],
      },
    ],
  },
]);

setUnauthorizedHandler(() => {
  if (router.state.location.pathname === '/login') {
    return;
  }
  const from = `${router.state.location.pathname}${router.state.location.search}`;
  void router.navigate('/login', { replace: true, state: { from } });
});
