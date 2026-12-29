import { Alert, Space, Tag, Typography } from 'antd';
import type { ModelRisk } from '../approval/catalog';
import { AGENT_LABELS, label, type Collaboration } from '../approval/collaboration';

const AGENT_STATE: Record<string, [string, string]> = {
  succeeded: ['完成', 'green'],
  partial: ['部分完成', 'orange'],
  failed: ['失败', 'red'],
  skipped: ['未执行', 'default'],
};
const CHECK_STATE: Record<string, [string, string]> = {
  satisfied: ['通过', 'green'],
  attention: ['需关注', 'orange'],
  missing: ['缺失', 'red'],
  unverified: ['待确认', 'default'],
};
const LEVELS: Record<string, string> = { high: '高', medium: '中', low: '低', none: '未发现风险', unknown: '无法判断' };
const ADVICE: Record<string, string> = {
  priority_review: '存在高风险，建议重点复核',
  manual_completion: '审查不完整，需人工补充审查',
  standard_review: '建议逐项复核',
  routine_review: '可按常规流程审批',
  unavailable: '无协同结论，需人工审查',
};
const ERRORS: Record<string, string> = {
  timeout: '超时',
  model_error: '模型调用失败',
  invalid_output: '输出格式无效',
  incomplete_output: '输出不完整',
  no_verified_evidence: '摘录无法核实',
  capacity_limit: '合同过长，仅覆盖重点批次',
  upstream_unavailable: '模型服务不可用',
  model_unavailable: '模型未启用或不可用',
  source_unsupported: '原文来源不支持',
  internal_error: '内部错误',
  orchestration_error: '协作流程异常',
  agents_failed: '专业 Agent 均失败',
};
const INPUTS: Record<string, string> = { clauses_and_text: '接收条款分析结果 + 原文', contract_text: '依据合同原文' };
const SEARCH: Record<string, string> = { rag: '混合检索', local: '关键词定位（检索不可用或无命中）', mixed: '混合检索与关键词定位' };
const SOURCE: Record<string, string> = { model: '模型生成', default: '默认计划', rules: '规则生成', skipped: '未执行' };

export default function CollaborationFacts({ info, risks }: { info: Collaboration; risks: ModelRisk[] }) {
  const priorities = info.priorityRiskIds.flatMap((id) => risks.filter((risk) => risk.riskId === id));
  return (
    <Space direction="vertical" size={12} style={{ display: 'flex', marginBottom: 16 }} data-testid="collaboration">
      <section>
        <Typography.Title level={5} style={{ margin: 0 }}>
          多 Agent 协同结论
        </Typography.Title>
        <Space wrap size={4} style={{ margin: '8px 0' }}>
          <Tag color={info.overallRiskLevel === 'high' ? 'red' : 'blue'}>综合风险：{label(LEVELS, info.overallRiskLevel)}</Tag>
          <Tag>{label(ADVICE, info.recommendation)}</Tag>
          {info.contractType ? <Tag>合同类型：{info.contractType}</Tag> : null}
        </Space>
        <div>{info.summary}</div>
        {priorities.length ? <div>建议核对顺序：{priorities.map((risk) => `${risk.riskId} ${risk.riskCategory}`).join(' → ')}</div> : null}
        {info.coverage && info.coverage.assignedBatches < info.coverage.totalBatches ? (
          <Typography.Text type="warning">
            合同共 {info.coverage.totalBatches} 批，本次分配了其中 {info.coverage.assignedBatches} 批重点内容。
          </Typography.Text>
        ) : null}
      </section>
      {info.conflicts.length ? (
        <Alert type="warning" showIcon message="协作结果需人工确认" description={info.conflicts.map((item, i) => <div key={i}>{item}</div>)} />
      ) : null}
      <section>
        <Typography.Text strong>Agent 分工与执行</Typography.Text>
        <div style={{ marginTop: 6 }}>
          <Tag color="purple">协调 Agent</Tag>
          任务规划：{label(SOURCE, info.planning)}；结果汇总：{label(SOURCE, info.synthesis)}
          {Object.keys(SEARCH).includes(info.evidenceSearch) ? `；证据定位：${SEARCH[info.evidenceSearch]}` : ''}
        </div>
        {info.agents.map((agent) => {
          const [state, color] = AGENT_STATE[agent.status];
          return (
            <div key={agent.agent} data-testid={`agent-${agent.agent}`} style={{ marginTop: 8 }}>
              <Tag>{label(AGENT_LABELS, agent.agent)} Agent</Tag>
              <Tag color={color}>{state}</Tag>
              {agent.unitsTotal > 0
                ? `子任务 ${agent.unitsSucceeded}/${agent.unitsTotal}，采纳 ${agent.acceptedItems} 条` +
                  (agent.rejectedItems ? `，舍弃 ${agent.rejectedItems} 条` : '') +
                  `，${(agent.durationMs / 1000).toFixed(1)} 秒`
                : ''}
              {agent.errorCode ? <Typography.Text type="danger"> {label(ERRORS, agent.errorCode)}</Typography.Text> : null}
              {agent.status !== 'skipped' ? (
                <div>
                  <Typography.Text type="secondary">
                    {agent.task}；{label(INPUTS, agent.input)}
                  </Typography.Text>
                </div>
              ) : null}
            </div>
          );
        })}
      </section>
      {info.checks.length ? (
        <section>
          <Typography.Text strong>合规检查</Typography.Text>
          <Typography.Text type="secondary">（按内置合同要素清单核对，不构成合法性判断）</Typography.Text>
          {info.checks.map((check) => {
            const [state, color] = CHECK_STATE[check.status];
            return (
              <div key={check.checkId} data-testid="compliance-check" style={{ marginTop: 8 }}>
                <Tag color={color}>{state}</Tag>
                <Typography.Text strong>{check.title}</Typography.Text>：{check.finding}
                {check.recommendation ? ` 建议：${check.recommendation}` : ''}
                {check.excerpt ? <Quote index={check.chunkIndex} text={check.excerpt} /> : null}
              </div>
            );
          })}
        </section>
      ) : null}
      {info.clauses.length ? (
        <details data-testid="clauses">
          <summary style={{ cursor: 'pointer' }}>
            <Typography.Text strong>关键条款（{info.clauses.length} 项）</Typography.Text>
          </summary>
          {info.clauses.map((clause) => (
            <div key={clause.clauseId} style={{ marginTop: 8 }}>
              {clause.clauseId} {clause.title}
              {clause.obligation ? `：${clause.obligation}` : ''}
              <Quote index={clause.chunkIndex} text={clause.excerpt} />
            </div>
          ))}
        </details>
      ) : null}
    </Space>
  );
}

function Quote({ index, text }: { index?: number; text: string }) {
  return (
    <div>
      <Typography.Text type="secondary">
        分块 {index} 原文：{text}
      </Typography.Text>
    </div>
  );
}
