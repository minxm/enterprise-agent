import {
  storedExecutionEvents,
  storedExecutionState,
  storedReview,
  type ApprovalAuditView,
  type ApprovalView,
} from './catalog';

export type ProcessStepState = 'complete' | 'partial' | 'current' | 'failed' | 'waiting' | 'untraceable' | 'not_applicable';

export interface ApprovalProcessStep {
  key: string;
  title: string;
  state: ProcessStepState;
  at?: string;
  summary: string;
}

export function approvalProcessSteps(task: ApprovalView, audits: readonly ApprovalAuditView[]): ApprovalProcessStep[] {
  const events = storedExecutionEvents(task.reviewResult);
  const executionState = storedExecutionState(task.reviewResult);
  const candidate = storedReview(task.reviewResult);
  const review = candidate
    && candidate.contractId === task.contractId
    && (!task.fileId || candidate.fileId === task.fileId)
    && (!task.versionId || candidate.versionId === task.versionId)
    ? candidate
    : null;
  const eventAt = (name: string) => [...events].reverse().find((event) => event.event === name)?.recordedAt;
  const createAt = audits.find((item) => item.action === 'approval.create')?.createdAt ?? undefined;
  const hasCreate = audits.some((item) => item.action === 'approval.create');
  const hasReport = review !== null;
  const failedAt = eventAt('run_failed');
  const running = !hasReport && (executionState === 'running' || executionState === 'resuming');

  let modelState: ProcessStepState = 'untraceable';
  let modelSummary = '没有可确认的 Agent 结果事件。';
  let modelAt: string | undefined;
  if (review?.method === 'keyword_fallback' || review?.modelReviewStatus === 'failed') {
    modelState = 'failed';
    modelSummary = '模型结构化审查没有可采用的已核实风险；当前报告来自关键词降级审查。';
    modelAt = eventAt('review_ready');
  } else if (review) {
    const partial = review.method === 'model_structured_partial' || review.modelReviewStatus === 'partial';
    modelState = partial ? 'partial' : 'complete';
    modelSummary = partial
      ? `模型审查部分完成，保存了 ${review.risks.length} 条通过原文核验的风险。`
      : `审查报告已保存，包含 ${review.risks.length} 条通过原文核验的模型风险。`;
    if (review.collaboration) {
      modelSummary = `多 Agent 协同${modelSummary}`;
    }
    modelAt = eventAt('review_ready');
  } else if (executionState === 'failed') {
    modelState = 'failed';
    modelSummary = '已记录 Agent 执行失败，未找到已保存的审查报告。';
    modelAt = failedAt;
  } else if (running) {
    modelState = 'current';
    modelSummary = '已记录执行开始，但尚无结束事件；该记录不能区分仍在运行或进程中断。';
    modelAt = eventAt('run_started');
  }

  let verificationState: ProcessStepState = 'untraceable';
  let verificationSummary = '系统没有单独保存摘录核验事件。';
  if (review?.method === 'model_structured' || review?.method === 'model_structured_partial') {
    verificationState = 'complete';
    verificationSummary = `最终报告只包含通过对应文本分块核验的风险（${review.risks.length} 条）；拒绝数量没有随报告保存。`;
    if (review.collaboration) {
      const dropped = review.collaboration.agents.reduce((sum, agent) => sum + agent.rejectedItems, 0);
      verificationSummary = `多 Agent 协同结果保留 ${review.risks.length} 条通过原文核验的风险；各 Agent 共舍弃 ${dropped} 条无效、无法核实或超出上限的输出。`;
    }
  } else if (review?.method === 'keyword_fallback') {
    verificationState = 'not_applicable';
    verificationSummary = '本次采用关键词降级结果，没有模型结构化风险可展示。';
  }

  let reportState: ProcessStepState = 'untraceable';
  let reportSummary = '没有持久化报告，也没有可确认的执行状态。';
  let reportAt: string | undefined;
  if (hasReport) {
    reportState = 'complete';
    reportSummary = '审查报告已与当前审批任务及其合同文件版本关联并保存。';
    reportAt = eventAt('review_ready');
    if (!reportAt) reportSummary += ' 该历史记录没有可恢复的报告生成时间。';
  } else if (executionState === 'failed') {
    reportState = 'failed';
    reportSummary = '审查执行失败，未发现已保存报告。';
    reportAt = failedAt;
  } else if (running) {
    reportState = 'current';
    reportSummary = '尚未保存报告；存在开始事件但没有结束事件。';
    reportAt = eventAt('run_started');
  }

  const approvalRequiredAt = eventAt('approval_required');
  let humanQueueState: ProcessStepState = 'untraceable';
  let humanQueueSummary = '尚无可追溯的人工审批入队事件。';
  if (task.status === 'pending' && hasReport) {
    humanQueueState = 'waiting';
    humanQueueSummary = '审查报告已保存，审批任务等待人工决定。';
  } else if (task.status === 'approved' || task.status === 'rejected') {
    humanQueueState = 'complete';
    humanQueueSummary = approvalRequiredAt
      ? 'Agent 已发出等待人工审批事件，任务随后完成决定。'
      : '审批决定已保存；历史记录未单独保存入队事件。';
  }

  const decisionAudit = audits.find((item) =>
    (task.status === 'approved' && item.action === 'approval.approve')
    || (task.status === 'rejected' && item.action === 'approval.reject'),
  );
  const decisionState: ProcessStepState =
    task.status === 'approved' || task.status === 'rejected' ? 'complete' : hasReport ? 'waiting' : 'untraceable';
  const decisionSummary = task.status === 'approved'
    ? '审批已批准。'
    : task.status === 'rejected'
      ? `审批已驳回。${task.reason ? `原因：${task.reason}` : ''}`
      : hasReport
        ? '等待人工审批。'
        : '人工审批尚未开始，审查报告未就绪。';

  return [
    {
      key: 'request',
      title: '接收审批申请',
      state: hasCreate ? 'complete' : 'untraceable',
      at: createAt,
      summary: hasCreate ? '审批任务已创建并持久化。' : '没有读取到审批创建事件。',
    },
    {
      key: 'parse',
      title: '合同文件解析',
      state: 'untraceable',
      summary: '当前没有单独持久化的文件解析事件，不能确认具体状态。',
    },
    {
      key: 'knowledge',
      title: '知识库检索',
      state: 'untraceable',
      summary: '当前没有单独持久化的知识检索事件，不能确认具体状态。',
    },
    {
      key: 'review',
      title: 'AI 风险审查',
      state: modelState,
      at: modelAt,
      summary: modelSummary,
    },
    {
      key: 'verification',
      title: '风险依据核验',
      state: verificationState,
      at: eventAt('review_ready'),
      summary: verificationSummary,
    },
    {
      key: 'report',
      title: '生成审查报告',
      state: reportState,
      at: reportAt,
      summary: reportSummary,
    },
    {
      key: 'human-queue',
      title: '等待人工审批',
      state: humanQueueState,
      at: approvalRequiredAt,
      summary: humanQueueSummary,
    },
    {
      key: 'decision',
      title: '人工审批完成',
      state: decisionState,
      at: decisionAudit?.createdAt ?? task.decidedAt ?? undefined,
      summary: decisionSummary,
    },
  ];
}
