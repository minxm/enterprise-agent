import { afterEach, describe, expect, it } from 'vitest';
import { setAccessTokenReader } from './request';
import { streamApprovalResume, streamApprovalRun } from './reviews';
import { streamKnowledgeQa } from './knowledgeQa';

afterEach(() => {
  setAccessTokenReader(() => undefined);
});

describe('event stream authorization', () => {
  it('sends the bearer token on knowledge QA, approval run, and approval resume', async () => {
    setAccessTokenReader(() => 'stream-token');
    const calls: { url: string; authorization: string | null }[] = [];
    const original = globalThis.fetch;
    globalThis.fetch = (async (url: string, init?: RequestInit) => {
      calls.push({ url: String(url), authorization: new Headers(init?.headers).get('Authorization') });
      return new Response(': heartbeat\n\n', { status: 200 });
    }) as typeof fetch;
    try {
      const signal = new AbortController().signal;
      await streamKnowledgeQa({ conversationId: 'c1', question: '问题' }, () => undefined, signal);
      await streamApprovalRun('approval-1', () => undefined, signal);
      await streamApprovalResume('approval-1', () => undefined, signal);
    } finally {
      globalThis.fetch = original;
    }

    expect(calls.map((call) => call.authorization)).toEqual([
      'Bearer stream-token',
      'Bearer stream-token',
      'Bearer stream-token',
    ]);
    expect(calls[0]?.url).toContain('/api/v1/agent/knowledge-qa/stream');
    expect(calls[1]?.url).toContain('/api/v1/approval-tasks/approval-1/run');
    expect(calls[2]?.url).toContain('/api/v1/approval-tasks/approval-1/resume');
  });
});
