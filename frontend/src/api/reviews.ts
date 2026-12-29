import type { ApprovalView } from '../approval/catalog';
import type { ReviewMode } from '../approval/collaboration';
import { reviewStartBody } from '../contracts/review';
import type { ApiResponse } from '../types/api';
import { APPROVALS_PATH } from './approvals';
import { CONTRACTS_PATH } from './contracts';
import { readSseResponse } from './knowledgeQa';
import type { SseFrame } from './sse';
import { RequestError, createRequestId, currentAuthorization, request } from './request';

export function contractReviewPath(contractId: string): string {
  return `${CONTRACTS_PATH}/${contractId}/reviews`;
}

export async function startContractReview(contractId: string, versionId: string, mode?: ReviewMode): Promise<ApprovalView> {
  const response = await request.post<ApiResponse<ApprovalView>>(contractReviewPath(contractId), reviewStartBody(versionId, mode));
  return requireApproval(response.data, '没有返回审批任务');
}

export async function streamApprovalRun(
  approvalId: string,
  onFrame: (frame: SseFrame) => void,
  signal: AbortSignal,
): Promise<void> {
  await postEventStream(`${APPROVALS_PATH}/${approvalId}/run`, onFrame, signal);
}

export async function streamApprovalResume(
  approvalId: string,
  onFrame: (frame: SseFrame) => void,
  signal: AbortSignal,
): Promise<void> {
  await postEventStream(`${APPROVALS_PATH}/${approvalId}/resume`, onFrame, signal);
}

async function postEventStream(path: string, onFrame: (frame: SseFrame) => void, signal: AbortSignal): Promise<void> {
  const headers = new Headers({
    Accept: 'text/event-stream',
    'Content-Type': 'application/json',
    'X-Request-ID': createRequestId(),
  });
  const authorization = currentAuthorization();
  if (authorization) {
    headers.set('Authorization', authorization);
  }
  const response = await fetch(resolveUrl(path), { method: 'POST', headers, body: '{}', signal });
  await readSseResponse(response, onFrame, signal);
}

function requireApproval(body: ApiResponse<ApprovalView>, fallback: string): ApprovalView {
  if (!body.data?.approvalId) {
    throw new RequestError(body.message || fallback, body.code);
  }
  return body.data;
}

function resolveUrl(path: string): string {
  const base = import.meta.env.VITE_API_BASE_URL ?? '';
  return `${base}${path}`;
}
