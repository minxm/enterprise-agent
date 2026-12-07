import { afterEach, describe, expect, it, vi } from 'vitest';
import { request } from './request';
import {
  CONTRACTS_PATH,
  contractKnowledgePath,
  createContract,
  fetchContractFiles,
  fetchContracts,
  linkContractFile,
  startContractKnowledge,
} from './contracts';

const draft = {
  contractNo: 'HT-9',
  title: '服务合同',
  contractType: '服务',
  counterpartyName: '乙公司',
  amount: '20.00',
  currency: 'CNY',
};

const contract = {
  id: '00000000-0000-4000-8000-0000000000c1',
  contractNo: 'HT-9',
  title: '服务合同',
  contractType: '服务',
  counterpartyName: '乙公司',
  amount: 20,
  currency: 'CNY',
  status: 'draft',
  files: [],
};

function ok<T>(data: T) {
  return { data: { code: 200, message: 'success', data } };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('contract java client', () => {
  it('lists contracts from the public Java route', async () => {
    const get = vi.spyOn(request, 'get').mockResolvedValue(ok({ items: [contract], page: 0, size: 20, total: 1 }));

    await expect(fetchContracts()).resolves.toMatchObject({ total: 1, items: [contract] });
    expect(get).toHaveBeenCalledWith(CONTRACTS_PATH, { params: { page: 0, size: 20 } });
    expect(CONTRACTS_PATH).toBe('/api/v1/contracts');
    expect(CONTRACTS_PATH).not.toContain('/internal/');
  });

  it('passes existing list filters and does not add a tenant id', async () => {
    const get = vi.spyOn(request, 'get').mockResolvedValue(ok({ items: [], page: 0, size: 20, total: 0 }));

    await fetchContracts(0, 20, { contractNo: ' HT-1 ', contractName: '服务', status: 'draft', counterpartyName: '  ' });

    expect(get).toHaveBeenCalledWith(CONTRACTS_PATH, {
      params: { page: 0, size: 20, contractNo: 'HT-1', contractName: '服务', status: 'draft' },
    });
    expect(JSON.stringify(get.mock.calls[0]?.[1])).not.toContain('tenant');
  });

  it('creates a contract without a tenant id', async () => {
    const post = vi.spyOn(request, 'post').mockResolvedValue(ok(contract));

    await expect(createContract(draft)).resolves.toMatchObject({ id: contract.id, status: 'draft' });
    const raw = String(post.mock.calls[0]?.[1]);
    expect(post.mock.calls[0]?.[0]).toBe(CONTRACTS_PATH);
    expect(raw).toContain('"amount":20');
    expect(raw).not.toContain('tenantId');
    expect(raw).not.toContain('tenant_id');
  });

  it('links a file and reads the contract file list', async () => {
    const post = vi.spyOn(request, 'post').mockResolvedValue(
      ok({
        fileId: '00000000-0000-4000-8000-0000000000f1',
        fileRole: 'original',
        filename: 'notes.pdf',
        mediaType: 'application/pdf',
        byteSize: 18,
        extension: 'pdf',
        checksumSha256: 'abc',
        fileStatus: 'ready',
      }),
    );
    const get = vi.spyOn(request, 'get').mockResolvedValue(ok([]));

    await linkContractFile(contract.id, '00000000-0000-4000-8000-0000000000f1');
    await expect(fetchContractFiles(contract.id)).resolves.toEqual([]);
    expect(post).toHaveBeenCalledWith(`${CONTRACTS_PATH}/${contract.id}/files`, {
      fileId: '00000000-0000-4000-8000-0000000000f1',
      fileRole: 'original',
    });
    expect(get).toHaveBeenCalledWith(`${CONTRACTS_PATH}/${contract.id}/files`);
  });

  it('starts knowledge ingestion for the contract file and then reads the server status', async () => {
    const fileId = '00000000-0000-4000-8000-0000000000f1';
    const path = contractKnowledgePath(contract.id, fileId);
    const post = vi.spyOn(request, 'post').mockResolvedValue(
      ok({
        fileId,
        contractId: contract.id,
        storageStatus: 'ready',
        knowledgeStatus: 'processing',
        stage: 'fetch',
        error: null,
        documentId: null,
        attempt: 0,
      }),
    );
    const get = vi.spyOn(request, 'get').mockResolvedValue(
      ok({
        fileId,
        contractId: contract.id,
        storageStatus: 'ready',
        knowledgeStatus: 'failed',
        stage: 'embed',
        error: '向量生成失败',
        documentId: null,
        attempt: 1,
      }),
    );

    const status = await startContractKnowledge(contract.id, fileId);

    expect(path).toBe(`${CONTRACTS_PATH}/${contract.id}/files/${fileId}/knowledge`);
    expect(post).toHaveBeenCalledWith(path);
    expect(get).toHaveBeenCalledWith(path);
    expect(status.knowledgeStatus).toBe('failed');
    expect(status.error).toBe('向量生成失败');
    expect(JSON.stringify(post.mock.calls)).not.toContain('tenant');
  });

  it('keeps the processing acknowledgement when the follow-up read still matches the previous failure', async () => {
    const fileId = '00000000-0000-4000-8000-0000000000f1';
    const previous = {
      fileId,
      contractId: contract.id,
      storageStatus: 'ready',
      knowledgeStatus: 'failed',
      stage: 'embed',
      error: '向量生成失败',
      documentId: null,
      attempt: 1,
    };
    vi.spyOn(request, 'post').mockResolvedValue(
      ok({ ...previous, knowledgeStatus: 'processing', stage: 'fetch', error: null, attempt: 0 }),
    );
    vi.spyOn(request, 'get').mockResolvedValue(ok(previous));

    const status = await startContractKnowledge(contract.id, fileId, previous);

    expect(status.knowledgeStatus).toBe('processing');
    expect(status.attempt).toBe(0);
  });
});
