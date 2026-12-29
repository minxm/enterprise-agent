import { Button, Card, Input, Modal, Select, Space, Table, Tag, Typography, Alert } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useCallback, useEffect, useState } from 'react';
import { fetchConversations } from '../../api/knowledgeQa';
import {
  confirmMemoryCandidate,
  extractMemoryCandidates,
  fetchMemories,
  fetchMemory,
  fetchMemoryCandidates,
  rejectMemoryCandidate,
} from '../../api/memories';
import type { ConversationSummary } from '../../knowledge/sessions';
import { commitArchive, commitDelete, commitMemory } from '../../memory/actions';
import {
  ARCHIVE_CONFIRM,
  DELETE_CONFIRM,
  EMPTY_MEMORY_FILTER,
  VERSION_CONFLICT,
  MEMORY_SCOPES,
  MEMORY_STATUSES,
  MEMORY_TYPES,
  formatMemoryTime,
  isActiveMemory,
  memoryErrorText,
  scopeLabel,
  statusLabel,
  typeLabel,
  type MemoryFilter,
  type MemoryScope,
  type MemoryStatus,
  type MemoryType,
  type MemoryCandidateView,
  type MemoryView,
} from '../../memory/catalog';
import MemoryEditor, { type MemoryDraft } from './MemoryEditor';

