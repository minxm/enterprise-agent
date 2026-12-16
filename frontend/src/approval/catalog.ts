import { RequestError } from '../api/request';

export const APPROVAL_STATUSES = ['pending', 'approved', 'rejected', 'cancelled'] as const;
export const APPROVAL_REASON_LIMIT = 1000;

const FORBIDDEN_DECISION_FIELDS = [
  'tenantId',
  'tenant_id',
  'threadId',
  'thread_id',
  'approved',
  'status',
  'decision',
  'requestedBy',
  'decidedBy',
] as const;

const STATUS_LABELS: Record<string, string> = {
  pending: '待处理',
  approved: '已批准',
  rejected: '已驳回',
  cancelled: '已取消',
};

export interface ApprovalView {
  approvalId: string;
  contractId: string;
  conversationId?: string | null;
  status: string;
  decision?: string | null;
  reason?: string | null;
  requestedBy: string;
  decidedBy?: string | null;
  version: number;
  createdAt?: string | null;
  decidedAt?: string | null;
  fileId?: string | null;
  versionId?: string | null;
  reviewResult?: string | null;
}

export interface ApprovalCenterView {
  approvalId: string;
  contractId: string;
  contractNo: string;
  contractTitle: string;
  status: string;
  createdAt?: string | null;
  decidedAt?: string | null;
  reportAvailable: boolean;
  reviewMethod?: ReviewMethod | null;
  modelReviewStatus?: ModelReviewStatus | null;
  riskCount?: number | null;
  reviewConclusion?: string | null;
  executionState?: string | null;
  latestExecutionEvent?: string | null;
  executionUpdatedAt?: string | null;
}

export interface ApprovalAuditView {
  auditId: string;
  actorUserId: string;
  action: string;
  detail: string;
  createdAt?: string | null;
}

export interface ApprovalExecutionEvent {
  event: string;
  recordedAt: string;
}

export type ReviewLifecycle = 'running' | 'complete' | 'partial' | 'failed' | 'untraceable';

export interface ReviewFinding {
  code?: string;
  message?: string;
}

export interface ReviewExcerpt {
  chunkIndex?: number;
  text: string;
}

export interface ModelRisk {
  riskLevel: 'high' | 'medium' | 'low';
  riskCategory: string;
  clauseName: string;
  riskDescription: string;
  originalText: string;
  chunkIndex: number;
  recommendation: string;
  confidence: number;
  evidenceStatus: 'verified_contract_text';
}

export type ReviewMethod = 'model_structured' | 'model_structured_partial' | 'keyword_fallback';
export type ModelReviewStatus = 'complete' | 'partial' | 'failed';

export interface ModelBatchSummary {
  total: number;
  succeeded: number;
  failed: number;
}

export interface StoredReview {
  contractId: string;
  fileId: string;
  versionId: string;
  source: 'ingested_document';
  method?: ReviewMethod;
  modelReviewStatus?: ModelReviewStatus;
  modelBatchSummary?: ModelBatchSummary;
  findings: ReviewFinding[];
  excerpts: ReviewExcerpt[];
  risks: ModelRisk[];
}

export function approvalPageGate(token: string | undefined): 'login' | 'ready' {
  return token ? 'ready' : 'login';
}

export function approvalStatusLabel(status: string): string {
  return STATUS_LABELS[status] ?? status;
}

export function approvalCenterDecisionLabel(item: Pick<ApprovalCenterView, 'status' | 'reportAvailable'>): string {
  if (item.status === 'pending' && item.reportAvailable) return '等待人工审批';
  if (item.status === 'pending') return '审批待处理';
  return approvalStatusLabel(item.status);
}

export function reviewLifecycle(item: Pick<ApprovalCenterView,
  'reportAvailable' | 'reviewMethod' | 'modelReviewStatus' | 'executionState'>): ReviewLifecycle {
  if (item.reportAvailable) {
    if (item.reviewMethod === 'model_structured_partial' || item.modelReviewStatus === 'partial') {
      return 'partial';
    }
    if (item.reviewMethod === 'keyword_fallback' || item.modelReviewStatus === 'failed') {
      return 'failed';
    }
    return 'complete';
  }
  if (item.executionState === 'running' || item.executionState === 'resuming') {
    return 'running';
  }
  if (item.executionState === 'failed') {
    return 'failed';
  }
  return 'untraceable';
}

export function reviewLifecycleLabel(item: Parameters<typeof reviewLifecycle>[0]): string {
  const status = reviewLifecycle(item);
  if (status === 'running') return '审查中';
  if (status === 'complete') return '审查完成';
  if (status === 'partial') return '部分完成';
  if (status === 'failed') {
    return item.reportAvailable && item.reviewMethod === 'keyword_fallback' ? '审查失败（关键词降级）' : '审查失败';
  }
  return '状态不可追溯';
}

