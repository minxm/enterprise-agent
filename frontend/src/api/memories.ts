import type { ApiResponse } from '../types/api';
import {
  createMemoryBody,
  memoryListParams,
  updateMemoryBody,
  versionBody,
  type MemoryCandidateView,
  type MemoryFilter,
  type MemoryScope,
  type MemoryType,
  type MemoryView,
} from '../memory/catalog';
import { RequestError, request } from './request';

export const MEMORIES_PATH = '/api/v1/agent/memories';
export const MEMORY_CANDIDATES_PATH = `${MEMORIES_PATH}/candidates`;
export const MEMORY_EXTRACT_PATH = `${MEMORIES_PATH}/extract`;

export function memoryPath(memoryId: string): string {
  return `${MEMORIES_PATH}/${memoryId}`;
}

export function archiveMemoryPath(memoryId: string): string {
  return `${memoryPath(memoryId)}/archive`;
}

export async function fetchMemories(filter: MemoryFilter): Promise<MemoryView[]> {
  const response = await request.get<ApiResponse<{ items?: MemoryView[] }>>(MEMORIES_PATH, {
    params: memoryListParams(filter),
  });
  return response.data.data?.items ?? [];
}

export async function fetchMemory(memoryId: string): Promise<MemoryView> {
  const response = await request.get<ApiResponse<MemoryView>>(memoryPath(memoryId));
  return requireMemory(response.data, '没有返回记忆');
}

export async function createMemory(input: {
  scope: MemoryScope;
  memoryType: MemoryType;
  content: string;
}): Promise<MemoryView> {
  const response = await request.post<ApiResponse<MemoryView>>(MEMORIES_PATH, createMemoryBody(input));
  return requireMemory(response.data, '没有返回记忆');
}

export async function updateMemory(memory: MemoryView, content: string): Promise<MemoryView> {
  const response = await request.put<ApiResponse<MemoryView>>(memoryPath(memory.id), updateMemoryBody(memory, content));
  return requireMemory(response.data, '没有返回记忆');
}

export async function archiveMemory(memory: MemoryView): Promise<MemoryView> {
  const response = await request.post<ApiResponse<MemoryView>>(archiveMemoryPath(memory.id), versionBody(memory));
  return requireMemory(response.data, '没有返回记忆');
}

export async function deleteMemory(memory: MemoryView): Promise<MemoryView> {
  const response = await request.delete<ApiResponse<MemoryView>>(memoryPath(memory.id), {
    data: versionBody(memory),
  });
  return requireMemory(response.data, '没有返回记忆');
}

export async function fetchMemoryCandidates(scope?: MemoryScope): Promise<MemoryCandidateView[]> {
  const response = await request.get<ApiResponse<{ items?: MemoryCandidateView[] }>>(MEMORY_CANDIDATES_PATH, {
    params: scope ? { scope } : {},
  });
  return response.data.data?.items ?? [];
}

export async function extractMemoryCandidates(conversationId: string, scope: MemoryScope): Promise<MemoryCandidateView[]> {
  const response = await request.post<ApiResponse<{ items?: MemoryCandidateView[] }>>(MEMORY_EXTRACT_PATH, {
    conversationId,
    scope,
  });
  return response.data.data?.items ?? [];
}

export async function confirmMemoryCandidate(
  candidate: MemoryCandidateView,
  content: string,
): Promise<MemoryView> {
  const response = await request.post<ApiResponse<MemoryView>>(`${MEMORY_CANDIDATES_PATH}/${candidate.id}/confirm`, {
    expectedVersion: candidate.version,
    content: content.trim(),
  });
  return requireMemory(response.data, '没有返回记忆');
}

export async function rejectMemoryCandidate(candidate: MemoryCandidateView): Promise<MemoryCandidateView> {
  const response = await request.post<ApiResponse<MemoryCandidateView>>(
    `${MEMORY_CANDIDATES_PATH}/${candidate.id}/reject`,
    { expectedVersion: candidate.version },
  );
  if (!response.data.data?.id) {
    throw new RequestError(response.data.message || '没有返回候选记忆', response.data.code);
  }
  return response.data.data;
}

function requireMemory(body: ApiResponse<MemoryView>, fallback: string): MemoryView {
  if (!body.data?.id) {
    throw new RequestError(body.message || fallback, body.code);
  }
  return body.data;
}
