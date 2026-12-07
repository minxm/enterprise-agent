import { RequestError } from '../api/request';

/** 与 Java `enterprise.storage.max-bytes` 及 multipart 上限一致：20 MiB。 */
export const MAX_UPLOAD_BYTES = 20 * 1024 * 1024;

/** 与 `FileTypes.detect` 接受的扩展名一致。 */
export const ACCEPTED_EXTENSIONS = ['pdf', 'docx', 'doc', 'txt'] as const;

export const FILE_ROLE_ORIGINAL = 'original' as const;

export const STORAGE_STATUS_NOTE =
  '这里的文件状态只表示 Java 已把文件写入存储。本页不查询知识处理状态，上传成功不等于这些阶段已完成。';

const ACCEPTED = new Set<string>(ACCEPTED_EXTENSIONS);

const CONTRACT_STATUS_LABELS: Record<string, string> = {
  draft: '草稿',
  pending_review: '待审核',
  approved: '已审核',
  rejected: '已驳回',
  effective: '已生效',
  expired: '已到期',
  terminated: '已终止',
};

const FILE_STATUS_LABELS: Record<string, string> = {
  ready: '已保存',
  deleted: '已删除',
};

export interface ContractDraft {
  contractNo: string;
  title: string;
  contractType: string;
  counterpartyName: string;
  amount: string;
  currency: string;
}

export interface SubmitLock {
  tryAcquire(): boolean;
  release(): void;
}

export class ContractRegisterError extends Error {
  readonly contractId?: string;
  readonly stage: 'create' | 'link' | 'load';
  readonly retryLink: boolean;

  constructor(message: string, stage: 'create' | 'link' | 'load', contractId?: string, retryLink = false) {
    super(message);
    this.name = 'ContractRegisterError';
    this.stage = stage;
    this.contractId = contractId;
    this.retryLink = retryLink;
  }
}

export function createSubmitLock(): SubmitLock {
  let held = false;
  return {
    tryAcquire() {
      if (held) {
        return false;
      }
      held = true;
      return true;
    },
    release() {
      held = false;
    },
  };
}

export function extensionOf(originalName: string): string {
  const normalized = originalName.replaceAll('\\', '/');
  const slash = normalized.lastIndexOf('/');
  const name = (slash >= 0 ? normalized.slice(slash + 1) : normalized).toLowerCase();
  const dot = name.lastIndexOf('.');
  if (dot < 0 || dot === name.length - 1) {
    return '';
  }
  const extension = name.slice(dot + 1);
  return /^[a-z0-9]+$/.test(extension) ? extension : '';
}

export function validateSelectedFile(file: { name: string; size: number }): string | undefined {
  if (!Number.isFinite(file.size) || file.size <= 0) {
    return '文件不能为空';
  }
  if (file.size > MAX_UPLOAD_BYTES) {
    return '文件大小超出限制';
  }
  if (!ACCEPTED.has(extensionOf(file.name))) {
    return '不支持的文件类型';
  }
  return undefined;
}

export function formatByteSize(size: number): string {
  if (!Number.isFinite(size) || size < 0) {
    return '—';
  }
  if (size < 1024) {
    return `${size} B`;
  }
  if (size < 1024 * 1024) {
    return `${(size / 1024).toFixed(1)} KB`;
  }
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

export function storedFileStatusLabel(status: string): string {
  return FILE_STATUS_LABELS[status] ?? status;
}

export function contractStatusLabel(status: string): string {
  return CONTRACT_STATUS_LABELS[status] ?? status;
}

export function contractStatusOptions(): { value: string; label: string }[] {
  return Object.entries(CONTRACT_STATUS_LABELS).map(([value, label]) => ({ value, label }));
}

export function contractErrorText(error: unknown): string {
  if (error instanceof RequestError || error instanceof ContractRegisterError) {
    return error.message || '请求失败';
  }
  return error instanceof Error && error.message ? error.message : '请求失败';
}

export function contractRequestJson(draft: ContractDraft): string {
  const fields = {
    contractNo: requiredText(draft.contractNo, 64),
    title: requiredText(draft.title, 200),
    contractType: requiredText(draft.contractType, 50),
    counterpartyName: requiredText(draft.counterpartyName, 200),
    currency: currencyOf(draft.currency),
  };
  const amount = canonicalAmount(draft.amount);
  return `${JSON.stringify(fields).slice(0, -1)},"amount":${amount}}`;
}

export function validateContractDraft(draft: ContractDraft): string | undefined {
  try {
    contractRequestJson(draft);
    return undefined;
  } catch (error: unknown) {
    return contractErrorText(error);
  }
}

export function linkFileBody(fileId: string): { fileId: string; fileRole: typeof FILE_ROLE_ORIGINAL } {
  const id = fileId.trim();
  if (!id) {
    throw new RequestError('请求参数不合法', 400);
  }
  return { fileId: id, fileRole: FILE_ROLE_ORIGINAL };
}

export async function registerContractForFile<TContract extends { id: string }>(input: {
  draft: ContractDraft;
  fileId: string;
  existingContractId?: string;
  create: (draft: ContractDraft) => Promise<TContract>;
  link: (contractId: string, fileId: string) => Promise<unknown>;
  load: (contractId: string) => Promise<TContract>;
}): Promise<TContract> {
  let contractId = input.existingContractId?.trim() || undefined;
  if (!contractId) {
    let created: TContract;
    try {
      created = await input.create(input.draft);
    } catch (error: unknown) {
      throw new ContractRegisterError(contractErrorText(error), 'create');
    }
    contractId = created.id;
    if (!contractId) {
      throw new ContractRegisterError('没有返回合同', 'create');
    }
  }
  try {
    await input.link(contractId, input.fileId);
  } catch (error: unknown) {
    throw new ContractRegisterError(
      `合同已创建（${contractId}），关联文件失败：${contractErrorText(error)}`,
      'link',
      contractId,
      true,
    );
  }
  try {
    return await input.load(contractId);
  } catch (error: unknown) {
    throw new ContractRegisterError(
      `文件已关联到合同 ${contractId}，但没有读回合同详情：${contractErrorText(error)}`,
      'load',
      contractId,
      false,
    );
  }
}

function requiredText(value: string, max: number): string {
  const text = value.trim();
  if (!text || text.length > max) {
    throw new RequestError('请求参数不合法', 400);
  }
  return text;
}

function currencyOf(value: string): string {
  const currency = value.trim().toUpperCase();
  if (!/^[A-Z]{3}$/.test(currency)) {
    throw new RequestError('请求参数不合法', 400);
  }
  return currency;
}

function canonicalAmount(raw: string): string {
  const text = raw.trim();
  if (!/^\d{1,16}(\.\d{1,2})?$/.test(text)) {
    throw new RequestError('合同金额不合法', 400);
  }
  const [whole, fraction = ''] = text.split('.');
  const wholeNorm = whole.replace(/^0+(?=\d)/, '');
  const fractionNorm = fraction.replace(/0+$/, '');
  return fractionNorm.length > 0 ? `${wholeNorm}.${fractionNorm}` : wholeNorm;
}