export default function MemoryPage() {
  const [filter, setFilter] = useState<MemoryFilter>(EMPTY_MEMORY_FILTER);
  const [items, setItems] = useState<MemoryView[]>([]);
  const [loading, setLoading] = useState(true);
  const [pageError, setPageError] = useState<string>();
  const [editorOpen, setEditorOpen] = useState(false);
  const [editing, setEditing] = useState<MemoryView>();
  const [submitting, setSubmitting] = useState(false);
  const [candidates, setCandidates] = useState<MemoryCandidateView[]>([]);
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [conversationId, setConversationId] = useState<string>();
  const [extractScope, setExtractScope] = useState<MemoryScope>('user');
  const [extracting, setExtracting] = useState(false);
  const [confirming, setConfirming] = useState<MemoryCandidateView>();
  const [confirmText, setConfirmText] = useState('');
  const [detail, setDetail] = useState<MemoryView>();

  const load = useCallback(async (nextFilter: MemoryFilter) => {
    setLoading(true);
    try {
      const memories = await fetchMemories(nextFilter);
      const pending = await fetchMemoryCandidates(nextFilter.scope);
      setItems(memories);
      setCandidates(pending);
      setPageError(undefined);
      return true;
    } catch (error: unknown) {
      setItems([]);
      setCandidates([]);
      setPageError(memoryErrorText(error));
      return false;
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load(filter);
  }, [filter, load]);

  useEffect(() => {
    void fetchConversations()
      .then((page) => setConversations(page.items))
      .catch(() => setConversations([]));
  }, []);

  const submit = async (draft: MemoryDraft) => {
    setSubmitting(true);
    try {
      const result = await commitMemory(editing, draft);
      setEditorOpen(false);
      setEditing(undefined);
      const loaded = await load(filter);
      if (result.conflict && loaded) {
        setPageError(VERSION_CONFLICT);
      }
    } catch (error: unknown) {
      setPageError(memoryErrorText(error));
    } finally {
      setSubmitting(false);
    }
  };

  const confirmArchive = (memory: MemoryView) => {
    Modal.confirm({
      title: '归档这条记忆？',
      content: ARCHIVE_CONFIRM,
      okText: '归档',
      cancelText: '取消',
      onOk: async () => {
        try {
          await commitArchive(memory);
          await load(filter);
        } catch (error: unknown) {
          setPageError(memoryErrorText(error));
        }
      },
    });
  };

  const confirmDelete = (memory: MemoryView) => {
    Modal.confirm({
      title: '删除这条记忆？',
      content: DELETE_CONFIRM,
      okText: '删除',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        try {
          await commitDelete(memory);
          await load(filter);
        } catch (error: unknown) {
          setPageError(memoryErrorText(error));
        }
      },
    });
  };

  const columns: ColumnsType<MemoryView> = [
    { title: '内容', dataIndex: 'content', ellipsis: true },
    { title: '类型', dataIndex: 'memoryType', width: 120, render: (value: string) => typeLabel(value) },
    { title: '范围', dataIndex: 'scope', width: 100, render: (value: string) => scopeLabel(value) },
    {
      title: '状态',
      dataIndex: 'status',
      width: 110,
      render: (value: string) => <Tag color={value === 'active' ? 'green' : 'default'}>{statusLabel(value)}</Tag>,
    },
    {
      title: '更新时间',
      dataIndex: 'updatedAt',
      width: 190,
      render: (value: string | null | undefined) => formatMemoryTime(value),
    },
    {
      title: '操作',
      key: 'actions',
      width: 240,
      render: (_value, memory) => (
        <Space>
          <Button
            type="link"
            onClick={() => {
              void fetchMemory(memory.id)
                .then((record) => setDetail(record))
                .catch((error: unknown) => setPageError(memoryErrorText(error)));
            }}
          >
            详情
          </Button>
          <Button
            type="link"
            disabled={memory.status === 'deleted'}
            onClick={() => {
              setEditing(memory);
              setEditorOpen(true);
            }}
          >
            修改
          </Button>
          <Button type="link" disabled={!isActiveMemory(memory)} onClick={() => confirmArchive(memory)}>
            归档
          </Button>
          <Button type="link" danger disabled={memory.status === 'deleted'} onClick={() => confirmDelete(memory)}>
            删除
          </Button>
        </Space>
      ),
    },
  ];

  return (
    <Space direction="vertical" size={16} style={{ display: 'flex' }}>
      <Typography.Title level={3} style={{ margin: 0 }}>
        长期记忆
      </Typography.Title>
      <Typography.Paragraph type="secondary" style={{ margin: 0 }}>
        这里管理个人记忆和企业记忆。它们是 Agent 可召回的偏好，不是知识问答配置，也不能当作合同事实。AI 提取的内容只会成为候选，确认前不会写入正式记忆。
      </Typography.Paragraph>
      <Card>
          <Space direction="vertical" size={16} style={{ display: 'flex' }}>
            <Space wrap>
              <Select
                allowClear
                placeholder="范围"
                style={{ width: 140 }}
                value={filter.scope}
                options={MEMORY_SCOPES.map((scope) => ({ value: scope, label: scopeLabel(scope) }))}
                onChange={(scope?: MemoryScope) => setFilter((current) => ({ ...current, scope }))}
              />
              <Select
                allowClear
                placeholder="类型"
                style={{ width: 160 }}
                value={filter.memoryType}
                options={MEMORY_TYPES.map((memoryType) => ({ value: memoryType, label: typeLabel(memoryType) }))}
                onChange={(memoryType?: MemoryType) => setFilter((current) => ({ ...current, memoryType }))}
              />
              <Select
                allowClear
                placeholder="状态"
                style={{ width: 140 }}
                value={filter.status}
                options={MEMORY_STATUSES.map((status) => ({ value: status, label: statusLabel(status) }))}
                onChange={(status?: MemoryStatus) => setFilter((current) => ({ ...current, status }))}
              />
              <Button
                onClick={() => setFilter((current) => ({ ...current, includeExpired: !current.includeExpired }))}
              >
                {filter.includeExpired ? '隐藏过期' : '包含过期'}
              </Button>
              <Button
                type="primary"
                onClick={() => {
                  setEditing(undefined);
                  setEditorOpen(true);
                }}
              >
                新建记忆
              </Button>
            </Space>
            {pageError ? <Alert type="error" showIcon message={pageError} /> : null}
            <Space wrap>
              <Select
                allowClear
                placeholder="选择会话后提取候选"
                style={{ width: 280 }}
                value={conversationId}
                options={conversations.map((item) => ({
                  value: item.conversationId,
                  label: item.conversationId,
                }))}
                onChange={(value?: string) => setConversationId(value)}
              />
              <Select
                style={{ width: 140 }}
                value={extractScope}
                options={MEMORY_SCOPES.map((scope) => ({ value: scope, label: scopeLabel(scope) }))}
                onChange={(scope: MemoryScope) => setExtractScope(scope)}
              />
              <Button
                loading={extracting}
                disabled={!conversationId}
                onClick={() => {
                  if (!conversationId) {
                    return;
                  }
                  setExtracting(true);
                  void extractMemoryCandidates(conversationId, extractScope)
                    .then(() => load(filter))
                    .catch((error: unknown) => setPageError(memoryErrorText(error)))
                    .finally(() => setExtracting(false));
                }}
              >
                提取候选
              </Button>
            </Space>
            <Table
              rowKey="id"
              columns={[
                { title: '候选内容', dataIndex: 'content', ellipsis: true },
                { title: '类型', dataIndex: 'memoryType', width: 120, render: (value: string) => typeLabel(value) },
                { title: '范围', dataIndex: 'scope', width: 100, render: (value: string) => scopeLabel(value) },
                {
                  title: '操作',
                  key: 'candidate-actions',
                  width: 180,
                  render: (_value, candidate: MemoryCandidateView) => (
                    <Space>
                      <Button
                        type="link"
                        onClick={() => {
                          setConfirming(candidate);
                          setConfirmText(candidate.content);
                        }}
                      >
                        确认
                      </Button>
                      <Button
                        type="link"
                        danger
                        onClick={() => {
                          void rejectMemoryCandidate(candidate)
                            .then(() => load(filter))
                            .catch((error: unknown) => setPageError(memoryErrorText(error)));
                        }}
                      >
                        拒绝
                      </Button>
                    </Space>
                  ),
                },
              ]}
              dataSource={candidates}
              loading={loading}
              pagination={false}
              locale={{ emptyText: '没有待确认的候选记忆' }}
            />
            <Table
              rowKey="id"
              columns={columns}
              dataSource={items}
              loading={loading}
              pagination={false}
              locale={{ emptyText: pageError ? '列表没有加载成功' : '还没有记忆' }}
            />
          </Space>
        </Card>
      <MemoryEditor
        open={editorOpen}
        memory={editing}
        submitting={submitting}
        onCancel={() => {
          setEditorOpen(false);
          setEditing(undefined);
        }}
        onSubmit={(draft) => void submit(draft)}
      />
      <Modal
        title="记忆详情"
        open={Boolean(detail)}
        footer={null}
        onCancel={() => setDetail(undefined)}
      >
        {detail ? (
          <Space direction="vertical" size={8} style={{ display: 'flex' }}>
            <Typography.Paragraph style={{ margin: 0 }}>{detail.content || '（正文已清空）'}</Typography.Paragraph>
            <Typography.Text type="secondary">
              {scopeLabel(detail.scope)} · {typeLabel(detail.memoryType)} · {statusLabel(detail.status)} · 版本 {detail.version}
            </Typography.Text>
          </Space>
        ) : null}
      </Modal>
      <Modal
        title="确认这条候选记忆？"
        open={Boolean(confirming)}
        okText="确认写入"
        cancelText="取消"
        confirmLoading={submitting}
        onCancel={() => {
          setConfirming(undefined);
          setConfirmText('');
        }}
        onOk={() => {
          if (!confirming) {
            return;
          }
          setSubmitting(true);
          void confirmMemoryCandidate(confirming, confirmText)
            .then(() => {
              setConfirming(undefined);
              setConfirmText('');
              return load(filter);
            })
            .catch((error: unknown) => setPageError(memoryErrorText(error)))
            .finally(() => setSubmitting(false));
        }}
      >
        <Typography.Paragraph type="secondary">
          确认后才会写入正式记忆。未确认的候选不会被任何 Agent 召回。
        </Typography.Paragraph>
        <Input.TextArea
          rows={4}
          maxLength={1000}
          value={confirmText}
          onChange={(event) => setConfirmText(event.target.value)}
        />
      </Modal>
    </Space>
  );
}
