import { Alert, Button, Card, Descriptions, Select, Skeleton, Space, Tag, Typography } from 'antd';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { fetchApproval, fetchPendingApprovals } from '../../api/approvals';
import {
  fetchContract,
  fetchContractVersions,
  fetchContracts,
  fetchKnowledgeStatus,
  type ContractPage,
  type ContractVersionView,
  type ContractView,
} from '../../api/contracts';
import type { SseFrame } from '../../api/sse';
import { startContractReview, streamApprovalRun } from '../../api/reviews';
import { canDecide, storedReview, type ApprovalView } from '../../approval/catalog';
import type { ReviewMode } from '../../approval/collaboration';
import ReviewFacts from '../../contracts/ReviewFacts';
import { contractErrorText, contractStatusLabel, createSubmitLock } from '../../contracts/upload';
import { contractDetailPath } from '../../contracts/knowledge';
import {
  SSE_PROGRESS_NOTE,
  canStartReview,
  knowledgeStatusLabel,
  preferredVersionId,
  reviewEventLabel,
  reviewOutcomeLabel,
  supportsKnowledge,
} from '../../contracts/review';

interface ShownEvent {
  event: string;
  label: string;
}

export default function ReviewsPage() {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const contractId = searchParams.get('contractId') ?? '';
  const requestedVersion = searchParams.get('versionId') ?? '';
  const approvalId = searchParams.get('approvalId') ?? '';
  const [contracts, setContracts] = useState<ContractPage>({ items: [], page: 0, size: 100, total: 0 });
  const [contractsLoading, setContractsLoading] = useState(true);
  const [contract, setContract] = useState<ContractView>();
  const [versions, setVersions] = useState<ContractVersionView[]>([]);
  const [versionId, setVersionId] = useState<string | undefined>(requestedVersion || undefined);
  const [knowledgeStatus, setKnowledgeStatus] = useState<string>();
  const [knowledgeError, setKnowledgeError] = useState<string>();
  const [approval, setApproval] = useState<ApprovalView>();
  const [events, setEvents] = useState<ShownEvent[]>([]);
  const [loading, setLoading] = useState(false);
  const [running, setRunning] = useState(false);
  const [runningMulti, setRunningMulti] = useState(false);
  const [pageError, setPageError] = useState<string>();
  const [listError, setListError] = useState<string>();
  const [streamNote, setStreamNote] = useState<string>();
  const lock = useRef(createSubmitLock());
  const runningRef = useRef(false);
  const detailRef = useRef<HTMLDivElement>(null);
  const detailHeightRef = useRef(360);

  useEffect(() => {
    let cancelled = false;
    void fetchContracts(0, 100)
      .then((page) => {
        if (!cancelled) {
          setContracts(page);
          setListError(undefined);
        }
      })
      .catch((error: unknown) => {
        if (!cancelled) {
          setContracts({ items: [], page: 0, size: 100, total: 0 });
          setListError(contractErrorText(error));
        }
      })
      .finally(() => {
        if (!cancelled) {
          setContractsLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const load = useCallback(async () => {
    if (!contractId || runningRef.current) {
      setContract(undefined);
      setVersions([]);
      setApproval(undefined);
      return;
    }
    if (detailRef.current && detailRef.current.offsetHeight > 0) {
      detailHeightRef.current = Math.max(detailRef.current.offsetHeight, 360);
    }
    setLoading(true);
    setPageError(undefined);
    setContract(undefined);
    setVersions([]);
    try {
      const [loadedContract, loadedVersions] = await Promise.all([
        fetchContract(contractId),
        fetchContractVersions(contractId),
      ]);
      let task: ApprovalView | undefined;
      if (approvalId) {
        task = await fetchApproval(approvalId);
      } else {
        try {
          task = (await fetchPendingApprovals()).find((item) => item.contractId === contractId);
        } catch {
          task = undefined;
        }
      }
      const preferred = preferredVersionId(loadedVersions, requestedVersion || task?.versionId || undefined);
      setContract(loadedContract);
      setVersions(loadedVersions);
      setApproval(task);
      setVersionId(preferred);
      const next = new URLSearchParams(searchParams);
      let changed = false;
      if (preferred && next.get('versionId') !== preferred) {
        next.set('versionId', preferred);
        changed = true;
      }
      if (task && next.get('approvalId') !== task.approvalId) {
        next.set('approvalId', task.approvalId);
        changed = true;
      }
      if (changed) {
        setSearchParams(next, { replace: true });
      }
    } catch (error: unknown) {
      setPageError(contractErrorText(error));
    } finally {
      setLoading(false);
    }
  }, [approvalId, contractId, requestedVersion, searchParams, setSearchParams]);

  useEffect(() => {
    void load();
  }, [load]);

  const selected = versions.find((item) => item.versionId === versionId);
  const current = versions.find((item) => item.current);

  useEffect(() => {
    if (!contractId || !selected || !supportsKnowledge(selected.extension)) {
      setKnowledgeStatus(undefined);
      setKnowledgeError(undefined);
      return;
    }
    let cancelled = false;
    void fetchKnowledgeStatus(contractId, selected.fileId)
      .then((status) => {
        if (!cancelled) {
          setKnowledgeStatus(status.knowledgeStatus);
          setKnowledgeError(status.error ?? undefined);
        }
      })
      .catch((error: unknown) => {
        if (!cancelled) {
          setKnowledgeStatus(undefined);
          setKnowledgeError(undefined);
          setPageError(contractErrorText(error));
        }
      });
    return () => {
      cancelled = true;
    };
  }, [contractId, selected?.extension, selected?.fileId]);

  const gate = canStartReview({
    contractStatus: contract?.status ?? '',
    knowledgeStatus,
    hasPendingApproval: approval?.status === 'pending',
    extension: selected?.extension,
  });
  const saved = storedReview(approval?.reviewResult);
  const outcome = reviewOutcomeLabel(
    events.map((item) => item.event),
    saved?.method,
  );

  const receiveFrames = (frame: SseFrame) => {
    setEvents((currentEvents) => [...currentEvents, { event: frame.event, label: reviewEventLabel(frame.event) }]);
  };

  const chooseContract = (value: string) => {
    setSearchParams(new URLSearchParams({ contractId: value }), { replace: true });
    setVersionId(undefined);
    setApproval(undefined);
    setEvents([]);
    setKnowledgeStatus(undefined);
    setStreamNote(undefined);
  };

  const chooseVersion = (value: string) => {
    const next = new URLSearchParams(searchParams);
    next.set('versionId', value);
    setSearchParams(next, { replace: true });
    setVersionId(value);
    setKnowledgeStatus(undefined);
  };

  const start = async (mode?: ReviewMode) => {
    if (!selected || !gate.allowed || !lock.current.tryAcquire()) {
      return;
    }
    runningRef.current = true;
    setRunning(true);
    setRunningMulti(mode === 'multi_agent');
    setPageError(undefined);
    setStreamNote(undefined);
    setEvents([]);
    const controller = new AbortController();
    let createdId = '';
    try {
      const created = await startContractReview(contractId, selected.versionId, mode);
      createdId = created.approvalId;
      setApproval(created);
      const next = new URLSearchParams(searchParams);
      next.set('approvalId', created.approvalId);
      next.set('versionId', selected.versionId);
      setSearchParams(next, { replace: true });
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

  const contractOptions = contracts.items.map((item) => ({
    value: item.id,
    label: `${item.contractNo} · ${item.title}`,
  }));
  if (contract && !contractOptions.some((item) => item.value === contract.id)) {
    contractOptions.unshift({ value: contract.id, label: `${contract.contractNo} · ${contract.title}` });
  }

  return (
    <Space direction="vertical" size={16} style={{ display: 'flex' }}>
      <Typography.Title level={3} style={{ margin: 0 }} data-testid="reviews-title">
        智能审核
      </Typography.Title>
      <Typography.Paragraph type="secondary" style={{ margin: 0 }}>
        选择当前身份可以访问的合同和版本，发起已有的合同审核流程。合同范围由登录身份决定，页面不提交租户标识。
      </Typography.Paragraph>
      {listError ? <Alert type="error" showIcon message={listError} /> : null}
      {pageError ? <Alert data-testid="review-error" type="error" showIcon message={pageError} /> : null}
      {!contractsLoading && !listError && contracts.total === 0 ? (
        <Alert type="info" showIcon message="当前没有可审核的合同。" />
      ) : null}
      {!contractsLoading && contracts.total > contracts.items.length ? (
        <Alert type="info" showIcon message={`当前可选 ${contracts.items.length} 份合同，共 ${contracts.total} 份。请从合同管理查询后进入对应合同。`} />
      ) : null}
      <Card
        title="审核对象"
        loading={contractsLoading}
        data-testid="review-selection"
        data-contract-id={contractId}
        data-version-id={versionId ?? ''}
      >
        <Space direction="vertical" size={12} style={{ display: 'flex' }}>
          {!contractId ? <Alert type="info" showIcon message="请选择合同后再发起审核。" /> : null}
          <Select
            data-testid="contract-select"
            showSearch
            optionFilterProp="label"
            placeholder="选择合同"
            value={contractId || undefined}
            disabled={running}
            options={contractOptions}
            onChange={chooseContract}
            popupMatchSelectWidth={false}
            className="review-select"
            classNames={{ popup: { root: 'review-select-popup' } }}
          />
          <div
            ref={detailRef}
            className={contractId || loading ? 'review-detail-slot' : undefined}
            style={loading ? { height: detailHeightRef.current } : undefined}
          >
            {loading ? (
              <div className="review-detail-loading" data-testid="review-detail-loading">
                <Skeleton active title={false} paragraph={{ rows: 6 }} />
              </div>
            ) : (
              <Space direction="vertical" size={12} style={{ display: 'flex' }}>
                {contract ? (
                  <Descriptions column={1} bordered size="small">
                    <Descriptions.Item label="合同编号">{contract.contractNo}</Descriptions.Item>
                    <Descriptions.Item label="名称">{contract.title}</Descriptions.Item>
                    <Descriptions.Item label="合同标识">{contract.id}</Descriptions.Item>
                    <Descriptions.Item label="合同状态">
                      <Tag>
                        {contractStatusLabel(contract.status)}（{contract.status}）
                      </Tag>
                    </Descriptions.Item>
                    <Descriptions.Item label="当前版本">
                      {current ? `${current.versionLabel} · ${current.filename} · ${current.versionId}` : '还没有当前版本'}
                    </Descriptions.Item>
                  </Descriptions>
                ) : null}
                <Select
                  data-testid="version-select"
                  placeholder="选择文件版本"
                  value={versionId}
                  disabled={running || versions.length === 0}
                  options={versions.map((item) => ({
                    value: item.versionId,
                    label: `${item.current ? '当前版本 · ' : ''}${item.versionLabel} · ${item.filename} · ${item.versionId}`,
                  }))}
                  onChange={chooseVersion}
                  popupMatchSelectWidth={false}
                  className="review-select"
                  classNames={{ popup: { root: 'review-select-popup' } }}
                />
                {contract && versions.length === 0 ? (
                  <Alert type="warning" showIcon message="该合同还没有可审核的文件版本，请先在合同管理中创建版本。" />
                ) : null}
                <Typography.Text data-testid="knowledge-status">
                  知识入库：{knowledgeStatusLabel(knowledgeStatus)}
                  {knowledgeStatus ? `（${knowledgeStatus}）` : ''}
                </Typography.Text>
                {knowledgeError ? <Alert type="error" showIcon message={knowledgeError} /> : null}
                {contract && versions.length > 0 && !gate.allowed ? (
                  <Alert
                    type="warning"
                    showIcon
                    message={gate.reason}
                    action={
                      gate.reason === '知识入库尚未完成' ? (
                        <Button size="small" onClick={() => navigate(contractDetailPath(contract.id))}>
                          前往合同详情入库
                        </Button>
                      ) : null
                    }
                  />
                ) : null}
                <Space wrap>
                  <Button data-testid="start-review" type="primary" disabled={!gate.allowed || running} onClick={() => void start()}>
                    {running && !runningMulti ? '正在处理' : '发起审查'}
                  </Button>
                  <Button
                    data-testid="start-multi-agent-review"
                    disabled={!gate.allowed || running}
                    onClick={() => void start('multi_agent')}
                  >
                    {running && runningMulti ? '协同审查中' : '多 Agent 协同审查'}
                  </Button>
                  {contract ? (
                    <Button onClick={() => navigate(contractDetailPath(contract.id))} disabled={running}>
                      返回合同详情
                    </Button>
                  ) : null}
                </Space>
                {gate.allowed || (running && runningMulti) ? (
                  <Typography.Text type="secondary">
                    多 Agent 协同审查由协调 Agent 调度条款分析、风险识别和合规检查，通常需要更长时间（最长约 2 分钟），结果同样进入人工审批。
                  </Typography.Text>
                ) : null}
              </Space>
            )}
          </div>
        </Space>
      </Card>
      <Card title="审核进度">
        <Typography.Paragraph type="secondary">{SSE_PROGRESS_NOTE}</Typography.Paragraph>
        <Typography.Text data-testid="review-outcome">{outcome}</Typography.Text>
        {outcome.startsWith('审查失败') ? (
          <Alert type="error" showIcon message="审查失败。失败状态不会显示为审核成功。" style={{ marginTop: 12 }} />
        ) : null}
        {streamNote ? <Alert type="warning" showIcon message={streamNote} style={{ marginTop: 12 }} /> : null}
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
        title="审核结果"
        extra={
          approval && canDecide(approval) ? (
            <Button data-testid="open-approval" type="link" onClick={() => navigate(`/approvals/${approval.approvalId}`)}>
              进入审批中心
            </Button>
          ) : approval ? (
            <Button data-testid="open-approval" type="link" onClick={() => navigate(`/approvals/${approval.approvalId}`)}>
              查看审批任务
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
      <Card title="当前审核记录">
        <Typography.Paragraph type="secondary">
          现有接口没有审核历史列表。这里只显示已经取到的审批任务，不补充模拟记录。
        </Typography.Paragraph>
        {approval ? (
          <Descriptions column={1} bordered size="small">
            <Descriptions.Item label="审批任务">{approval.approvalId}</Descriptions.Item>
            <Descriptions.Item label="状态">{approval.status}</Descriptions.Item>
            <Descriptions.Item label="合同">{approval.contractId}</Descriptions.Item>
            <Descriptions.Item label="版本">{approval.versionId || '—'}</Descriptions.Item>
          </Descriptions>
        ) : (
          <Typography.Text type="secondary">还没有审核记录。</Typography.Text>
        )}
      </Card>
    </Space>
  );
}
