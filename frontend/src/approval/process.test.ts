import { describe, expect, it } from 'vitest';
import type { ApprovalAuditView, ApprovalView } from './catalog';
import { approvalProcessSteps } from './process';

const id = '00000000-0000-4000-8000-0000000000a1';
const contractId = '00000000-0000-4000-8000-0000000000c1';

function task(reviewResult: string | null, status = 'pending'): ApprovalView {
  return {
    approvalId: id,
    contractId,
    status,
    requestedBy: '00000000-0000-4000-8000-0000000000u1',
    version: status === 'pending' ? 0 : 1,
    createdAt: '2026-12-15T10:00:00Z',
    decidedAt: status === 'pending' ? null : '2026-12-15T10:05:00Z',
    fileId: '00000000-0000-4000-8000-0000000000f1',
    versionId: '00000000-0000-4000-8000-0000000000v1',
    reviewResult,
  };
}

const createdAudit: ApprovalAuditView = {
  auditId: '00000000-0000-4000-8000-0000000000b1',
  actorUserId: '00000000-0000-4000-8000-0000000000u1',
  action: 'approval.create',
  detail: '{}',
  createdAt: '2026-12-15T10:00:00Z',
};

const risk = {
  risk_level: 'high',
  risk_category: 'payment',
  clause_name: '付款',
  risk_description: '付款约定需核对。',
  original_text: '付款期限为三十日。',
  chunk_index: 0,
  recommendation: '核对付款节点。',
  confidence: 0.8,
  evidence_status: 'verified_contract_text',
};

function report(method: string, extra: Record<string, unknown> = {}) {
  return JSON.stringify({
    source: 'ingested_document',
    contractId,
    fileId: '00000000-0000-4000-8000-0000000000f1',
    versionId: '00000000-0000-4000-8000-0000000000v1',
    method,
    findings: [{ code: 'payment_term', message: '付款条款需要人工核对。' }],
    excerpts: [{ chunkIndex: 0, text: '付款期限为三十日。' }],
    risks: method === 'keyword_fallback' ? [] : [risk],
    ...extra,
    _execution: {
      state: 'waiting_for_approval',
      events: [
        { event: 'run_started', recordedAt: '2026-12-15T10:00:01Z' },
        { event: 'review_ready', recordedAt: '2026-12-15T10:00:05Z' },
        { event: 'approval_required', recordedAt: '2026-12-15T10:00:05Z' },
      ],
    },
  });
}

describe('approval process trace', () => {
  it('uses the saved report and create event, leaving internal stages untraceable', () => {
    const steps = approvalProcessSteps(task(report('model_structured')), [createdAudit]);

    expect(steps.find((step) => step.key === 'request')?.state).toBe('complete');
    expect(steps.find((step) => step.key === 'parse')?.state).toBe('untraceable');
    expect(steps.find((step) => step.key === 'knowledge')?.state).toBe('untraceable');
    expect(steps.find((step) => step.key === 'review')?.state).toBe('complete');
    expect(steps.find((step) => step.key === 'verification')?.summary).toContain('通过对应文本分块核验');
    expect(steps.find((step) => step.key === 'report')?.state).toBe('complete');
    expect(steps.find((step) => step.key === 'human-queue')?.state).toBe('waiting');
    expect(steps.find((step) => step.key === 'decision')?.state).toBe('waiting');
  });

  it('does not turn a missing report into a successful or fabricated execution timeline', () => {
    const executionOnly = JSON.stringify({
      _execution: { state: 'running', events: [{ event: 'run_started', recordedAt: '2026-12-15T10:00:01Z' }] },
    });
    const steps = approvalProcessSteps(task(executionOnly), [createdAudit]);

    expect(steps.find((step) => step.key === 'review')).toMatchObject({ state: 'current' });
    expect(steps.find((step) => step.key === 'review')?.summary).toContain('不能区分仍在运行或进程中断');
    expect(steps.find((step) => step.key === 'report')?.state).toBe('current');
    expect(steps.find((step) => step.key === 'decision')?.state).toBe('untraceable');
  });

  it('shows partial model review and keeps the approved decision separate', () => {
    const saved = report('model_structured_partial', {
      modelReviewStatus: 'partial',
      modelBatchSummary: { total: 8, succeeded: 7, failed: 1 },
    });
    const decisionAudit = {
      ...createdAudit,
      auditId: '00000000-0000-4000-8000-0000000000b2',
      action: 'approval.approve',
      createdAt: '2026-12-15T10:05:00Z',
    };
    const steps = approvalProcessSteps(task(saved, 'approved'), [createdAudit, decisionAudit]);

    expect(steps.find((step) => step.key === 'review')).toMatchObject({ state: 'partial' });
    expect(steps.find((step) => step.key === 'review')?.summary).toContain('部分完成');
    expect(steps.find((step) => step.key === 'human-queue')?.state).toBe('complete');
    expect(steps.find((step) => step.key === 'decision')?.state).toBe('complete');
  });

  it('labels keyword fallback as model failure even when a fallback report exists', () => {
    const steps = approvalProcessSteps(task(report('keyword_fallback')), [createdAudit]);

    expect(steps.find((step) => step.key === 'review')?.state).toBe('failed');
    expect(steps.find((step) => step.key === 'verification')?.state).toBe('not_applicable');
    expect(steps.find((step) => step.key === 'report')?.state).toBe('complete');
  });

  it('shows an execution failure when no report was persisted', () => {
    const failed = JSON.stringify({
      _execution: {
        state: 'failed',
        events: [
          { event: 'run_started', recordedAt: '2026-12-15T10:00:01Z' },
          { event: 'run_failed', recordedAt: '2026-12-15T10:00:03Z' },
        ],
      },
    });
    const steps = approvalProcessSteps(task(failed), [createdAudit]);

    expect(steps.find((step) => step.key === 'review')).toMatchObject({ state: 'failed' });
    expect(steps.find((step) => step.key === 'report')).toMatchObject({ state: 'failed' });
  });
});
