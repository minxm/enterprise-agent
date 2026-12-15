import type { ReactElement } from 'react';
import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { storedReview } from '../approval/catalog';
import ReviewFacts from '../contracts/ReviewFacts';
import ContractDetailPage from './contracts/detail';
import ContractsPage from './contracts';
import ReviewsPage from './reviews';

describe('contract and review pages', () => {
  it('renders contract management and the review workbench as different pages', () => {
    const contracts = renderInRouter('/contracts', <ContractsPage />);
    const reviews = renderInRouter('/reviews?contractId=contract-1&versionId=version-1', <ReviewsPage />);
    const detail = renderAt('/contracts/contract-1', '/contracts/:contractId', <ContractDetailPage />);

    expect(contracts).toContain('合同管理');
    expect(contracts).toContain('上传合同文件');
    expect(contracts).not.toContain('发起审查');
    expect(contracts).not.toContain('审核结果');

    expect(reviews).toContain('智能审核');
    expect(reviews).toContain('审核对象');
    expect(reviews).toContain('审核结果');
    expect(reviews).not.toContain('上传合同文件');
    expect(reviews).not.toContain('登记合同');
    expect(reviews).toContain('data-contract-id="contract-1"');
    expect(reviews).toContain('data-version-id="version-1"');

    expect(detail).toContain('合同详情');
    expect(detail).toContain('发起智能审核');
    expect(detail).not.toContain('发起审查');
    expect(detail).not.toContain('审核进度');
  });

  it('shows model risk evidence and keeps keyword fallback distinct from failure', () => {
    const model = storedReview(
      JSON.stringify({
        source: 'ingested_document',
        method: 'model_structured',
        contractId: 'contract-1',
        fileId: 'file-1',
        versionId: 'version-1',
        findings: [{ code: 'model_risk', message: '模型发现付款风险。' }],
        excerpts: [{ chunkIndex: 2, text: '付款期限为三十日。' }],
        risks: [
          {
            risk_level: 'high',
            risk_category: 'payment',
            clause_name: '付款条款',
            risk_description: '付款期限过短',
            original_text: '付款期限为三十日。',
            chunk_index: 2,
            recommendation: '核对付款期限',
            confidence: 0.8,
            evidence_status: 'verified_contract_text',
          },
        ],
      }),
    );
    const modelHtml = renderToStaticMarkup(
      <ReviewFacts review={model} expected={{ contractId: 'contract-1', fileId: 'file-1', versionId: 'version-1' }} approvalStatus="pending" />,
    );
    expect(modelHtml).toContain('high 高');
    expect(modelHtml).toContain('付款期限过短');
    expect(modelHtml).toContain('付款期限为三十日。');
    expect(modelHtml).not.toContain('关键词降级审查');

    const partial = storedReview(
      JSON.stringify({
        source: 'ingested_document',
        method: 'model_structured_partial',
        modelReviewStatus: 'partial',
        modelBatchSummary: { total: 3, succeeded: 2, failed: 1 },
        contractId: 'contract-1',
        fileId: 'file-1',
        versionId: 'version-1',
        findings: [{ code: 'model_risk', message: '模型发现付款风险。' }],
        excerpts: [{ chunkIndex: 2, text: '付款期限为三十日。' }],
        risks: [
          {
            risk_level: 'high',
            risk_category: 'payment',
            clause_name: '付款条款',
            risk_description: '付款期限过短',
            original_text: '付款期限为三十日。',
            chunk_index: 2,
            recommendation: '核对付款期限',
            confidence: 0.8,
            evidence_status: 'verified_contract_text',
          },
        ],
      }),
    );
    const partialHtml = renderToStaticMarkup(
      <ReviewFacts
        review={partial}
        expected={{ contractId: 'contract-1', fileId: 'file-1', versionId: 'version-1' }}
        approvalStatus="pending"
      />,
    );
    expect(partialHtml).toContain('模型审查部分完成（1/3 批失败）');
    expect(partialHtml).toContain('本次审查不完整');
    expect(partialHtml).toContain('付款期限过短');

    const fallback = storedReview(
      JSON.stringify({
        source: 'ingested_document',
        method: 'keyword_fallback',
        contractId: 'contract-1',
        fileId: 'file-1',
        versionId: 'version-1',
        findings: [{ code: 'payment_term', message: '入库文本包含付款条款。' }],
        excerpts: [{ chunkIndex: 0, text: 'Payment term is clause three.' }],
        risks: [{ risk_level: 'high', original_text: '不应展示未校验风险' }],
      }),
    );
    const fallbackHtml = renderToStaticMarkup(
      <ReviewFacts
        review={fallback}
        expected={{ contractId: 'contract-1', fileId: 'file-1', versionId: 'version-1' }}
        approvalStatus="pending"
      />,
    );
    expect(fallbackHtml).toContain('关键词降级审查');
    expect(fallbackHtml).not.toContain('high 高');
    expect(fallbackHtml).not.toContain('不应展示未校验风险');
  });
});

function renderInRouter(path: string, page: ReactElement): string {
  return renderToStaticMarkup(<MemoryRouter initialEntries={[path]}>{page}</MemoryRouter>);
}

function renderAt(path: string, pattern: string, page: ReactElement): string {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path={pattern} element={page} />
      </Routes>
    </MemoryRouter>,
  );
}
