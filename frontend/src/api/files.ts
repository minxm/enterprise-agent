import type { ApiResponse } from '../types/api';
import { RequestError, request } from './request';

export const FILES_PATH = '/api/v1/files';
export const FILES_UPLOAD_PATH = '/api/v1/files/upload';
export const UPLOAD_TIMEOUT_MS = 120_000;

export interface StoredFileView {
  id: string;
  filename: string;
  mediaType: string;
  byteSize: number;
  extension: string;
  checksumSha256: string;
  status: string;
  uploadedBy: string;
  createdAt?: string | null;
}

export interface StoredFilePage {
  items: StoredFileView[];
  page: number;
  size: number;
  total: number;
}

export async function fetchStoredFiles(page = 0, size = 20): Promise<StoredFilePage> {
  const response = await request.get<ApiResponse<StoredFilePage>>(FILES_PATH, {
    params: { page, size },
  });
  return requirePage(response.data, '没有返回文件列表');
}

export async function uploadStoredFile(
  file: Blob & { name?: string },
  onProgress?: (percent: number | null) => void,
): Promise<StoredFileView> {
  const body = new FormData();
  body.append('file', file, file.name);
  const response = await request.post<ApiResponse<StoredFileView>>(FILES_UPLOAD_PATH, body, {
    timeout: UPLOAD_TIMEOUT_MS,
    onUploadProgress: (event) => {
      if (!onProgress) {
        return;
      }
      if (!event.total) {
        onProgress(null);
        return;
      }
      onProgress(Math.min(100, Math.round((event.loaded / event.total) * 100)));
    },
  });
  return requireFile(response.data);
}

function requireFile(body: ApiResponse<StoredFileView>): StoredFileView {
  if (!body.data?.id || !body.data.status) {
    throw new RequestError(body.message || '没有返回文件', body.code);
  }
  return body.data;
}

function requirePage(body: ApiResponse<StoredFilePage>, fallback: string): StoredFilePage {
  if (!body.data || !Array.isArray(body.data.items) || typeof body.data.total !== 'number') {
    throw new RequestError(body.message || fallback, body.code);
  }
  return body.data;
}
