import type { ApiResponse } from '../types/api';
import { selectKnowledgeStatus } from '../contracts/knowledge';
import { contractRequestJson, linkFileBody, type ContractDraft } from '../contracts/upload';
import { RequestError, request } from './request';

export const CONTRACTS_PATH = '/api/v1/contracts';

export interface ContractFileView {
  fileId: string;
  fileRole: string;
  filename: string;
  mediaType: string;
  byteSize: number;
  extension: string;
  checksumSha256: string;
  fileStatus: string;
  linkedAt?: string | null;
}

export interface ContractView {
  id: string;
  contractNo: string;
  title: string;
  contractType: string;
  counterpartyName: string;
  amount: number | string;
  currency: string;
  signDate?: string | null;
  effectiveDate?: string | null;
  expiryDate?: string | null;
  status: string;
  description?: string | null;
  createdBy?: string | null;
  updatedBy?: string | null;
  createdAt?: string | null;
  updatedAt?: string | null;
  files?: ContractFileView[];
}

export interface ContractPage {
  items: ContractView[];
  page: number;
  size: number;
  total: number;
}

export interface ContractListQuery {
  contractNo?: string;
  contractName?: string;
  counterpartyName?: string;
  contractType?: string;
  status?: string;
}

export async function fetchContracts(page = 0, size = 20, query: ContractListQuery = {}): Promise<ContractPage> {
  const params: Record<string, string | number> = { page, size };
  for (const [key, value] of Object.entries(query)) {
    if (typeof value === 'string' && value.trim()) {
      params[key] = value.trim();
    }
  }
  const response = await request.get<ApiResponse<ContractPage>>(CONTRACTS_PATH, { params });
  return requirePage(response.data, '没有返回合同列表');
}

export async function fetchContract(contractId: string): Promise<ContractView> {
  const response = await request.get<ApiResponse<ContractView>>(`${CONTRACTS_PATH}/${contractId}`);
  return requireContract(response.data, '没有返回合同');
}

export async function fetchContractFiles(contractId: string): Promise<ContractFileView[]> {
  const response = await request.get<ApiResponse<ContractFileView[]>>(`${CONTRACTS_PATH}/${contractId}/files`);
  if (!Array.isArray(response.data.data)) {
    throw new RequestError(response.data.message || '没有返回合同文件', response.data.code);
  }
  return response.data.data;
}

export async function createContract(draft: ContractDraft): Promise<ContractView> {
  const response = await request.post<ApiResponse<ContractView>>(CONTRACTS_PATH, contractRequestJson(draft), {
    headers: { 'Content-Type': 'application/json' },
  });
  return requireContract(response.data, '没有返回合同');
}

export interface ContractVersionView {
  versionId: string;
  versionNo: number;
  versionLabel: string;
  fileId: string;
  filename: string;
  mediaType: string;
  byteSize: number;
  extension: string;
  checksumSha256: string;
  fileStatus: string;
  changeSummary: string;
  current: boolean;
  createdBy?: string | null;
  createdAt?: string | null;
}

export interface KnowledgeStatusView {
  fileId: string;
  contractId: string;
  storageStatus: string;
  knowledgeStatus: string;
  stage?: string | null;
  error?: string | null;
  documentId?: string | null;
  attempt: number;
}

export async function fetchContractVersions(contractId: string): Promise<ContractVersionView[]> {
  const response = await request.get<ApiResponse<ContractVersionView[]>>(`${CONTRACTS_PATH}/${contractId}/versions`);
  if (!Array.isArray(response.data.data)) {
    throw new RequestError(response.data.message || '没有返回合同版本', response.data.code);
  }
  return response.data.data;
}

export async function createContractVersion(
  contractId: string,
  fileId: string,
  changeSummary: string,
): Promise<ContractVersionView> {
  const response = await request.post<ApiResponse<ContractVersionView>>(`${CONTRACTS_PATH}/${contractId}/versions`, {
    fileId,
    changeSummary,
  });
  if (!response.data.data?.versionId) {
    throw new RequestError(response.data.message || '没有返回合同版本', response.data.code);
  }
  return response.data.data;
}

export function contractKnowledgePath(contractId: string, fileId: string): string {
  return `${CONTRACTS_PATH}/${contractId}/files/${fileId}/knowledge`;
}

export async function fetchKnowledgeStatus(contractId: string, fileId: string): Promise<KnowledgeStatusView> {
  const response = await request.get<ApiResponse<KnowledgeStatusView>>(contractKnowledgePath(contractId, fileId));
  return requireKnowledge(response.data);
}

export async function submitContractKnowledge(contractId: string, fileId: string): Promise<KnowledgeStatusView> {
  const response = await request.post<ApiResponse<KnowledgeStatusView>>(contractKnowledgePath(contractId, fileId));
  return requireKnowledge(response.data);
}

export async function startContractKnowledge(
  contractId: string,
  fileId: string,
  baseline?: KnowledgeStatusView,
): Promise<KnowledgeStatusView> {
  const submitted = await submitContractKnowledge(contractId, fileId);
  const viewed = await fetchKnowledgeStatus(contractId, fileId);
  return selectKnowledgeStatus(baseline, submitted, viewed);
}

export async function linkContractFile(contractId: string, fileId: string): Promise<ContractFileView> {
  const response = await request.post<ApiResponse<ContractFileView>>(
    `${CONTRACTS_PATH}/${contractId}/files`,
    linkFileBody(fileId),
  );
  if (!response.data.data?.fileId) {
    throw new RequestError(response.data.message || '没有返回合同文件', response.data.code);
  }
  return response.data.data;
}

function requireContract(body: ApiResponse<ContractView>, fallback: string): ContractView {
  if (!body.data?.id) {
    throw new RequestError(body.message || fallback, body.code);
  }
  return body.data;
}

function requireKnowledge(body: ApiResponse<KnowledgeStatusView>): KnowledgeStatusView {
  if (!body.data?.fileId || !body.data.knowledgeStatus) {
    throw new RequestError(body.message || '没有返回知识入库状态', body.code);
  }
  return body.data;
}

function requirePage(body: ApiResponse<ContractPage>, fallback: string): ContractPage {
  if (!body.data || !Array.isArray(body.data.items) || typeof body.data.total !== 'number') {
    throw new RequestError(body.message || fallback, body.code);
  }
  return body.data;
}
