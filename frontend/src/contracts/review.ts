import type { StoredReview } from '../approval/catalog';

export const REVIEW_RESULT_NOTE =
  '审查结论来自该文件已入库文本的关键词提取，不是模型生成的法律意见。摘录必须和下面的合同、文件、版本一致。';

export const MODEL_REVIEW_NOTE =
  '模型风险说明不是已核实的合同事实，也不是法律意见。只有标为已核实合同原文的摘录经过入库分块校验。';

export const KEYWORD_FALLBACK_NOTE = '关键词降级审查。本次没有采用模型结构化风险，结论来自关键词提取。';

export function reviewResultNote(method: 'model_structured' | 'keyword_fallback' | undefined): string {
  if (method === 'model_structured') {
    return MODEL_REVIEW_NOTE;
  }
  if (method === 'keyword_fallback') {
    return KEYWORD_FALLBACK_NOTE;
  }
  return REVIEW_RESULT_NOTE;
}

export const SSE_PROGRESS_NOTE = '这些事件只表示过程。审批是否通过，以随后查询到的审批任务状态为准。';

const EVENT_LABELS: Record<string, string> = {
  run_started: '审查已开始',
  review_ready: '已生成结构化审查结果',
  approval_required: '等待人工审批',
  run_resumed: '工作流已恢复',
  approval_completed: '收到审批完成事件',
  run_completed: '工作流已结束',
  run_failed: '审查事件失败',
};

const KNOWLEDGE_LABELS: Record<string, string> = {
  ready: '已入库',
  absent: '尚未入库',
  processing: '入库中',
  failed: '入库失败',
};

const FINDING_LABELS: Record<string, string> = {
  ingested_text: '已入库文本',
  payment_term: '付款',
  confidentiality: '保密',
  model_risk: '模型风险',
};

export function reviewEventLabel(event: string): string {
  return EVENT_LABELS[event] ?? event;
}

export function knowledgeStatusLabel(status: string | undefined): string {
  if (!status) {
    return '未查询';
  }
  return KNOWLEDGE_LABELS[status] ?? status;
}

export function findingCategory(code: string | undefined): string {
  if (!code) {
    return '未分类';
  }
  return FINDING_LABELS[code] ?? code;
}

export function supportsKnowledge(extension: string | undefined): boolean {
  return extension === 'pdf' || extension === 'docx';
}

export function canCreateContractVersion(status: string): boolean {
  return status === 'draft' || status === 'rejected';
}

export function reviewStartBody(versionId: string): { versionId: string } {
  return { versionId };
}

export function canStartReview(input: {
  contractStatus: string;
  knowledgeStatus: string | undefined;
  hasPendingApproval: boolean;
  extension?: string;
}): { allowed: boolean; reason: string } {
  if (input.hasPendingApproval) {
    return { allowed: false, reason: '该合同已有待审批任务，不会再次创建' };
  }
  if (!canCreateContractVersion(input.contractStatus)) {
    return { allowed: false, reason: '合同当前不能提交审批' };
  }
  if (!supportsKnowledge(input.extension)) {
    return { allowed: false, reason: '只有 PDF 或 DOCX 可以发起审查' };
  }
  if (input.knowledgeStatus !== 'ready') {
    return { allowed: false, reason: '知识入库尚未完成' };
  }
  return { allowed: true, reason: '' };
}

export function reviewMatchesSelection(
  review: StoredReview | null,
  expected: { contractId: string; fileId?: string; versionId?: string },
): boolean {
  if (!review || review.contractId !== expected.contractId) {
    return false;
  }
  if (expected.fileId && review.fileId !== expected.fileId) {
    return false;
  }
  if (expected.versionId && review.versionId !== expected.versionId) {
    return false;
  }
  return true;
}
