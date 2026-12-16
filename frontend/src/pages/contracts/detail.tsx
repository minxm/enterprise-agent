import { Alert, Button, Card, Descriptions, Space, Table, Tag, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { fetchPendingApprovals } from '../../api/approvals';
import {
  createContractVersion,
  fetchContract,
  fetchContractVersions,
  fetchKnowledgeStatus,
  submitContractKnowledge,
  type ContractVersionView,
  type ContractView,
  type KnowledgeStatusView,
} from '../../api/contracts';
import { canDecide, type ApprovalView } from '../../approval/catalog';
import {
  knowledgeAction,
  knowledgeAvailability,
  knowledgeStatusText,
  sameKnowledgeSnapshot,
  selectKnowledgeStatus,
  showIngestButton,
  versionSummary,
} from '../../contracts/knowledge';
import {
  canCreateContractVersion,
  contractReviewStatusLabel,
  preferredVersionId,
  reviewWorkbenchPath,
  supportsKnowledge,
} from '../../contracts/review';
import { contractErrorText, contractStatusLabel, createSubmitLock } from '../../contracts/upload';

type FileKnowledge =
  | { phase: 'loading' }
  | { phase: 'error'; message: string }
  | { phase: 'status'; view: KnowledgeStatusView };

export default function ContractDetailPage() {
  const navigate = useNavigate();
  const params = useParams();
  const contractId = params.contractId ?? '';
  const [contract, setContract] = useState<ContractView>();
  const [versions, setVersions] = useState<ContractVersionView[]>([]);
  const [pending, setPending] = useState<ApprovalView>();
  const [reviewState, setReviewState] = useState<'pending' | 'none' | 'unknown'>('unknown');
  const [loading, setLoading] = useState(true);
  const [working, setWorking] = useState(false);
  const [pageError, setPageError] = useState<string>();
  const [knowledge, setKnowledge] = useState<Record<string, FileKnowledge>>({});
  const [ingesting, setIngesting] = useState<Record<string, boolean>>({});
  const [statusEpoch, setStatusEpoch] = useState(0);
  const lock = useRef(createSubmitLock());
  const polls = useRef<Record<string, number>>({});
  const baselines = useRef<Record<string, KnowledgeStatusView | undefined>>({});
  const queryGeneration = useRef<Record<string, number>>({});

  const load = useCallback(async () => {
    if (!contractId) {
      setLoading(false);
      return;
    }
    setLoading(true);
    setPageError(undefined);
    try {
      const [loadedContract, loadedVersions] = await Promise.all([
        fetchContract(contractId),
        fetchContractVersions(contractId),
      ]);
      setContract(loadedContract);
      setVersions(loadedVersions);
      setStatusEpoch((value) => value + 1);
    } catch (error: unknown) {
      setPageError(contractErrorText(error));
    } finally {
      setLoading(false);
    }
    try {
      const task = (await fetchPendingApprovals()).find((item) => item.contractId === contractId);
      setPending(task);
      setReviewState(task ? 'pending' : 'none');
    } catch {
      setPending(undefined);
      setReviewState('unknown');
    }
  }, [contractId]);

  useEffect(() => {
    void load();
  }, [load]);

  const loadedId = contract?.id;
  const eligibleFiles = (contract?.files ?? []).filter((file) => supportsKnowledge(file.extension));
  const eligibleKey = eligibleFiles.map((file) => file.fileId).join(',');

  useEffect(() => {
    if (!loadedId || eligibleFiles.length === 0) {
      return;
    }
    let cancelled = false;
    const files = eligibleFiles;
    polls.current = {};
    baselines.current = {};
    setKnowledge((current) => {
      const next = { ...current };
      for (const file of files) {
        next[file.fileId] = { phase: 'loading' };
      }
      return next;
    });
    for (const file of files) {
      const generation = (queryGeneration.current[file.fileId] ?? 0) + 1;
      queryGeneration.current[file.fileId] = generation;
      void fetchKnowledgeStatus(loadedId, file.fileId)
        .then((view) => {
          if (!cancelled && queryGeneration.current[file.fileId] === generation) {
            setKnowledge((current) => ({ ...current, [file.fileId]: { phase: 'status', view } }));
          }
        })
        .catch((error: unknown) => {
          if (!cancelled && queryGeneration.current[file.fileId] === generation) {
            setKnowledge((current) => ({ ...current, [file.fileId]: { phase: 'error', message: contractErrorText(error) } }));
          }
        });
    }
    return () => {
      cancelled = true;
    };
  }, [loadedId, eligibleKey, statusEpoch]);

  useEffect(() => {
    if (!loadedId) {
      return;
    }
    const processing = Object.entries(knowledge).filter(
      ([, item]) => item.phase === 'status' && item.view.knowledgeStatus === 'processing',
    );
    if (processing.length === 0) {
      return;
    }
    const timer = window.setInterval(() => {
      for (const [fileId] of processing) {
        const seen = (polls.current[fileId] ?? 0) + 1;
        if (seen > 15) {
          continue;
        }
        polls.current[fileId] = seen;
        void fetchKnowledgeStatus(loadedId, fileId)
          .then((view) => {
            setKnowledge((current) => {
              const record = current[fileId];
              const shown = record?.phase === 'status' ? record.view : undefined;
              const next = seen >= 15 ? view : selectKnowledgeStatus(baselines.current[fileId], shown, view);
              if (shown && sameKnowledgeSnapshot(shown, next)) {
                return current;
              }
              if (next.knowledgeStatus !== 'processing') {
                delete baselines.current[fileId];
              }
              return { ...current, [fileId]: { phase: 'status', view: next } };
            });
          })
          .catch(() => undefined);
      }
    }, 2000);
    return () => {
      window.clearInterval(timer);
    };
  }, [loadedId, knowledge]);

  const current = versions.find((item) => item.current);
  const reviewVersionId = preferredVersionId(versions, current?.versionId);

  const ingest = async (fileId: string) => {
    const currentKnowledge = knowledge[fileId];
    const availability = knowledgeAvailability(currentKnowledge?.phase === 'status' ? currentKnowledge.view.knowledgeStatus : undefined);
    const retryAfterError = currentKnowledge?.phase === 'error';
    if (!contract || ingesting[fileId] || (!retryAfterError && !showIngestButton(availability))) {
      return;
    }
    const baseline: KnowledgeStatusView = currentKnowledge?.phase === 'status'
      ? currentKnowledge.view
      : {
          fileId,
          contractId: contract.id,
          storageStatus: '',
          knowledgeStatus: 'absent',
          stage: null,
          error: null,
          documentId: null,
          attempt: 0,
        };
    const generation = (queryGeneration.current[fileId] ?? 0) + 1;
    queryGeneration.current[fileId] = generation;
    baselines.current[fileId] = baseline;
    polls.current[fileId] = 0;
    setIngesting((current) => ({ ...current, [fileId]: true }));
    try {
      const submitted = await submitContractKnowledge(contract.id, fileId);
      if (queryGeneration.current[fileId] !== generation) {
        return;
      }
      setKnowledge((current) => ({ ...current, [fileId]: { phase: 'status', view: submitted } }));
      const viewed = await fetchKnowledgeStatus(contract.id, fileId);
      if (queryGeneration.current[fileId] !== generation) {
        return;
      }
      const next = selectKnowledgeStatus(baseline, submitted, viewed);
      if (next.knowledgeStatus !== 'processing') {
        delete baselines.current[fileId];
      }
      setKnowledge((current) => ({ ...current, [fileId]: { phase: 'status', view: next } }));
    } catch (error: unknown) {
      if (queryGeneration.current[fileId] === generation) {
        delete baselines.current[fileId];
        setKnowledge((current) => ({ ...current, [fileId]: { phase: 'error', message: contractErrorText(error) } }));
      }
    } finally {
      setIngesting((current) => ({ ...current, [fileId]: false }));
    }
  };

  const createVersion = async (fileId: string) => {
    if (!lock.current.tryAcquire()) {
      return;
    }
    setWorking(true);
    setPageError(undefined);
    try {
      await createContractVersion(contractId, fileId, '提交审查');
      setVersions(await fetchContractVersions(contractId));
    } catch (error: unknown) {
      setPageError(contractErrorText(error));
    } finally {
      lock.current.release();
      setWorking(false);
    }
  };

  const versionColumns: ColumnsType<ContractVersionView> = [
    { title: '版本', dataIndex: 'versionLabel', width: 120 },
    { title: '文件', dataIndex: 'filename', ellipsis: true },
    {
      title: '是否当前版本',
      dataIndex: 'current',
      width: 130,
      render: (value: boolean) => (value ? <Tag color="blue">当前有效版本</Tag> : '历史版本'),
    },
    { title: '版本标识', dataIndex: 'versionId', ellipsis: true },
  ];

  return (
    <Space direction="vertical" size={16} style={{ display: 'flex' }}>
      <Space>
        <Button onClick={() => navigate('/contracts')}>返回合同列表</Button>
        <Button onClick={() => void load()} disabled={loading || working}>
          刷新
        </Button>
      </Space>
      <Typography.Title level={3} style={{ margin: 0 }} data-testid="contract-detail-title">
        合同详情
      </Typography.Title>
      <Typography.Paragraph type="secondary" style={{ margin: 0 }}>
        这里查看合同资料、关联文件和版本。发起审核后进入智能审核页，不在这里执行模型审核。
      </Typography.Paragraph>
      {pageError ? <Alert type="error" showIcon message={pageError} /> : null}
      <Card loading={loading} title="合同资料">
        {contract ? (
          <Descriptions column={1} bordered size="small">
            <Descriptions.Item label="合同编号">{contract.contractNo}</Descriptions.Item>
            <Descriptions.Item label="名称">{contract.title}</Descriptions.Item>
            <Descriptions.Item label="类型">{contract.contractType}</Descriptions.Item>
            <Descriptions.Item label="相对方">{contract.counterpartyName}</Descriptions.Item>
            <Descriptions.Item label="金额">
              {contract.amount} {contract.currency}
            </Descriptions.Item>
            <Descriptions.Item label="合同标识">{contract.id}</Descriptions.Item>
            <Descriptions.Item label="合同状态">
              <Tag data-testid="contract-status">
                {contractStatusLabel(contract.status)}（{contract.status}）
              </Tag>
            </Descriptions.Item>
            <Descriptions.Item label="审核状态">
              <span data-testid="detail-review-status">{contractReviewStatusLabel(reviewState)}</span>
            </Descriptions.Item>
            <Descriptions.Item label="当前有效版本">
              {current ? `${current.versionLabel} · ${current.filename}` : '还没有版本'}
            </Descriptions.Item>
          </Descriptions>
        ) : null}
      </Card>
      <Card title="关联文件与版本">
        <Space direction="vertical" size={12} style={{ display: 'flex' }}>
          {(contract?.files ?? []).length === 0 ? <Typography.Text type="secondary">没有关联文件</Typography.Text> : null}
          {(contract?.files ?? []).map((file) => {
            const record = knowledge[file.fileId];
            const view = record?.phase === 'status' ? record.view : undefined;
            const availability = knowledgeAvailability(view?.knowledgeStatus);
            const eligible = supportsKnowledge(file.extension);
            const action = knowledgeAction({
              eligible,
              availability,
              requestFailed: record?.phase === 'error',
              inFlight: Boolean(ingesting[file.fileId]),
            });
            return (
              <Space key={file.fileId} direction="vertical" size={4}>
                <span>
                  {file.filename} · {file.extension} · {file.fileId}
                </span>
                <Typography.Text type="secondary">所属版本：{versionSummary(versions, file.fileId)}</Typography.Text>
                {eligible ? (
                  <Typography.Text data-testid={`knowledge-status-${file.fileId}`}>
                    知识入库：{knowledgeLine(record)}
                  </Typography.Text>
                ) : (
                  <Typography.Text type="secondary">
                    {file.extension.toLowerCase() === 'doc'
                      ? 'DOC 当前仅支持上传存档，不能入库或发起智能审查'
                      : '该文件类型不能入库或发起智能审查'}
                  </Typography.Text>
                )}
                {view?.knowledgeStatus === 'failed' && view.error ? (
                  <Alert type="error" showIcon message={view.error} />
                ) : null}
                {record?.phase === 'error' ? <Alert type="error" showIcon message={record.message} /> : null}
                <Space wrap>
                  {canCreateContractVersion(contract?.status ?? '') ? (
                    <Button disabled={working} onClick={() => void createVersion(file.fileId)}>
                      用该文件创建版本
                    </Button>
                  ) : null}
                  {action.visible ? (
                    <Button
                      data-testid={`ingest-${file.fileId}`}
                      disabled={action.disabled}
                      onClick={() => void ingest(file.fileId)}
                    >
                      {ingesting[file.fileId] ? '正在提交' : '知识入库'}
                    </Button>
                  ) : null}
                </Space>
              </Space>
            );
          })}
          <Table
            rowKey="versionId"
            columns={versionColumns}
            dataSource={versions}
            loading={loading}
            pagination={false}
            locale={{ emptyText: '没有版本' }}
          />
          <Space wrap>
            <Button
              type="primary"
              data-testid="open-review-workbench"
              disabled={!contract}
              onClick={() => navigate(reviewWorkbenchPath(contractId, reviewVersionId))}
            >
              发起智能审核
            </Button>
            {pending && canDecide(pending) ? (
              <Button data-testid="open-pending-approval" onClick={() => navigate(`/approvals/${pending.approvalId}`)}>
                查看待审批任务
              </Button>
            ) : null}
          </Space>
        </Space>
      </Card>
    </Space>
  );
}

function knowledgeLine(record: FileKnowledge | undefined): string {
  if (!record || record.phase === 'loading') {
    return '正在查询';
  }
  if (record.phase === 'error') {
    return '状态没有查询成功';
  }
  return knowledgeStatusText(record.view);
}
