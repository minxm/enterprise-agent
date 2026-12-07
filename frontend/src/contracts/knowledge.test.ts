import { describe, expect, it } from 'vitest';
import type { ContractVersionView, KnowledgeStatusView } from '../api/contracts';
import { knowledgeStatusLabel } from './review';
import {
  contractDetailPath,
  ingestButtonDisabled,
  knowledgeAction,
  knowledgeAvailability,
  knowledgeStatusText,
  selectKnowledgeStatus,
  showIngestButton,
  versionSummary,
  versionsForFile,
} from './knowledge';

const versions: ContractVersionView[] = [
  version('version-a', 'file-a', 'V1', true),
  version('version-b', 'file-b', 'V2', false),
];

describe('contract knowledge entry', () => {
  it('keeps each file on its own version and status', () => {
    expect(versionsForFile(versions, 'file-a').map((item) => item.versionId)).toEqual(['version-a']);
    expect(versionsForFile(versions, 'file-b').map((item) => item.versionId)).toEqual(['version-b']);
    expect(versionSummary(versions, 'file-a')).toBe('当前版本 V1');
    expect(versionSummary(versions, 'file-missing')).toBe('尚未创建版本');
    expect(knowledgeAvailability('ready')).toBe('ready');
    expect(knowledgeAvailability('failed')).toBe('failed');
    expect(showIngestButton('ready')).toBe(false);
    expect(showIngestButton('failed')).toBe(true);
    expect(showIngestButton('start')).toBe(true);
    expect(showIngestButton('busy')).toBe(false);
  });

  it('disables only the file whose ingest request is in flight', () => {
    expect(ingestButtonDisabled(true)).toBe(true);
    expect(ingestButtonDisabled(false)).toBe(false);
    const inFlight = { 'file-a': true };
    const actions = ['file-a', 'file-b'].map((fileId) =>
      knowledgeAction({
        eligible: true,
        availability: fileId === 'file-a' ? 'start' : 'failed',
        requestFailed: false,
        inFlight: Boolean(inFlight[fileId as 'file-a']),
      }),
    );
    expect(actions.map((item) => item.disabled)).toEqual([true, false]);
    expect(actions.every((item) => item.visible)).toBe(true);
  });

  it('follows the queried status and does not offer another ingest after ready', () => {
    expect(knowledgeStatusLabel('absent')).toBe('尚未入库');
    expect(knowledgeStatusLabel('processing')).toBe('入库中');
    expect(knowledgeStatusLabel('ready')).toBe('已入库');
    expect(knowledgeStatusLabel('failed')).toBe('入库失败');
    expect(knowledgeAction({ eligible: true, availability: 'ready', requestFailed: false, inFlight: false })).toEqual({
      visible: false,
      disabled: true,
    });
    expect(knowledgeAction({ eligible: true, availability: 'failed', requestFailed: false, inFlight: false })).toEqual({
      visible: true,
      disabled: false,
    });
    expect(knowledgeAction({ eligible: true, availability: 'busy', requestFailed: false, inFlight: false }).disabled).toBe(true);
    expect(knowledgeAction({ eligible: true, availability: 'unknown', requestFailed: false, inFlight: false }).disabled).toBe(true);
    expect(knowledgeAction({ eligible: true, availability: 'unknown', requestFailed: true, inFlight: false })).toEqual({
      visible: true,
      disabled: false,
    });
    expect(knowledgeAction({ eligible: false, availability: 'start', requestFailed: false, inFlight: false }).visible).toBe(false);
  });

  it('keeps the accepted processing state when the next read is still the old snapshot', () => {
    const previous = knowledgeView('failed', 1, 'embed', '向量生成失败');
    const accepted = knowledgeView('processing', 0, 'fetch', null);
    const stale = knowledgeView('failed', 1, 'embed', '向量生成失败');
    const progressed = knowledgeView('failed', 2, 'embed', '向量生成失败');
    expect(selectKnowledgeStatus(previous, accepted, stale)).toBe(accepted);
    expect(selectKnowledgeStatus(previous, accepted, progressed).attempt).toBe(2);
    expect(selectKnowledgeStatus(knowledgeView('absent', 0, null, null), accepted, knowledgeView('ready', 1, 'done', null)).knowledgeStatus).toBe(
      'ready',
    );
    expect(knowledgeStatusText(accepted)).toBe('入库中（fetch）');
    expect(knowledgeStatusText(previous)).toBe('入库失败（embed，第 1 次）');
    expect(knowledgeStatusText(progressed)).toBe('入库失败（embed，第 2 次）');
  });

  it('sends the review page back to the contract that owns the file', () => {
    expect(contractDetailPath('contract-1')).toBe('/contracts/contract-1');
    expect(contractDetailPath('contract-1')).not.toContain('tenant');
  });
});

function knowledgeView(
  knowledgeStatus: string,
  attempt: number,
  stage: string | null,
  error: string | null,
): KnowledgeStatusView {
  return {
    fileId: 'file-a',
    contractId: 'contract-1',
    storageStatus: 'ready',
    knowledgeStatus,
    stage,
    error,
    documentId: null,
    attempt,
  };
}

function version(
  versionId: string,
  fileId: string,
  versionLabel: string,
  current: boolean,
): ContractVersionView {
  return {
    versionId,
    versionNo: 1,
    versionLabel,
    fileId,
    filename: `${fileId}.pdf`,
    mediaType: 'application/pdf',
    byteSize: 10,
    extension: 'pdf',
    checksumSha256: 'abc',
    fileStatus: 'ready',
    changeSummary: '',
    current,
  };
}
