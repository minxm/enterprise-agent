import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import type { ApprovalView } from '../../approval/catalog';
import ApprovalProcess from './ApprovalProcess';

const task: ApprovalView = {
  approvalId: 'approval-1',
  contractId: 'contract-1',
  status: 'pending',
  requestedBy: 'user-1',
  version: 0,
  reviewResult: null,
};

describe('approval process view', () => {
  it('states that unrecorded pipeline steps cannot be traced', () => {
    const html = renderToStaticMarkup(<ApprovalProcess task={task} audits={[]} />);

    expect(html).toContain('过程状态按服务端已保存');
    expect(html).toContain('不可追溯');
    expect(html).toContain('合同文件解析');
    expect(html).toContain('没有单独持久化的文件解析事件');
    expect(html).not.toContain('100%');
  });
});
