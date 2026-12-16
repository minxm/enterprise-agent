import { describe, expect, it, vi } from 'vitest';
import { RequestError } from '../api/request';
import {
  MAX_UPLOAD_BYTES,
  STORAGE_STATUS_NOTE,
  ContractRegisterError,
  contractRequestJson,
  createSubmitLock,
  extensionOf,
  formatByteSize,
  linkFileBody,
  registerContractForFile,
  validateContractDraft,
  validateSelectedFile,
} from './upload';

const draft = {
  contractNo: ' HT-1 ',
  title: ' 采购合同 ',
  contractType: ' 采购 ',
  counterpartyName: ' 甲公司 ',
  amount: '1000.50',
  currency: ' cny ',
};

describe('contract file selection', () => {
  it('accepts reviewable text formats and archived Word formats within the backend size limit', () => {
    expect(validateSelectedFile({ name: '合同.PDF', size: 12 })).toBeUndefined();
    expect(validateSelectedFile({ name: '..\\notes.docx', size: MAX_UPLOAD_BYTES })).toBeUndefined();
    expect(validateSelectedFile({ name: '合同.txt', size: 12 })).toBeUndefined();
    expect(validateSelectedFile({ name: '旧版合同.doc', size: 12 })).toBeUndefined();
    expect(extensionOf('..\\notes.docx')).toBe('docx');
  });

  it('rejects empty, oversized, and unsupported files before upload', () => {
    expect(validateSelectedFile({ name: 'empty.pdf', size: 0 })).toBe('文件不能为空');
    expect(validateSelectedFile({ name: 'big.pdf', size: MAX_UPLOAD_BYTES + 1 })).toBe('文件大小超出限制');
    expect(validateSelectedFile({ name: 'virus.exe', size: 8 })).toBe('不支持的文件类型');
    expect(validateSelectedFile({ name: 'notes', size: 8 })).toBe('不支持的文件类型');
  });

  it('formats the selected size and does not describe storage as knowledge ingest', () => {
    expect(formatByteSize(1536)).toBe('1.5 KB');
    expect(STORAGE_STATUS_NOTE).toContain('不等于这些阶段已完成');
    expect(STORAGE_STATUS_NOTE).not.toContain('入库完成');
  });
});

describe('contract registration body', () => {
  it('sends the Java write fields and keeps the amount exact', () => {
    const body = JSON.parse(contractRequestJson(draft)) as Record<string, unknown>;

    expect(body).toEqual({
      contractNo: 'HT-1',
      title: '采购合同',
      contractType: '采购',
      counterpartyName: '甲公司',
      currency: 'CNY',
      amount: 1000.5,
    });
    expect(contractRequestJson(draft)).toContain('"amount":1000.5');
    expect(Object.keys(body)).not.toContain('tenantId');
    expect(Object.keys(body)).not.toContain('tenant_id');
    expect(validateContractDraft({ ...draft, amount: '-1' })).toBe('合同金额不合法');
  });

  it('links the uploaded file as the original and nothing else', () => {
    expect(linkFileBody(' file-1 ')).toEqual({ fileId: 'file-1', fileRole: 'original' });
    expect(Object.keys(linkFileBody('file-1'))).toEqual(['fileId', 'fileRole']);
  });
});

describe('upload lock and registration recovery', () => {
  it('does not start a second operation while the first is in flight, then allows retry', async () => {
    const lock = createSubmitLock();
    let started = 0;
    let release: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });

    const first = lock.tryAcquire();
    const running = (async () => {
      started += 1;
      await gate;
    })();
    expect(first).toBe(true);
    expect(lock.tryAcquire()).toBe(false);
    release();
    await running;
    lock.release();
    expect(started).toBe(1);
    expect(lock.tryAcquire()).toBe(true);
  });

  it('keeps the created contract id when linking fails and skips create on retry', async () => {
    const create = vi.fn().mockResolvedValue({ id: 'contract-1' });
    const link = vi.fn().mockRejectedValueOnce(new RequestError('文件不存在', 404)).mockResolvedValueOnce({ fileId: 'file-1' });
    const load = vi.fn().mockResolvedValue({ id: 'contract-1', files: [{ fileId: 'file-1' }] });

    await expect(
      registerContractForFile({ draft, fileId: 'file-1', create, link, load }),
    ).rejects.toMatchObject({ contractId: 'contract-1', retryLink: true, stage: 'link' });
    expect(create).toHaveBeenCalledTimes(1);

    await expect(
      registerContractForFile({
        draft,
        fileId: 'file-1',
        existingContractId: 'contract-1',
        create,
        link,
        load,
      }),
    ).resolves.toMatchObject({ id: 'contract-1' });
    expect(create).toHaveBeenCalledTimes(1);
    expect(link).toHaveBeenLastCalledWith('contract-1', 'file-1');
  });

  it('does not claim the file is linked when create fails', async () => {
    const create = vi.fn().mockRejectedValue(new RequestError('合同编号已存在', 409));
    const link = vi.fn();

    const error = await registerContractForFile({
      draft,
      fileId: 'file-1',
      create,
      link,
      load: vi.fn(),
    }).catch((caught: unknown) => caught);

    expect(error).toBeInstanceOf(ContractRegisterError);
    expect(error).toMatchObject({ stage: 'create', retryLink: false, message: '合同编号已存在' });
    expect(link).not.toHaveBeenCalled();
  });
});
