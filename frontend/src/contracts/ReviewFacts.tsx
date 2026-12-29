import { Alert, Descriptions, Typography } from 'antd';
import { approvalStatusLabel, type ModelRisk, type StoredReview } from '../approval/catalog';
import { AGENT_LABELS, collaborationNote, label } from '../approval/collaboration';
import CollaborationFacts from './CollaborationFacts';
import { findingCategory, reviewMatchesSelection, reviewResultNote } from './review';

const RISK_LEVELS: Record<ModelRisk['riskLevel'], string> = {
  high: 'high 高',
  medium: 'medium 中',
  low: 'low 低',
};

export default function ReviewFacts({
  review,
  expected,
  approvalStatus,
  emptyMessage = '还没有已保存的审查结果。',
}: {
  review: StoredReview | null;
  expected: { contractId: string; fileId?: string; versionId?: string };
  approvalStatus?: string;
  emptyMessage?: string;
}) {
  const matched = reviewMatchesSelection(review, expected);
  return (
    <div data-testid="stored-review">
      {matched && review?.method ? (
        <Alert
          type={review.method === 'keyword_fallback' || review.method === 'model_structured_partial' ? 'warning' : 'info'}
          showIcon
          message={
            review.collaboration
              ? collaborationNote(review.collaboration)
              : reviewResultNote(review.method, review.modelReviewStatus, review.modelBatchSummary)
          }
          style={{ marginBottom: 12 }}
          data-testid="review-method"
        />
      ) : null}
      {!review ? <Typography.Text type="secondary">{emptyMessage}</Typography.Text> : null}
      {review && !matched ? (
        <Alert type="warning" showIcon message="审查结果与当前合同文件或版本不一致，不展示摘录。" />
      ) : null}
      {review?.collaboration && matched ? <CollaborationFacts info={review.collaboration} risks={review.risks} /> : null}
      {review && matched ? (
        <Descriptions column={1} bordered size="small">
          <Descriptions.Item label="合同标识">{review.contractId}</Descriptions.Item>
          <Descriptions.Item label="文件标识">{review.fileId}</Descriptions.Item>
          <Descriptions.Item label="文件版本">{review.versionId}</Descriptions.Item>
          <Descriptions.Item label="审批状态">{approvalStatus ? approvalStatusLabel(approvalStatus) : '—'}</Descriptions.Item>
          <Descriptions.Item label="审查结论">
            {review.findings.map((item) => item.message).join('；') || '—'}
          </Descriptions.Item>
          <Descriptions.Item label="风险类别">
            {(review.collaboration
              ? [...new Set(review.findings.map((item) => findingCategory(item.code)))]
              : review.findings.map((item) => findingCategory(item.code))
            ).join('、') || '—'}
          </Descriptions.Item>
          {review.method === 'model_structured' || review.method === 'model_structured_partial' ? (
        <>
          <Descriptions.Item label="模型风险汇总">
            {riskSummary(review.risks)}
          </Descriptions.Item>
          {review.modelBatchSummary ? (
            <Descriptions.Item label={review.collaboration ? '协作子任务' : '模型批次'}>
              总计 {review.modelBatchSummary.total} 批，成功 {review.modelBatchSummary.succeeded} 批，失败 {review.modelBatchSummary.failed} 批
            </Descriptions.Item>
          ) : null}
          <Descriptions.Item label="模型结构化风险">
            {review.risks.length === 0 ? (
              '没有通过原文校验的模型风险。'
            ) : (
              review.risks.map((risk) => (
                <div key={`${risk.chunkIndex}-${risk.originalText}`} data-testid="model-risk" style={{ marginBottom: 12 }}>
                  {review.collaboration && risk.riskId ? (
                    <>
                      <Typography.Text strong>
                        {risk.riskId} · 来源：{(risk.sources ?? []).map((item) => `${label(AGENT_LABELS, item)} Agent`).join('、') || '—'}
                        {risk.clauseId ? ` · 关联条款 ${risk.clauseId}` : ''}
                      </Typography.Text>
                      <br />
                    </>
                  ) : null}
                  <Typography.Text>风险等级：{RISK_LEVELS[risk.riskLevel]}</Typography.Text>
                  <br />
                  <Typography.Text>风险类别：{risk.riskCategory}</Typography.Text>
                  <br />
                  <Typography.Text>条款名称：{risk.clauseName || '—'}</Typography.Text>
                  <br />
                  <Typography.Text>风险描述：{risk.riskDescription}</Typography.Text>
                  <br />
                  <Typography.Text>合同原文摘录：{risk.originalText}</Typography.Text>
                  <br />
                  <Typography.Text>chunk_index：{risk.chunkIndex}</Typography.Text>
                  <br />
                  <Typography.Text>人工核对建议：{risk.recommendation || '—'}</Typography.Text>
                  <br />
                  <Typography.Text>模型置信度：{risk.confidence}</Typography.Text>
                  <br />
                  <Typography.Text>evidence_status：已核实合同原文</Typography.Text>
                </div>
              ))
            )}
          </Descriptions.Item>
        </>
          ) : null}
          <Descriptions.Item label="证据摘录">
            {review.excerpts.length === 0
              ? '—'
              : review.excerpts.map((item) => (
                  <Typography.Paragraph key={`${item.chunkIndex ?? 'x'}-${item.text}`} style={{ marginBottom: 8 }}>
                    {typeof item.chunkIndex === 'number' ? `分块 ${item.chunkIndex}：` : ''}
                    {item.text}
                  </Typography.Paragraph>
                ))}
          </Descriptions.Item>
        </Descriptions>
      ) : null}
    </div>
  );
}

function riskSummary(risks: ModelRisk[]): string {
  const counts = { high: 0, medium: 0, low: 0 };
  for (const risk of risks) counts[risk.riskLevel] += 1;
  return `共 ${risks.length} 条：高 ${counts.high}，中 ${counts.medium}，低 ${counts.low}`;
}
