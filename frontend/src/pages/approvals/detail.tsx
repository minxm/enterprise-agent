import { Alert, Button, Card, Descriptions, Input, Modal, Space, Typography } from 'antd';
import { useCallback, useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { approveApproval, fetchApproval, rejectApproval } from '../../api/approvals';
import { fetchContract, type ContractView } from '../../api/contracts';
import type { SseFrame } from '../../api/sse';
import { streamApprovalResume, streamApprovalRun } from '../../api/reviews';
import {
  approvalErrorText,
  approvalStatusLabel,
  canDecide,
  createSubmitLock,
  formatApprovalTime,
  rejectReasonError,
  storedReview,
  submitDecision,
  type ApprovalView,
} from '../../approval/catalog';
import ReviewFacts from '../../contracts/ReviewFacts';
import { contractStatusLabel } from '../../contracts/upload';
import { SSE_PROGRESS_NOTE, reviewEventLabel } from '../../contracts/review';

const lock = createSubmitLock();

export default function ApprovalDetailPage() {
  const navigate = useNavigate();
  const params = useParams();
  const approvalId = params.approvalId ?? '';
  const [task, setTask] = useState<ApprovalView>();
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [reason, setReason] = useState('');
  const [reasonError, setReasonError] = useState<string>();
  const [feedback, setFeedback] = useState<string>();
  const [feedbackType, setFeedbackType] = useState<'success' | 'error'>('success');
  const [contract, setContract] = useState<ContractView>();
  const [events, setEvents] = useState<{ event: string; label: string }[]>([]);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setTask(await fetchApproval(approvalId));
      setFeedback(undefined);
    } catch (error: unknown) {
      setTask(undefined);
      setFeedbackType('error');
      setFeedback(approvalErrorText(error));
    } finally {
      setLoading(false);
    }
  }, [approvalId]);

  useEffect(() => {
    if (!approvalId) {
      setLoading(false);
      return;
    }
    void load();
  }, [approvalId, load]);

  useEffect(() => {
    if (!task?.contractId) {
      setContract(undefined);
      return;
    }
    let cancelled = false;
    void fetchContract(task.contractId)
      .then((value) => {
        if (!cancelled) {
          setContract(value);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setContract(undefined);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [task?.contractId, task?.status]);

  const showResume = async (id: string) => {
    const controller = new AbortController();
    try {
      await streamApprovalResume(id, (frame: SseFrame) => {
        setEvents((current) => [...current, { event: frame.event, label: reviewEventLabel(frame.event) }]);
      }, controller.signal);
    } catch (error: unknown) {
      setFeedbackType('error');
      setFeedback(approvalErrorText(error));
    }
    try {
      setTask(await fetchApproval(id));
    } catch (error: unknown) {
      setFeedbackType('error');
      setFeedback(approvalErrorText(error));
    }
  };

  const retryReviewResult = async () => {
    if (!task || task.status !== 'pending' || storedReview(task.reviewResult) || !lock.tryAcquire()) {
      return;
    }
    setSubmitting(true);
    setFeedback(undefined);
    setEvents([]);
    const controller = new AbortController();
    try {
      await streamApprovalRun(task.approvalId, (frame: SseFrame) => {
        setEvents((current) => [...current, { event: frame.event, label: reviewEventLabel(frame.event) }]);
      }, controller.signal);
      setTask(await fetchApproval(task.approvalId));
      setFeedbackType('success');
      setFeedback('审查结果已重新获取。');
    } catch (error: unknown) {
      setFeedbackType('error');
      setFeedback(approvalErrorText(error));
      try {
        setTask(await fetchApproval(task.approvalId));
      } catch (reloadError: unknown) {
        setFeedback(approvalErrorText(reloadError));
      }
    } finally {
      lock.release();
      setSubmitting(false);
    }
  };

  const applyResult = async (action: () => Promise<ApprovalView>) => {
    if (!task) {
      return;
    }
    let started = false;
    const result = await submitDecision({
      lock,
      currentId: task.approvalId,
      action,
      reload: fetchApproval,
      onStart: () => {
        started = true;
        setSubmitting(true);
      },
    });
    if (!started) {
      return;
    }
    if (result.task) {
      setTask(result.task);
    }
    setFeedbackType(result.tone === 'success' ? 'success' : 'error');
    setFeedback(result.feedback);
    if (result.tone === 'success' && result.task) {
      await showResume(result.task.approvalId);
    }
    setSubmitting(false);
  };

  const confirmApprove = () => {
    if (!task || submitting) {
      return;
    }
    Modal.confirm({
      title: '批准这个审批任务？',
      content: '确认后由服务端处理。页面会用随后查询到的状态更新，不会在本地改成已批准。',
      okText: '批准',
      cancelText: '取消',
      onOk: () => applyResult(() => approveApproval(task)),
    });
  };

  const submitReject = () => {
    if (!task) {
      return;
    }
    const error = rejectReasonError(reason);
    if (error) {
      setReasonError(error);
      return;
    }
    setReasonError(undefined);
    void applyResult(() => rejectApproval(task, reason));
  };

  return (
    <Space direction="vertical" size={16} style={{ display: 'flex' }}>
      <Space>
        <Button onClick={() => navigate('/approvals')}>返回列表</Button>
        <Button onClick={() => void load()} disabled={loading || submitting}>
          刷新
        </Button>
      </Space>
      <Typography.Title level={3} style={{ margin: 0 }}>
        审批详情
      </Typography.Title>
      {feedback ? <Alert type={feedbackType} showIcon message={feedback} /> : null}
      <Card loading={loading}>
        {task ? (
          <Space direction="vertical" size={16} style={{ display: 'flex' }}>
            <Descriptions column={1} bordered size="small">
              <Descriptions.Item label="审批任务">{task.approvalId}</Descriptions.Item>
              <Descriptions.Item label="合同">{task.contractId}</Descriptions.Item>
              <Descriptions.Item label="会话">{task.conversationId || '—'}</Descriptions.Item>
              <Descriptions.Item label="文件">{task.fileId || '—'}</Descriptions.Item>
              <Descriptions.Item label="文件版本">{task.versionId || '—'}</Descriptions.Item>
              <Descriptions.Item label="状态">
                <span data-testid="approval-status">{approvalStatusLabel(task.status)}</span>
              </Descriptions.Item>
              <Descriptions.Item label="决定">
                {task.decision ? approvalStatusLabel(task.decision) : '—'}
              </Descriptions.Item>
              <Descriptions.Item label="原因">{task.reason || '—'}</Descriptions.Item>
              <Descriptions.Item label="提交人">{task.requestedBy}</Descriptions.Item>
              <Descriptions.Item label="处理人">{task.decidedBy || '—'}</Descriptions.Item>
              <Descriptions.Item label="版本">{task.version}</Descriptions.Item>
              <Descriptions.Item label="创建时间">{formatApprovalTime(task.createdAt)}</Descriptions.Item>
              <Descriptions.Item label="处理时间">{formatApprovalTime(task.decidedAt)}</Descriptions.Item>
            </Descriptions>
            {contract ? (
              <Descriptions column={1} bordered size="small" title="合同">
                <Descriptions.Item label="合同编号">{contract.contractNo}</Descriptions.Item>
                <Descriptions.Item label="标题">{contract.title}</Descriptions.Item>
                <Descriptions.Item label="合同状态">
                  {contractStatusLabel(contract.status)}（{contract.status}）
                </Descriptions.Item>
              </Descriptions>
            ) : null}
            <ReviewFacts
              review={storedReview(task.reviewResult)}
              expected={{ contractId: task.contractId, fileId: task.fileId ?? undefined, versionId: task.versionId ?? undefined }}
              approvalStatus={task.status}
            />
            {task.status === 'pending' && task.fileId && !storedReview(task.reviewResult) ? (
              <Button data-testid="retry-review-result" disabled={submitting} onClick={() => void retryReviewResult()}>
                重新获取审查结果
              </Button>
            ) : null}
            <div data-testid="resume-events">
              <Typography.Paragraph type="secondary">{SSE_PROGRESS_NOTE}</Typography.Paragraph>
              {events.length === 0 ? <Typography.Text type="secondary">还没有恢复事件。</Typography.Text> : null}
              {events.map((item, index) => (
                <div key={`${item.event}-${index}`} data-testid={`sse-${item.event}`}>
                  {item.label}（{item.event}）
                </div>
              ))}
            </div>
            {canDecide(task) ? (
              <Space direction="vertical" style={{ display: 'flex' }}>
                <Button data-testid="approve-button" type="primary" disabled={submitting} onClick={confirmApprove}>
                  批准
                </Button>
                <Input.TextArea
                  value={reason}
                  rows={3}
                  maxLength={1000}
                  placeholder="驳回原因"
                  disabled={submitting}
                  status={reasonError ? 'error' : undefined}
                  onChange={(event) => {
                    setReason(event.target.value);
                    setReasonError(undefined);
                  }}
                />
                {reasonError ? <Typography.Text type="danger">{reasonError}</Typography.Text> : null}
                <Button danger disabled={submitting} onClick={submitReject}>
                  驳回
                </Button>
              </Space>
            ) : (
              <Alert type="info" showIcon message="这个任务已经处理，不能再次批准或驳回。" />
            )}
          </Space>
        ) : (
          !loading && <Typography.Text type="secondary">没有可显示的审批任务</Typography.Text>
        )}
      </Card>
    </Space>
  );
}
