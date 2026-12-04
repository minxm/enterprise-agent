import { describe, expect, it } from 'vitest';
import { storedReview } from '../approval/catalog';
import { canStartReview, reviewEventLabel, reviewMatchesSelection, reviewResultNote, reviewStartBody } from './review';

describe('contract review entry', () => {
  it('sends only the version id when starting a review', () => {
    expect(reviewStartBody('version-1')).toEqual({ versionId: 'version-1' });
    expect(Object.keys(reviewStartBody('version-1'))).toEqual(['versionId']);
  });

  it('blocks review until knowledge is ready and the contract can be submitted', () => {
    expect(
      canStartReview({ contractStatus: 'draft', knowledgeStatus: 'absent', hasPendingApproval: false, extension: 'pdf' }).allowed,
    ).toBe(false);
    expect(
      canStartReview({ contractStatus: 'draft', knowledgeStatus: 'absent', hasPendingApproval: false, extension: 'pdf' }).reason,
    ).toBe('知识入库尚未完成');
    expect(
      canStartReview({ contractStatus: 'approved', knowledgeStatus: 'ready', hasPendingApproval: false, extension: 'pdf' }).reason,
    ).toBe('合同当前不能提交审批');
    expect(
      canStartReview({ contractStatus: 'draft', knowledgeStatus: 'ready', hasPendingApproval: true, extension: 'pdf' }).reason,
    ).toBe('该合同已有待审批任务，不会再次创建');
    expect(
      canStartReview({ contractStatus: 'draft', knowledgeStatus: 'ready', hasPendingApproval: false, extension: 'pdf' }).allowed,
    ).toBe(true);
  });

  it('names the Java SSE events without treating them as the approval decision', () => {
    expect(reviewEventLabel('run_started')).toBe('审查已开始');
    expect(reviewEventLabel('review_ready')).toBe('已生成结构化审查结果');
    expect(reviewEventLabel('approval_required')).toBe('等待人工审批');
    expect(reviewEventLabel('run_resumed')).toBe('工作流已恢复');
    expect(reviewEventLabel('approval_completed')).toBe('收到审批完成事件');
    expect(reviewEventLabel('run_completed')).toBe('工作流已结束');
    expect(reviewEventLabel('run_failed')).toBe('审查事件失败');
  });

  it('keeps excerpts only when they belong to the selected contract file version', () => {
    const raw = JSON.stringify({
      source: 'ingested_document',
      contractId: 'contract-1',
      fileId: 'file-1',
      versionId: 'version-1',
      findings: [{ code: 'payment_term', message: '入库文本包含付款条款。' }],
      excerpts: [{ chunkIndex: 0, text: 'Payment term is clause three.' }],
    });
    const review = storedReview(raw);
    expect(reviewMatchesSelection(review, { contractId: 'contract-1', fileId: 'file-1', versionId: 'version-1' })).toBe(true);
    expect(reviewMatchesSelection(review, { contractId: 'contract-1', fileId: 'file-2', versionId: 'version-1' })).toBe(false);
    expect(storedReview('{"source":"search","contractId":"contract-1","fileId":"file-1","versionId":"version-1"}')).toBeNull();
  });

  it('keeps keyword, fallback, and model notes distinct', () => {
    expect(reviewResultNote(undefined)).toContain('关键词提取');
    expect(reviewResultNote('keyword_fallback')).toBe('关键词降级审查。本次没有采用模型结构化风险，结论来自关键词提取。');
    expect(reviewResultNote('model_structured')).toContain('不是已核实的合同事实');
  });
});
