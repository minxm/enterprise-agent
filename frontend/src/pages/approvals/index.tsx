import { Alert, Button, Card, Space, Table, Tag, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { fetchApprovalCenter } from '../../api/approvals';
import {
  approvalErrorText,
  approvalCenterDecisionLabel,
  formatApprovalTime,
  reportAvailabilityLabel,
  reviewLifecycleLabel,
  reviewLifecycle,
  type ApprovalCenterView,
} from '../../approval/catalog';

export default function ApprovalsPage() {
  const navigate = useNavigate();
  const [items, setItems] = useState<ApprovalCenterView[]>([]);
  const [loading, setLoading] = useState(true);
  const [pageError, setPageError] = useState<string>();

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setItems(await fetchApprovalCenter());
      setPageError(undefined);
    } catch (error: unknown) {
      setItems([]);
      setPageError(approvalErrorText(error));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const columns: ColumnsType<ApprovalCenterView> = [
    {
      title: '合同名称',
      key: 'contract',
      ellipsis: true,
      width: 260,
      render: (_value, task) => task.contractTitle || task.contractNo || task.contractId,
    },
    {
      title: '人工审批状态',
      dataIndex: 'status',
      width: 100,
      render: (_value: string, task) => <Tag>{approvalCenterDecisionLabel(task)}</Tag>,
    },
    {
      title: '智能审查状态',
      key: 'reviewStatus',
      width: 170,
      render: (_value, task) => {
        const state = reviewLifecycle(task);
        const color = state === 'failed' ? 'red' : state === 'partial' ? 'gold' : state === 'running' ? 'processing' : state === 'complete' ? 'green' : 'default';
        return <Tag color={color}>{reviewLifecycleLabel(task)}</Tag>;
      },
    },
    {
      title: '审查结论',
      dataIndex: 'reviewConclusion',
      ellipsis: true,
      width: 260,
      render: (value: string | null | undefined) => value || '报告尚未生成',
    },
    {
      title: '风险数量',
      dataIndex: 'riskCount',
      width: 90,
      render: (value: number | null | undefined) => typeof value === 'number' ? value : '—',
    },
    {
      title: '审查报告',
      key: 'report',
      width: 190,
      render: (_value, task) => (
        <Space size={8}>
          <Tag color={task.reportAvailable ? 'blue' : reviewLifecycle(task) === 'failed' ? 'red' : 'default'}>
            {reportAvailabilityLabel(task)}
          </Tag>
          <Button type="link" onClick={() => navigate(`/approvals/${task.approvalId}`)}>
            {task.reportAvailable ? '查看报告' : '查看过程'}
          </Button>
        </Space>
      ),
    },
    {
      title: '创建时间',
      dataIndex: 'createdAt',
      width: 180,
      render: (value: string | null | undefined) => formatApprovalTime(value),
    },
  ];

  return (
    <Space direction="vertical" size={16} style={{ display: 'flex' }}>
      <Typography.Title level={3} style={{ margin: 0 }}>
        审批中心
      </Typography.Title>
      <Typography.Paragraph type="secondary" style={{ margin: 0 }}>
        显示当前租户最近 100 条审批任务。智能审查状态和人工审批状态分开展示；报告及过程记录以服务端已保存数据为准。
      </Typography.Paragraph>
      <Card>
        <Space direction="vertical" size={16} style={{ display: 'flex' }}>
          <Button onClick={() => void load()} disabled={loading}>
            刷新
          </Button>
          {pageError ? <Alert type="error" showIcon message={pageError} /> : null}
          <Table
            rowKey="approvalId"
            columns={columns}
            dataSource={items}
            loading={loading}
            pagination={false}
            scroll={{ x: 1350 }}
            locale={{ emptyText: pageError ? '列表没有加载成功' : '还没有审批任务' }}
          />
        </Space>
      </Card>
    </Space>
  );
}
