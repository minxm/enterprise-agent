import { describe, expect, it, vi } from 'vitest';
import { RequestError } from '../api/request';
import {
  approveBody,
  approvalErrorText,
  approvalPageGate,
  approvalStatusLabel,
  approvalCenterDecisionLabel,
  canDecide,
  createSubmitLock,
  hasForbiddenDecisionField,
  refreshesAfterDecisionError,
  rejectBody,
  rejectReasonError,
  reviewFindings,
  reviewLifecycle,
  reviewLifecycleLabel,
  reportAvailabilityLabel,
  storedExecutionEvents,
  storedExecutionState,
  storedReview,
  submitDecision,
  type ApprovalView,
} from './catalog';

const task: ApprovalView = {
  approvalId: '00000000-0000-4000-8000-0000000000a1',
  contractId: '00000000-0000-4000-8000-0000000000c1',
  conversationId: null,
  status: 'pending',
  decision: null,
  reason: null,
  requestedBy: '00000000-0000-4000-8000-0000000000u1',
  decidedBy: null,
  version: 0,
  createdAt: '2026-12-03T09:00:00Z',
  decidedAt: null,
};

describe('approval page rules', () => {
  it('asks for login when there is no token', () => {
    expect(approvalPageGate(undefined)).toBe('login');
    expect(approvalPageGate('token')).toBe('ready');
  });

  it('shows only findings grounded in the ingested document', () => {
    expect(reviewFindings(null)).toEqual([]);
    expect(reviewFindings('{"source":"search","findings":[{"message":"检索片段"}]}')).toEqual([]);
    expect(
      reviewFindings(
        '{"source":"ingested_document","contractId":"c1","fileId":"f1","versionId":"v1","findings":[{"code":"payment_term","message":"入库文本包含付款条款。"}]}',
      ),
    ).toEqual([{ code: 'payment_term', message: '入库文本包含付款条款。' }]);
    expect(reviewFindings('{"source":"ingested_document","findings":[{"message":"缺少文件版本"}]}')).toEqual([]);
  });

  it('shows only verified model risks and labels keyword fallback separately', () => {
    const base = {
      source: 'ingested_document',
      contractId: 'c1',
      fileId: 'f1',
      versionId: 'v1',
      findings: [{ code: 'ingested_text', message: '已读取入库文本。' }],
      excerpts: [{ chunkIndex: 0, text: 'Payment term is clause three.' }],
    };
    const model = storedReview(
      JSON.stringify({
        ...base,
        method: 'model_structured',
        risks: [
          {
            risk_level: 'high',
            risk_category: 'payment',
            clause_name: '付款',
            risk_description: '账期需要人工核对。',
            original_text: 'Payment term is clause three.',
            chunk_index: 0,
            recommendation: '核对付款期限。',
            confidence: 0.8,
            evidence_status: 'verified_contract_text',
            contractId: 'c1',
            fileId: 'f1',
            versionId: 'v1',
          },
          {
            risk_level: 'low',
            risk_category: 'guess',
            risk_description: '未核实。',
            original_text: 'not in the file',
            chunk_index: 1,
            recommendation: '忽略',
            confidence: 0.2,
            evidence_status: 'unsupported',
          },
        ],
      }),
    );
    expect(model?.method).toBe('model_structured');
    expect(model?.risks).toEqual([
      {
        riskLevel: 'high',
        riskCategory: 'payment',
        clauseName: '付款',
        riskDescription: '账期需要人工核对。',
        originalText: 'Payment term is clause three.',
        chunkIndex: 0,
        recommendation: '核对付款期限。',
        confidence: 0.8,
        evidenceStatus: 'verified_contract_text',
      },
    ]);
    const fallback = storedReview(JSON.stringify({ ...base, method: 'keyword_fallback', risks: [{ risk_level: 'high' }] }));
    expect(fallback?.method).toBe('keyword_fallback');
    expect(fallback?.risks).toEqual([]);
    expect(fallback?.findings).toEqual(base.findings);
    const partial = storedReview(
      JSON.stringify({
        ...base,
        method: 'model_structured_partial',
        modelReviewStatus: 'partial',
        modelBatchSummary: { total: 3, succeeded: 2, failed: 1 },
        risks: [
          {
            risk_level: 'medium',
            risk_category: 'payment',
            clause_name: '付款',
            risk_description: '需要人工核对。',
            original_text: 'Payment term is clause three.',
            chunk_index: 0,
            recommendation: '核对付款期限。',
            confidence: 0.8,
            evidence_status: 'verified_contract_text',
            contractId: 'c1',
            fileId: 'f1',
            versionId: 'v1',
          },
          {
            risk_level: 'high',
            risk_category: 'unverified',
            risk_description: '不可展示。',
            original_text: 'rewritten quote',
            chunk_index: 0,
            confidence: 0.9,
            evidence_status: 'unsupported',
          },
        ],
      }),
    );
    expect(partial?.method).toBe('model_structured_partial');
    expect(partial?.modelReviewStatus).toBe('partial');
    expect(partial?.modelBatchSummary).toEqual({ total: 3, succeeded: 2, failed: 1 });
    expect(partial?.modelBatchSummary?.batches).toBeUndefined();
    expect(partial?.risks).toHaveLength(1);
    expect(partial?.risks[0].originalText).toBe('Payment term is clause three.');
    const diagnosed = storedReview(
      JSON.stringify({
        ...base,
        method: 'keyword_fallback',
        modelReviewStatus: 'failed',
        modelBatchSummary: {
          total: 2,
          succeeded: 1,
          failed: 1,
          batches: [
            {
              batch_index: 1,
              status: 'success',
              parsed_risk_count: 3,
              verified_risk_count: 0,
              rejected_risk_count: 3,
              structure_retry_count: 0,
              reject_reasons: {
                chunk_not_found: 1,
                chunk_index_mismatch: 1,
                excerpt_not_contiguous: 1,
                other: 0,
              },
            },
            {
              batch_index: 2,
              status: 'failed',
              parsed_risk_count: null,
              verified_risk_count: null,
              rejected_risk_count: null,
              structure_retry_count: 1,
              reject_reasons: null,
            },
          ],
        },
        risks: [{ risk_level: 'high', evidence_status: 'verified_contract_text', original_text: 'should-not-render' }],
      }),
    );
    expect(diagnosed?.method).toBe('keyword_fallback');
    expect(diagnosed?.risks).toEqual([]);
    expect(diagnosed?.modelBatchSummary).toEqual({
      total: 2,
      succeeded: 1,
      failed: 1,
      batches: [
        {
          batch_index: 1,
          status: 'success',
          parsed_risk_count: 3,
          verified_risk_count: 0,
          rejected_risk_count: 3,
          structure_retry_count: 0,
          reject_reasons: {
            chunk_not_found: 1,
            chunk_index_mismatch: 1,
            excerpt_not_contiguous: 1,
            other: 0,
          },
        },
        {
          batch_index: 2,
          status: 'failed',
          parsed_risk_count: null,
          verified_risk_count: null,
          rejected_risk_count: null,
          structure_retry_count: 1,
          reject_reasons: null,
        },
      ],
    });
    const malformed = storedReview(
      JSON.stringify({
        ...base,
        method: 'model_structured_partial',
        modelReviewStatus: 'partial',
        modelBatchSummary: {
          total: 1,
          succeeded: 1,
          failed: 0,
          batches: [{ batch_index: 1, status: 'failed', parsed_risk_count: 0, verified_risk_count: 0, rejected_risk_count: 0, structure_retry_count: 0, reject_reasons: null }],
        },
      }),
    );
    expect(malformed?.modelBatchSummary).toEqual({ total: 1, succeeded: 1, failed: 0 });
    expect(malformed?.risks).toEqual([]);
    const legacy = storedReview(JSON.stringify(base));
    expect(legacy?.method).toBeUndefined();
    expect(legacy?.risks).toEqual([]);
    expect(legacy?.excerpts).toEqual([{ chunkIndex: 0, text: 'Payment term is clause three.' }]);
  });

  it('labels the statuses returned by Java', () => {
    expect(approvalStatusLabel('pending')).toBe('待处理');
    expect(approvalStatusLabel('approved')).toBe('已批准');
    expect(approvalStatusLabel('rejected')).toBe('已驳回');
    expect(approvalCenterDecisionLabel({ status: 'pending', reportAvailable: true })).toBe('等待人工审批');
    expect(approvalCenterDecisionLabel({ status: 'pending', reportAvailable: false })).toBe('审批待处理');
  });

  it('separates report availability from the smart-review execution state', () => {
    expect(reviewLifecycle({ reportAvailable: false, executionState: 'running' })).toBe('running');
    expect(reviewLifecycle({ reportAvailable: false, executionState: 'failed' })).toBe('failed');
    expect(reviewLifecycle({ reportAvailable: false })).toBe('untraceable');
    expect(reviewLifecycle({ reportAvailable: true, reviewMethod: 'model_structured' })).toBe('complete');
    expect(reviewLifecycle({ reportAvailable: true, reviewMethod: 'model_structured_partial' })).toBe('partial');
    expect(reviewLifecycleLabel({ reportAvailable: true, reviewMethod: 'keyword_fallback' })).toBe('审查失败（关键词降级）');
    expect(reportAvailabilityLabel({ reportAvailable: false })).toContain('不可追溯');
    expect(reportAvailabilityLabel({ reportAvailable: true })).toBe('可查看');
  });

  it('restores only allowlisted durable execution events from the persisted review JSON', () => {
    const value = JSON.stringify({
      source: 'ingested_document',
      _execution: {
        state: 'waiting_for_approval',
        events: [
          { event: 'run_started', recordedAt: '2026-12-15T10:00:00Z' },
          { event: 'review_ready', recordedAt: '2026-12-15T10:00:02Z' },
          { event: 'untrusted_event', recordedAt: '2026-12-15T10:00:03Z' },
        ],
      },
    });
    expect(storedExecutionState(value)).toBe('waiting_for_approval');
    expect(storedExecutionEvents(value)).toEqual([
      { event: 'run_started', recordedAt: '2026-12-15T10:00:00Z' },
      { event: 'review_ready', recordedAt: '2026-12-15T10:00:02Z' },
    ]);
    expect(storedExecutionEvents('{bad')).toEqual([]);
  });

  it('blocks a blank reject reason before any request', () => {
    expect(rejectReasonError('   ')).toBe('驳回必须填写原因');
    expect(() => rejectBody(task, '   ')).toThrow(RequestError);
  });

  it('keeps approve and reject bodies free of tenant, thread, and approved', () => {
    const approved = approveBody(task);
    const rejected = rejectBody(task, ' 账期过长 ');
    expect(approved).toEqual({ version: 0 });
    expect(rejected).toEqual({ version: 0, reason: '账期过长' });
    expect(hasForbiddenDecisionField(approved)).toBe(false);
    expect(hasForbiddenDecisionField(rejected)).toBe(false);
  });

  it('hides decision buttons after the task is no longer pending', () => {
    expect(canDecide(task)).toBe(true);
    expect(canDecide({ status: 'approved' })).toBe(false);
    expect(canDecide({ status: 'rejected' })).toBe(false);
  });

  it('uses the Java message for conflict, permission, and auth failures', () => {
    expect(approvalErrorText(new RequestError('审批任务已被处理', 409))).toBe('审批任务已被处理');
    expect(approvalErrorText(new RequestError('无权执行该操作', 403))).toBe('无权执行该操作');
    expect(approvalErrorText(new RequestError('未认证', 401))).toBe('未认证');
    expect(approvalErrorText(new RequestError('网络异常，无法连接服务', 0))).toBe('网络异常，无法连接服务');
    expect(refreshesAfterDecisionError(new RequestError('审批已保存，恢复工作流失败', 502))).toBe(true);
  });

  it('ignores a second click while the first decision is still running', async () => {
    const lock = createSubmitLock();
    let release: (value?: void) => void = () => undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const action = vi.fn(() => gate.then(() => ({ ...task, status: 'approved' })));
    const reload = vi.fn(async () => ({ ...task, status: 'approved', version: 1 }));

    const first = submitDecision({ lock, currentId: task.approvalId, action, reload });
    const second = await submitDecision({ lock, currentId: task.approvalId, action, reload });

    expect(second).toEqual({ task: null, feedback: '', tone: 'idle' });
    expect(action).toHaveBeenCalledTimes(1);
    release();
    await expect(first).resolves.toMatchObject({ tone: 'success', task: { status: 'approved', version: 1 } });
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('shows the saved server status when resume fails after the decision is stored', async () => {
    const reload = vi.fn(async () => ({ ...task, status: 'rejected', decision: 'reject', version: 1 }));

    const result = await submitDecision({
      lock: createSubmitLock(),
      currentId: task.approvalId,
      action: () => Promise.reject(new RequestError('审批已保存，恢复工作流失败', 502)),
      reload,
    });

    expect(result.tone).toBe('error');
    expect(result.feedback).toBe('审批已保存，恢复工作流失败');
    expect(result.task?.status).toBe('rejected');
  });

  it('reloads a task that was decided by someone else', async () => {
    const result = await submitDecision({
      lock: createSubmitLock(),
      currentId: task.approvalId,
      action: () => Promise.reject(new RequestError('审批任务已被处理', 409)),
      reload: async () => ({ ...task, status: 'approved', decision: 'approve', version: 1 }),
    });

    expect(result.task?.status).toBe('approved');
    expect(result.feedback).toBe('审批任务已被处理');
  });
});
