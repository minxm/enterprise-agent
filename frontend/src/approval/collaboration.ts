export type ReviewMode = 'single' | 'multi_agent';
export type CollaborationStatus = 'complete' | 'partial' | 'failed';
export type AgentStatus = 'succeeded' | 'partial' | 'failed' | 'skipped';
export type CheckStatus = 'satisfied' | 'attention' | 'missing' | 'unverified';

export interface AgentRun {
  agent: string;
  task: string;
  input: string;
  status: AgentStatus;
  errorCode: string;
  unitsTotal: number;
  unitsSucceeded: number;
  acceptedItems: number;
  rejectedItems: number;
  durationMs: number;
}

export interface ContractClause {
  clauseId: string;
  title: string;
  obligation: string;
  excerpt: string;
  chunkIndex: number;
}

export interface ComplianceCheck {
  checkId: string;
  title: string;
  status: CheckStatus;
  finding: string;
  recommendation: string;
  excerpt: string;
  chunkIndex?: number;
}

export interface Collaboration {
  status: CollaborationStatus;
  errorCode: string;
  planning: string;
  synthesis: string;
  contractType: string;
  summary: string;
  overallRiskLevel: string;
  recommendation: string;
  priorityRiskIds: string[];
  coverage?: { totalBatches: number; assignedBatches: number };
  evidenceSearch: string;
  agents: AgentRun[];
  clauses: ContractClause[];
  checks: ComplianceCheck[];
  conflicts: string[];
}

export const AGENT_LABELS: Record<string, string> = {
  clause_analysis: '条款分析',
  risk_identification: '风险识别',
  compliance_check: '合规检查',
};

const AGENTS: AgentStatus[] = ['succeeded', 'partial', 'failed', 'skipped'];
const CHECKS: CheckStatus[] = ['satisfied', 'attention', 'missing', 'unverified'];

type Row = Record<string, unknown>;

function row(value: unknown): Row {
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as Row) : {};
}
function rows(value: unknown): Row[] {
  return Array.isArray(value) ? value.filter((item) => item && typeof item === 'object') : [];
}
function text(value: unknown): string {
  return typeof value === 'string' ? value : '';
}
function count(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0 ? value : undefined;
}
export function texts(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : [];
}
export function label(map: Record<string, string>, key: string): string {
  return Object.prototype.hasOwnProperty.call(map, key) ? map[key] : key;
}

export function readCollaboration(value: unknown, reviewStatus: string | undefined): Collaboration | undefined {
  const info = row(value);
  const status = info.status;
  if (info.mode !== 'multi_agent' || (status !== 'complete' && status !== 'partial' && status !== 'failed')) {
    return undefined;
  }
  if (status !== reviewStatus) {
    return undefined;
  }
  const lead = row(info.coordinator);
  const coverage = row(info.coverage);
  const total = count(coverage.totalBatches);
  const assigned = count(coverage.assignedBatches);
  return {
    status,
    errorCode: text(info.errorCode),
    planning: text(lead.planning),
    synthesis: text(lead.synthesis),
    contractType: text(lead.contractType),
    summary: text(lead.summary),
    overallRiskLevel: text(lead.overallRiskLevel) || 'unknown',
    recommendation: text(lead.recommendation) || 'unavailable',
    priorityRiskIds: texts(lead.priorityRiskIds),
    coverage: total !== undefined && assigned !== undefined ? { totalBatches: total, assignedBatches: assigned } : undefined,
    evidenceSearch: text(info.evidenceSearch),
    agents: rows(info.agents).flatMap((item) => {
      const agentStatus = AGENTS.find((known) => known === item.status);
      if (!text(item.agent) || !agentStatus) return [];
      return [{
        agent: text(item.agent),
        task: text(item.task),
        input: text(item.input),
        status: agentStatus,
        errorCode: text(item.errorCode),
        unitsTotal: count(item.unitsTotal) ?? 0,
        unitsSucceeded: count(item.unitsSucceeded) ?? 0,
        acceptedItems: count(item.acceptedItems) ?? 0,
        rejectedItems: count(item.rejectedItems) ?? 0,
        durationMs: count(item.durationMs) ?? 0,
      }];
    }),
    clauses: rows(info.clauses).flatMap((item) => {
      const chunkIndex = count(item.chunkIndex);
      if (chunkIndex === undefined || !text(item.excerpt) || !text(item.clauseId)) return [];
      return [{ clauseId: text(item.clauseId), title: text(item.title), obligation: text(item.obligation), excerpt: text(item.excerpt), chunkIndex }];
    }),
    checks: rows(info.complianceChecks).flatMap((item): ComplianceCheck[] => {
      const checkStatus = CHECKS.find((known) => known === item.status);
      if (!checkStatus) return [];
      const chunkIndex = text(item.excerpt) ? count(item.chunkIndex) : undefined;
      // A grounded verdict without evidence is shown as unconfirmed.
      const grounded = chunkIndex !== undefined || (checkStatus !== 'satisfied' && checkStatus !== 'attention');
      return [{
        checkId: text(item.checkId),
        title: text(item.title),
        status: grounded ? checkStatus : 'unverified',
        finding: text(item.finding),
        recommendation: text(item.recommendation),
        excerpt: chunkIndex === undefined ? '' : text(item.excerpt),
        chunkIndex,
      }];
    }),
    conflicts: rows(info.conflicts).map((item) => text(item.message)).filter(Boolean),
  };
}

export function collaborationNote(info: Collaboration): string {
  if (info.status === 'failed') {
    return info.errorCode === 'model_unavailable'
      ? '多 Agent 协同审查未执行：合同审查模型未启用或不可用。以下为关键词降级结果。'
      : '多 Agent 协同审查没有产生可用结果。以下为关键词降级结果。';
  }
  if (info.status === 'partial') {
    const missing = info.agents
      .filter((item) => item.status !== 'succeeded')
      .map((item) => label(AGENT_LABELS, item.agent))
      .join('、');
    return `多 Agent 协同审查部分完成${missing ? `（${missing}未全部完成）` : ''}。已保留其余 Agent 的结果，请人工补充核对。`;
  }
  return '多 Agent 协同审查已完成。分析结论仅供人工审批参考，不是法律意见；摘录均经过入库原文校验。';
}
