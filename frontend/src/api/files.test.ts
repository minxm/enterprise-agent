import { afterEach, describe, expect, it, vi } from 'vitest';
import { RequestError, request } from './request';
import { FILES_PATH, FILES_UPLOAD_PATH, UPLOAD_TIMEOUT_MS, fetchStoredFiles, uploadStoredFile } from './files';

const stored = {
  id: '00000000-0000-4000-8000-0000000000f1',
  filename: 'notes.pdf',
  mediaType: 'application/pdf',
  byteSize: 18,
  extension: 'pdf',
  checksumSha256: 'abc',
  status: 'ready',
  uploadedBy: '00000000-0000-4000-8000-0000000000u1',
  createdAt: '2026-12-04T01:00:00Z',
};

function ok<T>(data: T) {
  return { data: { code: 200, message: 'success', data } };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('stored file java client', () => {
  it('uploads only the file field to the Java route', async () => {
    const post = vi.spyOn(request, 'post').mockImplementation(async (_url, body, config) => {
      expect(body).toBeInstanceOf(FormData);
      config?.onUploadProgress?.({ loaded: 9, total: 18, bytes: 9, lengthComputable: true });
      return ok(stored);
    });
    const progress: Array<number | null> = [];
    const file = new File(['%PDF-1.4'], 'notes.pdf', { type: 'application/pdf' });

    await expect(uploadStoredFile(file, (percent) => progress.push(percent))).resolves.toEqual(stored);

    expect(post).toHaveBeenCalledTimes(1);
    expect(post.mock.calls[0]?.[0]).toBe(FILES_UPLOAD_PATH);
    expect(FILES_UPLOAD_PATH).toBe('/api/v1/files/upload');
    expect(String(FILES_UPLOAD_PATH)).not.toContain('/internal/');
    expect(String(FILES_UPLOAD_PATH)).not.toContain('8000');
    const form = post.mock.calls[0]?.[1] as FormData;
    expect(Array.from(form.keys())).toEqual(['file']);
    expect(form.get('tenantId')).toBeNull();
    expect(form.get('tenant_id')).toBeNull();
    expect(post.mock.calls[0]?.[2]).toMatchObject({ timeout: UPLOAD_TIMEOUT_MS });
    expect(progress).toEqual([50]);
  });

  it('lists files from Java and does not invent rows when the list is missing', async () => {
    const get = vi.spyOn(request, 'get').mockResolvedValueOnce(
      ok({ items: [stored], page: 0, size: 20, total: 1 }),
    );

    await expect(fetchStoredFiles()).resolves.toMatchObject({ total: 1, items: [stored] });
    expect(get).toHaveBeenCalledWith(FILES_PATH, { params: { page: 0, size: 20 } });

    vi.spyOn(request, 'get').mockResolvedValueOnce(ok({}));
    await expect(fetchStoredFiles()).rejects.toBeInstanceOf(RequestError);
  });

  it('surfaces an upload failure without a file id', async () => {
    vi.spyOn(request, 'post').mockRejectedValue(new RequestError('不支持的文件类型', 400));

    await expect(uploadStoredFile(new File(['x'], 'a.exe'))).rejects.toMatchObject({
      message: '不支持的文件类型',
      status: 400,
    });
  });
});
