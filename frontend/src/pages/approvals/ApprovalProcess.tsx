import { Alert, Tag, Typography } from 'antd';
import { formatApprovalTime, type ApprovalAuditView, type ApprovalView } from '../../approval/catalog';
import { approvalProcessSteps, type ProcessStepState } from '../../approval/process';

const STATE_LABELS: Record<ProcessStepState, string> = {
  complete: '已完成',
  partial: '部分完成',
  current: '已开始，未收尾',
  failed: '失败',
  waiting: '等待中',
  untraceable: '不可追溯',
  not_applicable: '不适用',
};

const STATE_COLORS: Record<ProcessStepState, string> = {
  complete: 'green',
  partial: 'gold',
  current: 'processing',
  failed: 'red',
  waiting: 'gold',
  untraceable: 'default',
  not_applicable: 'default',
};

export default function ApprovalProcess({
  task,
  audits,
}: {
  task: ApprovalView;
  audits: readonly ApprovalAuditView[];
}) {
  const steps = approvalProcessSteps(task, audits);
  return (
    <section data-testid="approval-process">
      <Alert
        type="info"
        showIcon
        title="过程状态按服务端已保存的审批、Agent 执行和报告记录展示。文件解析与知识检索目前没有独立持久化事件，因此标记为不可追溯。"
        style={{ marginBottom: 16 }}
      />
      <ol style={{ margin: 0, paddingLeft: 24 }}>
        {steps.map((step) => (
          <li key={step.key} data-testid={`process-step-${step.key}`} style={{ padding: '0 0 18px 4px' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <Typography.Text strong>{step.title}</Typography.Text>
              <Tag color={STATE_COLORS[step.state]}>{STATE_LABELS[step.state]}</Tag>
              {step.at ? <Typography.Text type="secondary">服务端记录时间：{formatApprovalTime(step.at)}</Typography.Text> : null}
            </div>
            <Typography.Paragraph type="secondary" style={{ margin: '4px 0 0' }}>
              {step.summary}
            </Typography.Paragraph>
          </li>
        ))}
      </ol>
    </section>
  );
}
