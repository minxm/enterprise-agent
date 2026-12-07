import type { ContractVersionView, KnowledgeStatusView } from '../api/contracts';
import { knowledgeStatusLabel } from './review';

export type KnowledgeAvailability = 'unknown' | 'start' | 'busy' | 'ready' | 'failed';

export function knowledgeAvailability(status: string | undefined): KnowledgeAvailability {
  if (status === 'ready') {
    return 'ready';
  }
  if (status === 'processing') {
    return 'busy';
  }
  if (status === 'failed') {
    return 'failed';
  }
  if (status === 'absent') {
    return 'start';
  }
  return 'unknown';
}

export function showIngestButton(availability: KnowledgeAvailability): boolean {
  return availability === 'start' || availability === 'failed';
}

export function knowledgeAction(input: {
  eligible: boolean;
  availability: KnowledgeAvailability;
  requestFailed: boolean;
  inFlight: boolean;
}): { visible: boolean; disabled: boolean } {
  if (!input.eligible || input.availability === 'ready') {
    return { visible: false, disabled: true };
  }
  const waiting = !input.requestFailed && (input.availability === 'busy' || input.availability === 'unknown');
  return { visible: true, disabled: input.inFlight || waiting };
}

export function ingestButtonDisabled(inFlight: boolean): boolean {
  return inFlight;
}

export function versionsForFile(versions: readonly ContractVersionView[], fileId: string): ContractVersionView[] {
  return versions.filter((item) => item.fileId === fileId);
}

export function versionSummary(versions: readonly ContractVersionView[], fileId: string): string {
  const matched = versionsForFile(versions, fileId);
  if (matched.length === 0) {
    return '尚未创建版本';
  }
  return matched.map((item) => `${item.current ? '当前版本 ' : ''}${item.versionLabel}`).join('、');
}

export function contractDetailPath(contractId: string): string {
  return `/contracts/${contractId}`;
}

export function knowledgeStatusText(view: Pick<KnowledgeStatusView, 'knowledgeStatus' | 'stage' | 'attempt'>): string {
  const stage = view.stage?.trim() ? view.stage : '';
  const attempt = view.attempt > 0 ? `第 ${view.attempt} 次` : '';
  const detail = [stage, attempt].filter(Boolean).join('，');
  return detail ? `${knowledgeStatusLabel(view.knowledgeStatus)}（${detail}）` : knowledgeStatusLabel(view.knowledgeStatus);
}

/** 提交后的查询如果还停在提交前的快照，保留服务端受理时返回的「入库中」。 */
export function selectKnowledgeStatus(
  baseline: KnowledgeStatusView | undefined,
  shown: KnowledgeStatusView | undefined,
  viewed: KnowledgeStatusView,
): KnowledgeStatusView {
  if (!baseline || shown?.knowledgeStatus !== 'processing') {
    return viewed;
  }
  if (viewed.knowledgeStatus === 'ready' || viewed.knowledgeStatus === 'processing') {
    return viewed;
  }
  if (viewed.knowledgeStatus === 'failed' && failureAdvanced(baseline, viewed)) {
    return viewed;
  }
  return shown;
}

export function sameKnowledgeSnapshot(left: KnowledgeStatusView, right: KnowledgeStatusView): boolean {
  return (
    left.knowledgeStatus === right.knowledgeStatus &&
    left.attempt === right.attempt &&
    (left.stage ?? null) === (right.stage ?? null) &&
    (left.error ?? null) === (right.error ?? null)
  );
}

function failureAdvanced(baseline: KnowledgeStatusView, viewed: KnowledgeStatusView): boolean {
  if (baseline.knowledgeStatus !== 'failed') {
    return true;
  }
  return viewed.attempt > baseline.attempt;
}
