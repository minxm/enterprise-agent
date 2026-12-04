import { afterEach, describe, expect, it, vi } from 'vitest';
import { request } from './request';
import { CONTRACTS_PATH, createContract, fetchContractFiles, fetchContracts, linkContractFile } from './contracts';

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
});