export function reportAvailabilityLabel(item: Parameters<typeof reviewLifecycle>[0]): string {
  if (item.reportAvailable) return '可查看';
  if (item.executionState === 'running' || item.executionState === 'resuming') return '报告生成中';
  if (item.executionState === 'failed') return '未生成（审查失败）';
  return '未生成（状态不可追溯）';
}

export function canDecide(task: Pick<ApprovalView, 'status'>): boolean {
  return task.status === 'pending';
}

export function rejectReasonError(reason: string): string | undefined {
  const text = reason.trim();
  if (!text) {
    return '驳回必须填写原因';
  }
  if (text.length > APPROVAL_REASON_LIMIT) {
    return `驳回原因不能超过 ${APPROVAL_REASON_LIMIT} 字`;
  }
  return undefined;
}

export function approveBody(task: Pick<ApprovalView, 'version'>): { version: number } {
  return { version: task.version };
}

export function rejectBody(
  task: Pick<ApprovalView, 'version'>,
  reason: string,
): { version: number; reason: string } {
  const error = rejectReasonError(reason);
  if (error) {
    throw new RequestError(error, 400);
  }
  return { version: task.version, reason: reason.trim() };
}

export function storedReview(reviewResult: string | null | undefined): StoredReview | null {
  if (!reviewResult) {
    return null;
  }
  try {
    const parsed = JSON.parse(reviewResult) as {
      source?: unknown;
      method?: unknown;
      modelReviewStatus?: unknown;
      modelBatchSummary?: unknown;
      contractId?: unknown;
      fileId?: unknown;
      versionId?: unknown;
      findings?: ReviewFinding[];
      excerpts?: { chunkIndex?: unknown; text?: unknown }[];
      risks?: unknown[];
    };
    if (parsed.source !== 'ingested_document') {
      return null;
    }
    if (typeof parsed.contractId !== 'string' || typeof parsed.fileId !== 'string' || typeof parsed.versionId !== 'string') {
      return null;
    }
    const findings = Array.isArray(parsed.findings)
      ? parsed.findings.filter((item) => typeof item?.message === 'string')
      : [];
    const excerpts = Array.isArray(parsed.excerpts)
      ? parsed.excerpts.flatMap((item) =>
          typeof item?.text === 'string' ? [{ chunkIndex: typeof item.chunkIndex === 'number' ? item.chunkIndex : undefined, text: item.text }] : [],
        )
      : [];
    const method =
      parsed.method === 'model_structured' ||
      parsed.method === 'model_structured_partial' ||
      parsed.method === 'keyword_fallback'
        ? parsed.method
        : undefined;
    const modelReviewStatus =
      parsed.modelReviewStatus === 'complete' || parsed.modelReviewStatus === 'partial' || parsed.modelReviewStatus === 'failed'
        ? parsed.modelReviewStatus
        : undefined;
    const batchSummary = readModelBatchSummary(parsed.modelBatchSummary);
    return {
      contractId: parsed.contractId,
      fileId: parsed.fileId,
      versionId: parsed.versionId,
      source: 'ingested_document',
      method,
      modelReviewStatus,
      modelBatchSummary: batchSummary,
      findings,
      excerpts,
      risks:
        method === 'model_structured' || method === 'model_structured_partial'
          ? verifiedRisks(parsed.risks, parsed.contractId, parsed.fileId, parsed.versionId)
          : [],
    };
  } catch {
    return null;
  }
}

export function storedExecutionEvents(reviewResult: string | null | undefined): ApprovalExecutionEvent[] {
  if (!reviewResult) return [];
  try {
    const parsed = JSON.parse(reviewResult) as { _execution?: { events?: unknown } };
    if (!Array.isArray(parsed._execution?.events)) return [];
    return parsed._execution.events.flatMap((value) => {
      if (!value || typeof value !== 'object') return [];
      const event = value as Record<string, unknown>;
      if (typeof event.event !== 'string' || typeof event.recordedAt !== 'string') return [];
      if (!KNOWN_EXECUTION_EVENTS.has(event.event)) return [];
      return [{ event: event.event, recordedAt: event.recordedAt }];
    });
  } catch {
    return [];
  }
}

export function storedExecutionState(reviewResult: string | null | undefined): string | undefined {
  if (!reviewResult) return undefined;
  try {
    const parsed = JSON.parse(reviewResult) as { _execution?: { state?: unknown } };
    return typeof parsed._execution?.state === 'string' ? parsed._execution.state : undefined;
  } catch {
    return undefined;
  }
}

const KNOWN_EXECUTION_EVENTS = new Set([
  'run_started',
  'review_ready',
  'approval_required',
  'run_failed',
  'run_resumed',
  'approval_completed',
  'run_completed',
  'resume_failed',
]);

