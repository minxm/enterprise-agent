import { Navigate, createBrowserRouter } from 'react-router-dom';
import MainLayout from '../layouts/MainLayout';
import NotFound from '../pages/NotFound';
import ApprovalDetailPage from '../pages/approvals/detail';
import ApprovalsPage from '../pages/approvals';
import ContractsPage from '../pages/contracts';
import ContractReviewPage from '../pages/contracts/detail';
import DashboardPage from '../pages/dashboard';
import KnowledgeQaPage from '../pages/knowledge';
import MemoryPage from '../pages/memory';

export const router = createBrowserRouter([
  {
    path: '/',
    element: <MainLayout />,
    children: [
      { index: true, element: <Navigate to="/dashboard" replace /> },
      { path: 'dashboard', element: <DashboardPage /> },
      { path: 'contracts', element: <ContractsPage /> },
      { path: 'contracts/:contractId', element: <ContractReviewPage /> },
      { path: 'reviews', element: <ContractsPage /> },
      { path: 'approvals', element: <ApprovalsPage /> },
      { path: 'approvals/:approvalId', element: <ApprovalDetailPage /> },
      { path: 'knowledge', element: <KnowledgeQaPage /> },
      { path: 'memories', element: <MemoryPage /> },
      { path: '*', element: <NotFound /> },
    ],
  },
]);
