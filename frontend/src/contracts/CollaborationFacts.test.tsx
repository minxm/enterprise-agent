import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { storedReview } from '../approval/catalog';
import { reviewStartBody } from './review';
import ReviewFacts from './ReviewFacts';

const ids = { contractId: 'c1', fileId: 'f1', versionId: 'v1' };

function saved(overrides: Record<string, unknown> = {}) {
  return storedReview(JSON.stringify({
    ...ids,
    source: 'ingested_document',
    method: 'model_structured_partial',
    modelReviewStatus: 'partial',
    modelBatchSummary: { total: 3, succeeded: 2, failed: 1 },
    findings: [{ code: 'multi_agent_summary', message: '多 Agent 协同审查：存在高风险' }],
    excerpts: [{ chunkIndex: 0, text: '违约金为合同总价的百分之五十' }],
    risks: [{
      ...ids, risk_id: 'R1', sources: ['risk_identification'], clause_id: 'C1', risk_level: 'high', risk_category: '违约金',
      clause_name: '违约责任', risk_description: '违约金过高', original_text: '违约金为合同总价的百分之五十', chunk_index: 0,
      recommendation: '调整', confidence: 0.8, evidence_status: 'verified_contract_text',
    }],
    collaboration: {
      mode: 'multi_agent',
      status: 'partial',
      coordinator: { planning: 'model', synthesis: 'rules', contractType: '采购合同', summary: '审查不完整。存在高风险',
        overallRiskLevel: 'high', recommendation: 'priority_review', priorityRiskIds: ['R1', 'R7'] },
      coverage: { totalBatches: 1, assignedBatches: 1 },
      evidenceSearch: 'not_needed',
      agents: [
        { agent: 'risk_identification', task: '识别实质风险', input: 'clauses_and_text', status: 'succeeded', errorCode: null,
          unitsTotal: 1, unitsSucceeded: 1, acceptedItems: 1, rejectedItems: 2, durationMs: 1500 },
        { agent: 'compliance_check', task: '核对合同要素', input: 'clauses_and_text', status: 'partial', errorCode: 'timeout',
          unitsTotal: 2, unitsSucceeded: 1, acceptedItems: 2, rejectedItems: 0, durationMs: 900 },
      ],
      clauses: [{ clauseId: 'C1', title: '违约责任', obligation: '乙方支付违约金', excerpt: '违约金为合同总价', chunkIndex: 0 }],
      complianceChecks: [
        { checkId: 'dispute', title: '争议解决', status: 'missing', finding: '没有约定', excerpt: null, chunkIndex: null },
        { checkId: 'term', title: '履行期限', status: 'satisfied', finding: '已约定', excerpt: '', chunkIndex: 0 },
      ],
      conflicts: [{ code: 'x', message: '两个 Agent 结论不一致' }],
      ...overrides,
    },
  }));
}

describe('multi-agent review', () => {
  it('sends the mode only when multi-agent is chosen', () => {
    expect(reviewStartBody('v1', 'single')).toEqual({ versionId: 'v1' });
    expect(reviewStartBody('v1', 'multi_agent')).toEqual({ versionId: 'v1', reviewMode: 'multi_agent' });
  });

  it('renders the conclusion, agent failures, checks and risk sources', () => {
    const html = renderToStaticMarkup(<ReviewFacts review={saved()} expected={ids} />);
    for (const expected of ['合规检查未全部完成', '综合风险：高', '建议核对顺序：R1 违约金', '规则生成', '超时', '舍弃 2 条',
      '争议解决', '缺失', '关键条款', '两个 Agent 结论不一致', '来源：风险识别 Agent', '关联条款 C1', '协同结论']) {
      expect(html).toContain(expected);
    }
    expect(html).not.toContain('R7');
  });

  it('does not present an ungrounded verdict as passed', () => {
    expect(saved()?.collaboration?.checks[1].status).toBe('unverified');
  });

  it('ignores inconsistent collaboration data and hides it for other files', () => {
    expect(saved({ status: 'complete' })?.collaboration).toBeUndefined();
    const html = renderToStaticMarkup(<ReviewFacts review={saved()} expected={{ ...ids, fileId: 'other' }} />);
    expect(html).not.toContain('collaboration');
  });

  it('explains a fallback when the model is unavailable', () => {
    const review = saved();
    if (!review?.collaboration) throw new Error('fixture');
    const html = renderToStaticMarkup(
      <ReviewFacts expected={ids} review={{ ...review, method: 'keyword_fallback', risks: [],
        collaboration: { ...review.collaboration, status: 'failed', errorCode: 'model_unavailable' } }} />,
    );
    expect(html).toContain('合同审查模型未启用或不可用');
  });
});
