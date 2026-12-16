import { describe, expect, it } from 'vitest';
import { storedReview } from '../approval/catalog';
import {
  canStartReview,
  contractReviewStatusLabel,
  preferredVersionId,
  reviewEventLabel,
  reviewMatchesSelection,
  reviewOutcomeLabel,
  reviewResultNote,
  reviewStartBody,
  reviewWorkbenchPath,
  supportsKnowledge,
} from './review';

describe('contract review entry', () => {
  it('allows TXT for knowledge ingestion and review while keeping DOC unsupported', () => {
    expect(supportsKnowledge('txt')).toBe(true);
    expect(supportsKnowledge('TXT')).toBe(true);
    expect(supportsKnowledge('doc')).toBe(false);
    expect(
      canStartReview({
        contractStatus: 'draft',
        knowledgeStatus: 'ready',
        hasPendingApproval: false,
        extension: 'txt',
      }).allowed,
    ).toBe(true);
    expect(
      canStartReview({
        contractStatus: 'draft',
        knowledgeStatus: 'ready',
        hasPendingApproval: false,
        extension: 'doc',
      }).reason,
    ).toContain('PDF、DOCX 或 TXT');
  });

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
    expect(
      canStartReview({ contractStatus: 'draft', knowledgeStatus: 'processing', hasPendingApproval: false, extension: 'pdf' }).allowed,
    ).toBe(false);
    expect(
      canStartReview({ contractStatus: 'draft', knowledgeStatus: 'failed', hasPendingApproval: false, extension: 'docx' }).allowed,
    ).toBe(false);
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
    expect(reviewResultNote('model_structured')).toContain('模型审查已完成');
    expect(reviewResultNote('model_structured')).toContain('不是已核实的合同事实');
    expect(
      reviewResultNote('model_structured_partial', 'partial', { total: 11, succeeded: 9, failed: 2 }),
    ).toContain('模型审查部分完成（2/11 批失败）');
    expect(reviewResultNote('keyword_fallback', 'failed', { total: 11, succeeded: 9, failed: 2 })).toContain(
      '模型审查失败（2/11 批失败）',
    );
  });
});

describe('review workspace routing', () => {
  it('opens the review page with the contract and version and without a tenant id', () => {
    const path = reviewWorkbenchPath('contract-1', 'version-9');
    const params = new URLSearchParams(path.slice(path.indexOf('?') + 1));
    expect(path.startsWith('/reviews?')).toBe(true);
    expect(params.get('contractId')).toBe('contract-1');
    expect(params.get('versionId')).toBe('version-9');
    expect([...params.keys()]).toEqual(['contractId', 'versionId']);
    expect(reviewWorkbenchPath('contract-1')).toBe('/reviews?contractId=contract-1');
  });

  it('keeps the requested version only when that contract actually has it', () => {
    const versions = [
      { versionId: 'version-1', current: false },
      { versionId: 'version-2', current: true },
    ];
    expect(preferredVersionId(versions, 'version-1')).toBe('version-1');
    expect(preferredVersionId(versions, 'version-from-another-contract')).toBe('version-2');
    expect(preferredVersionId(versions, undefined)).toBe('version-2');
    expect(preferredVersionId([{ versionId: 'version-3', current: false }], undefined)).toBe('version-3');
  });

  it('labels pending review, keyword fallback, and model failure separately', () => {
    expect(contractReviewStatusLabel('pending')).toBe('待人工审批');
    expect(contractReviewStatusLabel('none')).toBe('—');
    expect(contractReviewStatusLabel('unknown')).toBe('未查询');
    expect(reviewOutcomeLabel([], 'model_structured')).toBe('模型审核结果');
    expect(reviewOutcomeLabel([], 'model_structured_partial')).toBe('模型审查部分完成');
    expect(reviewOutcomeLabel([], 'keyword_fallback')).toBe('关键词降级');
    expect(reviewOutcomeLabel(['run_failed'], undefined)).toBe('审查失败');
    expect(reviewOutcomeLabel(['run_failed', 'review_ready'], 'keyword_fallback')).toBe('审查失败，已使用关键词降级');
    expect(reviewOutcomeLabel(['run_failed'], 'model_structured')).not.toContain('成功');
    expect(reviewOutcomeLabel([], undefined)).toBe('尚未完成');
  });
});