function readModelBatchSummary(value: unknown): ModelBatchSummary | undefined {
  if (!value || typeof value !== 'object') {
    return undefined;
  }
  const summary = value as Record<string, unknown>;
  const { total, succeeded, failed } = summary;
  if (
    typeof total !== 'number' ||
    typeof succeeded !== 'number' ||
    typeof failed !== 'number' ||
    !Number.isInteger(total) ||
    !Number.isInteger(succeeded) ||
    !Number.isInteger(failed) ||
    total < 0 ||
    succeeded < 0 ||
    failed < 0 ||
    succeeded + failed !== total
  ) {
    return undefined;
  }
  return { total, succeeded, failed };
}

export function reviewFindings(reviewResult: string | null | undefined): ReviewFinding[] {
  return storedReview(reviewResult)?.findings ?? [];
}

function verifiedRisks(value: unknown[] | undefined, contractId: string, fileId: string, versionId: string): ModelRisk[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.flatMap((item) => {
    if (!item || typeof item !== 'object') {
      return [];
    }
    const risk = item as Record<string, unknown>;
    if (risk.evidence_status !== 'verified_contract_text') {
      return [];
    }
    if (risk.risk_level !== 'high' && risk.risk_level !== 'medium' && risk.risk_level !== 'low') {
      return [];
    }
    if (typeof risk.original_text !== 'string' || risk.original_text.trim().length === 0) {
      return [];
    }
    if (typeof risk.chunk_index !== 'number' || !Number.isInteger(risk.chunk_index) || risk.chunk_index < 0) {
      return [];
    }
    if (typeof risk.confidence !== 'number' || risk.confidence < 0 || risk.confidence > 1) {
      return [];
    }
    if (typeof risk.risk_category !== 'string' || typeof risk.risk_description !== 'string') {
      return [];
    }
    if (risk.contractId !== undefined && risk.contractId !== contractId) {
      return [];
    }
    if (risk.fileId !== undefined && risk.fileId !== fileId) {
      return [];
    }
    if (risk.versionId !== undefined && risk.versionId !== versionId) {
      return [];
    }
    return [
      {
        riskLevel: risk.risk_level,
        riskCategory: risk.risk_category,
        clauseName: typeof risk.clause_name === 'string' ? risk.clause_name : '',
        riskDescription: risk.risk_description,
        originalText: risk.original_text,
        chunkIndex: risk.chunk_index,
        recommendation: typeof risk.recommendation === 'string' ? risk.recommendation : '',
        confidence: risk.confidence,
        evidenceStatus: 'verified_contract_text',
      },
    ];
  });
}

export function decisionBodyKeys(body: object): string[] {
  return Object.keys(body);
}

export function hasForbiddenDecisionField(body: object): boolean {
  return decisionBodyKeys(body).some((key) =>
    (FORBIDDEN_DECISION_FIELDS as readonly string[]).includes(key),
  );
}

export function approvalErrorText(error: unknown): string {
  if (error instanceof RequestError) {
    if (error.status === 409) {
      return error.message || '审批任务已被处理';
    }
    if (error.status === 401) {
      return error.message || '未认证';
    }
    if (error.status === 403) {
      return error.message || '无权执行该操作';
    }
    return error.message || '请求失败';
  }
  return error instanceof Error && error.message ? error.message : '请求失败';
}

export function refreshesAfterDecisionError(error: unknown): boolean {
  return error instanceof RequestError && (error.status === 409 || error.status === 502);
}

export function formatApprovalTime(value: string | null | undefined): string {
  if (!value) {
    return '—';
  }
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) {
    return value;
  }
  return parsed.toLocaleString('zh-CN', { hour12: false });
}

export interface SubmitLock {
  tryAcquire(): boolean;
  release(): void;
}

export function createSubmitLock(): SubmitLock {
  let held = false;
  return {
    tryAcquire() {
      if (held) {
        return false;
      }
      held = true;
      return true;
    },
    release() {
      held = false;
    },
  };
}

export async function submitDecision(input: {
  lock: SubmitLock;
  currentId: string;
  action: () => Promise<ApprovalView>;
  reload: (approvalId: string) => Promise<ApprovalView>;
  onStart?: () => void;
}): Promise<{ task: ApprovalView | null; feedback: string; tone: 'success' | 'error' | 'idle' }> {
  if (!input.lock.tryAcquire()) {
    return { task: null, feedback: '', tone: 'idle' };
  }
  input.onStart?.();
  try {
    const saved = await input.action();
    const latest = await input.reload(saved.approvalId);
    return { task: latest, feedback: '已按服务端结果更新', tone: 'success' };
  } catch (error: unknown) {
    let task: ApprovalView | null = null;
    if (refreshesAfterDecisionError(error)) {
      try {
        task = await input.reload(input.currentId);
      } catch {
        task = null;
      }
    }
    return { task, feedback: approvalErrorText(error), tone: 'error' };
  } finally {
    input.lock.release();
  }
}
