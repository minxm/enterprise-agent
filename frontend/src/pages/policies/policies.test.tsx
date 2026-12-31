import { describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { navigationItems } from '../../layouts/MainLayout';
import type { PolicyItem } from '../../api/policies';
import { PoliciesScreen, policyStatusLabel } from './index';

vi.mock('../../api/policies', async () => {
  const actual = await vi.importActual<typeof import('../../api/policies')>('../../api/policies');
  return {
    ...actual,
    listPolicies: vi.fn(),
    createPolicy: vi.fn(),
    disablePolicy: vi.fn(),
    downloadPolicy: vi.fn(),
  };
});

const active: PolicyItem = {
  id: 'policy-1',
  title: '账期制度',
  status: 'active',
  fileId: 'file-1',
  filename: 'policy.txt',
  mediaType: 'text/plain',
  byteSize: 12,
  extension: 'txt',
  checksumSha256: 'a'.repeat(64),
  createdBy: 'admin-1',
  createdAt: '2026-12-29T08:00:00Z',
  updatedAt: '2026-12-29T08:00:00Z',
};

describe('policy screens', () => {
  it('shows titles and disable for an administrator', () => {
    const html = renderToStaticMarkup(
      <PoliciesScreen
        allowed
        items={[active, { ...active, id: 'policy-2', title: '旧范本', status: 'disabled' }]}
        onCreate={() => undefined}
        onDisable={() => undefined}
        onDownload={() => undefined}
      />,
    );

    expect(html).toContain('条款库');
    expect(html).toContain('账期制度');
    expect(html).toContain('旧范本');
    expect(html).toContain(policyStatusLabel('active'));
    expect(html).toContain(policyStatusLabel('disabled'));
    expect(html).toMatch(/停\s*用/);
    expect(navigationItems(false, false, true).map((item) => item.label)).toContain('条款库');
  });

  it('hides the policy page and menu from an employee', () => {
    const html = renderToStaticMarkup(
      <PoliciesScreen
        allowed={false}
        items={[]}
        onCreate={() => undefined}
        onDisable={() => undefined}
        onDownload={() => undefined}
      />,
    );

    expect(html).toContain('无权管理条款库');
    expect(html).not.toContain('保存条款');
    expect(navigationItems(false, false, false).map((item) => item.label)).not.toContain('条款库');
  });
});
