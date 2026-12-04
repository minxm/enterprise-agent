import { Alert, Button, Card, Descriptions, Select, Space, Tag, Typography } from 'antd';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { fetchPendingApprovals, fetchApproval } from '../../api/approvals';
import {
  createContractVersion,
  fetchContract,
  fetchContractVersions,
  fetchKnowledgeStatus,
  type ContractVersionView,
  type ContractView,
} from '../../api/contracts';
import type { SseFrame } from '../../api/sse';
import { restoreAccessToken } from '../../api/request';
import { startContractReview, streamApprovalRun } from '../../api/reviews';
import { storedReview, type ApprovalView } from '../../approval/catalog';
import ReviewFacts from '../../contracts/ReviewFacts';
import { contractErrorText, contractStatusLabel, createSubmitLock } from '../../contracts/upload';
import {
  SSE_PROGRESS_NOTE,
  canCreateContractVersion,
  canStartReview,
  knowledgeStatusLabel,
  reviewEventLabel,
  supportsKnowledge,
} from '../../contracts/review';

interface ShownEvent {
  event: string;
  label: string;
}

export default function ContractReviewPage() {
  const navigate = useNavigate();
  const params = useParams();
  const contractId = params.contractId ?? '';
  const [searchParams, setSearchParams] = useSearchParams();
  const approvalId = searchParams.get('approvalId') ?? '';
  const [token] = useState<string | undefined>(() => restoreAccessToken());
  const [contract, setContract] = useState<ContractView>();
  const [versions, setVersions] = useState<ContractVersionView[]>([]);
  const [versionId, setVersionId] = useState<string>();
  const [knowledgeStatus, setKnowledgeStatus] = useState<string>();
  const [approval, setApproval] = useState<ApprovalView>();
  const [events, setEvents] = useState<ShownEvent[]>([]);
  const [loading, setLoading] = useState(true);
  const [running, setRunning] = useState(false);
  const [pageError, setPageError] = useState<string>();
  const [streamNote, setStreamNote] = useState<string>();
  const lock = useRef(createSubmitLock());
  const runningRef = useRef(false);

  const rememberApproval = useCallback(
    (id: string) => {
      const next = new URLSearchParams(searchParams);
      next.set('approvalId', id);
      setSearchParams(next, { replace: true });
    },
    [searchParams, setSearchParams],
  );

  const load = useCallback(async () => {
    if (!contractId || runningRef.current) {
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
      const requested = approvalId;
      let task: ApprovalView | undefined;
      if (requested) {
        task = await fetchApproval(requested);
      } else {
        try {
          const pending = await fetchPendingApprovals();
          task = pending.find((item) => item.contractId === contractId);
          if (task) {
            rememberApproval(task.approvalId);
          }
        } catch {
          task = undefined;
        }
      }
      setApproval(task);
      const preferred = loadedVersions.find((item) => item.versionId === task?.versionId) ?? loadedVersions.find((item) => item.current) ?? loadedVersions[0];
      setVersionId((current) => current ?? preferred?.versionId);
    } catch (error: unknown) {
      setPageError(contractErrorText(error));
    } finally {
      setLoading(false);
    }
  }, [approvalId, contractId, rememberApproval]);

  useEffect(() => {
    if (!token) {
      setLoading(false);
      return;
    }
    void load();
  }, [load, token]);

  const selected = versions.find((item) => item.versionId === versionId);

  useEffect(() => {
    if (!token || !contractId || !selected || !supportsKnowledge(selected.extension)) {
      setKnowledgeStatus(undefined);
      return;
    }
    let cancelled = false;
    void fetchKnowledgeStatus(contractId, selected.fileId)
      .then((status) => {
        if (!cancelled) {
          setKnowledgeStatus(status.knowledgeStatus);
        }
      })
      .catch((error: unknown) => {
        if (!cancelled) {
          setKnowledgeStatus(undefined);
          setPageError(contractErrorText(error));
        }
      });
    return () => {
      cancelled = true;
    };
  }, [contractId, selected?.extension, selected?.fileId, token]);

  const gate = canStartReview({
    contractStatus: contract?.status ?? '',
    knowledgeStatus,
    hasPendingApproval: approval?.status === 'pending',
    extension: selected?.extension,
  });
  const saved = storedReview(approval?.reviewResult);

  const receiveFrames = (frame: SseFrame) => {
    setEvents((current) => [...current, { event: frame.event, label: reviewEventLabel(frame.event) }]);
  };

  const start = async () => {
    if (!selected || !gate.allowed || !lock.current.tryAcquire()) {
      return;
    }
    runningRef.current = true;
    setRunning(true);
    setPageError(undefined);
    setStreamNote(undefined);
    setEvents([]);
    const controller = new AbortController();
    let createdId = '';
    try {
      const created = await startContractReview(contractId, selected.versionId);
      createdId = created.approvalId;
      setApproval(created);
      rememberApproval(created.approvalId);
      await streamApprovalRun(created.approvalId, receiveFrames, controller.signal);
    } catch (error: unknown) {
      if (error instanceof DOMException && error.name === 'AbortError') {
        setStreamNote('审查事件连接已中断。请刷新后查看审批任务，不会因此再次创建审查。');
      } else {
        setPageError(contractErrorText(error));
      }
    } finally {
      if (createdId) {
        try {
          setApproval(await fetchApproval(createdId));
        } catch (error: unknown) {
          setPageError(contractErrorText(error));
        }
      }
      runningRef.current = false;
      lock.current.release();
      setRunning(false);
      if (createdId) {
        try {
          setContract(await fetchContract(contractId));
        } catch (error: unknown) {
          setPageError(contractErrorText(error));
        }
      }
    }
  };

  const createVersion = async (fileId: string) => {
    if (!lock.current.tryAcquire()) {
      return;
    }
    setRunning(true);
    setPageError(undefined);
    try {
      const created = await createContractVersion(contractId, fileId, '提交审查');
      setVersions(await fetchContractVersions(contractId));
      setVersionId(created.versionId);
    } catch (error: unknown) {
      setPageError(contractErrorText(error));
    } finally {
      lock.current.release();
      setRunning(false);
    }
  };

  if (!token) {
    return (
      <Card title="登录">
        <Typography.Paragraph>查看合同审查前需要先登录。</Typography.Paragraph>
        <Button type="primary" onClick={() => navigate('/contracts')}>
          返回合同
        </Button>
      </Card>
    );
  }

  return (
    <Space direction="vertical" size={16} style={{ display: 'flex' }}>
      <Space>
        <Button onClick={() => navigate('/contracts')}>返回合同列表</Button>
        <Button onClick={() => void load()} disabled={loading || running}>
          刷新
        </Button>
      </Space>
      <Typography.Title level={3} style={{ margin: 0 }}>
        合同审查
      </Typography.Title>
      {pageError ? (
        <Alert data-testid="review-error" type="error" showIcon message={pageError} />
      ) : null}
      <Card loading={loading} title="合同">
        {contract ? (
          <Descriptions column={1} bordered size="small">
            <Descriptions.Item label="合同编号">{contract.contractNo}</Descriptions.Item>
            <Descriptions.Item label="标题">{contract.title}</Descriptions.Item>
            <Descriptions.Item label="合同标识">{contract.id}</Descriptions.Item>
            <Descriptions.Item label="当前状态">
              <Tag data-testid="contract-status">
                {contractStatusLabel(contract.status)}（{contract.status}）
              </Tag>
            </Descriptions.Item>
          </Descriptions>
        ) : null}
      </Card>
      <Card title="文件与版本">
        <Space direction="vertical" size={12} style={{ display: 'flex' }}>
          {(contract?.files ?? []).length === 0 ? <Typography.Text type="secondary">没有关联文件</Typography.Text> : null}
          {(contract?.files ?? []).map((file) => (
            <Space key={file.fileId} wrap>
              <span>
                {file.filename} · {file.extension} · {file.fileId}
              </span>
              {canCreateContractVersion(contract?.status ?? '') ? (
                <Button disabled={running} onClick={() => void createVersion(file.fileId)}>
                  用该文件创建版本
                </Button>
              ) : null}
            </Space>
          ))}
          <Select
            data-testid="version-select"
            placeholder="选择文件版本"
            value={versionId}
            disabled={running || versions.length === 0}
            options={versions.map((item) => ({
              value: item.versionId,
              label: `${item.versionLabel} · ${item.filename} · ${item.versionId}`,
            }))}
            onChange={(value) => {
              setVersionId(value);
              setKnowledgeStatus(undefined);
            }}
          />
          <Typography.Text data-testid="knowledge-status">
            知识入库：{knowledgeStatusLabel(knowledgeStatus)}
            {knowledgeStatus ? `（${knowledgeStatus}）` : ''}
          </Typography.Text>
          {!gate.allowed ? <Alert type="warning" showIcon message={gate.reason} /> : null}
          <Button data-testid="start-review" type="primary" disabled={!gate.allowed || running} onClick={() => void start()}>
            {running ? '正在处理' : '发起审查'}
          </Button>
        </Space>
      </Card>
      <Card title="审查过程">
        <Typography.Paragraph type="secondary">{SSE_PROGRESS_NOTE}</Typography.Paragraph>
        {streamNote ? <Alert type="warning" showIcon message={streamNote} /> : null}
        <div data-testid="sse-log">
          {events.length === 0 ? <Typography.Text type="secondary">还没有审查事件。</Typography.Text> : null}
          {events.map((item, index) => (
            <div key={`${item.event}-${index}`} data-testid={`sse-${item.event}`}>
              {item.label}（{item.event}）
            </div>
          ))}
        </div>
      </Card>
      <Card
        title="已保存的审查结果"
        extra={
          approval ? (
            <Button data-testid="open-approval" type="link" onClick={() => navigate(`/approvals/${approval.approvalId}`)}>
              打开审批详情
            </Button>
          ) : null
        }
      >
        <ReviewFacts
          review={saved}
          expected={{ contractId, fileId: approval?.fileId ?? selected?.fileId, versionId: approval?.versionId ?? selected?.versionId }}
          approvalStatus={approval?.status}
        />
      </Card>
    </Space>
  );
}
