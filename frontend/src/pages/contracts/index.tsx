import { Alert, Button, Card, Form, Input, Progress, Select, Space, Table, Tag, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { fetchPendingApprovals } from '../../api/approvals';
import { createContract, fetchContract, fetchContractFiles, fetchContracts, linkContractFile } from '../../api/contracts';
import type { ContractFileView, ContractListQuery, ContractPage, ContractView } from '../../api/contracts';
import { fetchStoredFiles, uploadStoredFile } from '../../api/files';
import type { StoredFilePage, StoredFileView } from '../../api/files';
import {
  STORAGE_STATUS_NOTE,
  ContractRegisterError,
  contractErrorText,
  contractStatusLabel,
  contractStatusOptions,
  createSubmitLock,
  formatByteSize,
  registerContractForFile,
  storedFileStatusLabel,
  validateContractDraft,
  validateSelectedFile,
  type ContractDraft,
} from '../../contracts/upload';
import { contractReviewStatusLabel, reviewWorkbenchPath } from '../../contracts/review';

const ACCEPT = '.pdf,.docx,.doc,.txt';

export default function ContractsPage() {
  const navigate = useNavigate();
  const [selected, setSelected] = useState<File>();
  const [progress, setProgress] = useState<number | null | undefined>(undefined);
  const [submitting, setSubmitting] = useState(false);
  const [uploaded, setUploaded] = useState<StoredFileView>();
  const [uploadError, setUploadError] = useState<string>();
  const [registered, setRegistered] = useState<ContractView>();
  const [registerError, setRegisterError] = useState<string>();
  const [pendingContractId, setPendingContractId] = useState<string>();
  const [files, setFiles] = useState<StoredFilePage>({ items: [], page: 0, size: 20, total: 0 });
  const [contracts, setContracts] = useState<ContractPage>({ items: [], page: 0, size: 20, total: 0 });
  const [linkedFiles, setLinkedFiles] = useState<Record<string, ContractFileView[] | 'loading' | string>>({});
  const [listError, setListError] = useState<string>();
  const [reviewStatus, setReviewStatus] = useState<'unknown' | Set<string>>('unknown');
  const [listsLoading, setListsLoading] = useState(true);
  const [contractQuery, setContractQuery] = useState<ContractListQuery>({});
  const [contractForm] = Form.useForm<ContractDraft>();
  const lock = useRef(createSubmitLock());
  const fileInput = useRef<HTMLInputElement>(null);

  const loadLists = useCallback(async () => {
    setListsLoading(true);
    const [fileResult, contractResult, approvalResult] = await Promise.allSettled([
      fetchStoredFiles(),
      fetchContracts(0, 20, contractQuery),
      fetchPendingApprovals(),
    ]);
    if (fileResult.status === 'fulfilled') {
      setFiles(fileResult.value);
    } else {
      setFiles({ items: [], page: 0, size: 20, total: 0 });
    }
    if (contractResult.status === 'fulfilled') {
      setContracts(contractResult.value);
    } else {
      setContracts({ items: [], page: 0, size: 20, total: 0 });
    }
    if (approvalResult.status === 'fulfilled') {
      setReviewStatus(new Set(approvalResult.value.map((item) => item.contractId)));
    } else {
      setReviewStatus('unknown');
    }
    const failure = [fileResult, contractResult].find((result) => result.status === 'rejected');
    setListError(failure && failure.status === 'rejected' ? contractErrorText(failure.reason) : undefined);
    setListsLoading(false);
  }, [contractQuery]);

  useEffect(() => {
    void loadLists();
  }, [loadLists]);

  const fileProblem = selected ? validateSelectedFile(selected) : undefined;

  const upload = async () => {
    if (!selected) {
      setUploadError('请选择文件');
      return;
    }
    const problem = validateSelectedFile(selected);
    if (problem) {
      setUploadError(problem);
      return;
    }
    if (!lock.current.tryAcquire()) {
      return;
    }
    setSubmitting(true);
    setUploadError(undefined);
    setProgress(null);
    try {
      const saved = await uploadStoredFile(selected, setProgress);
      contractForm.resetFields();
      setUploaded(saved);
      setRegistered(undefined);
      setPendingContractId(undefined);
      setRegisterError(undefined);
      setSelected(undefined);
      if (fileInput.current) {
        fileInput.current.value = '';
      }
      await loadLists();
    } catch (error: unknown) {
      setProgress(undefined);
      setUploadError(contractErrorText(error));
    } finally {
      lock.current.release();
      setSubmitting(false);
      setProgress(undefined);
    }
  };

  const register = async (draft: ContractDraft) => {
    if (!uploaded) {
      setRegisterError('请先上传文件');
      return;
    }
    if (!pendingContractId) {
      const problem = validateContractDraft(draft);
      if (problem) {
        setRegisterError(problem);
        return;
      }
    }
    if (!lock.current.tryAcquire()) {
      return;
    }
    setSubmitting(true);
    setRegisterError(undefined);
    try {
      const contract = await registerContractForFile({
        draft,
        fileId: uploaded.id,
        existingContractId: pendingContractId,
        create: createContract,
        link: linkContractFile,
        load: fetchContract,
      });
      contractForm.resetFields();
      setRegistered(contract);
      setPendingContractId(undefined);
      await loadLists();
    } catch (error: unknown) {
      if (error instanceof ContractRegisterError && error.retryLink && error.contractId) {
        setPendingContractId(error.contractId);
      }
      setRegisterError(contractErrorText(error));
    } finally {
      lock.current.release();
      setSubmitting(false);
    }
  };

  const startNextRegistration = () => {
    setUploaded(undefined);
    setRegistered(undefined);
    setPendingContractId(undefined);
    setRegisterError(undefined);
    setSelected(undefined);
    setUploadError(undefined);
    setProgress(undefined);
    contractForm.resetFields();
    if (fileInput.current) {
      fileInput.current.value = '';
    }
  };

  const showLinkedFiles = async (contractId: string) => {
    setLinkedFiles((current) => ({ ...current, [contractId]: 'loading' }));
    try {
      const rows = await fetchContractFiles(contractId);
      setLinkedFiles((current) => ({ ...current, [contractId]: rows }));
    } catch (error: unknown) {
      setLinkedFiles((current) => ({ ...current, [contractId]: contractErrorText(error) }));
    }
  };

  const fileColumns: ColumnsType<StoredFileView> = [
    { title: '文件名', dataIndex: 'filename', ellipsis: true },
    {
      title: '大小',
      dataIndex: 'byteSize',
      width: 110,
      render: (value: number) => formatByteSize(value),
    },
    { title: '类型', dataIndex: 'extension', width: 80 },
    {
      title: '存储状态',
      dataIndex: 'status',
      width: 120,
      render: (value: string) => <Tag>{storedFileStatusLabel(value)}</Tag>,
    },
    { title: '文件标识', dataIndex: 'id', ellipsis: true, width: 280 },
  ];

  const contractColumns: ColumnsType<ContractView> = [
    { title: '合同编号', dataIndex: 'contractNo', width: 160 },
    { title: '标题', dataIndex: 'title', ellipsis: true },
    { title: '相对方', dataIndex: 'counterpartyName', ellipsis: true, width: 160 },
    {
      title: '状态',
      dataIndex: 'status',
      width: 110,
      render: (value: string) => <Tag>{contractStatusLabel(value)}</Tag>,
    },
    { title: '合同标识', dataIndex: 'id', ellipsis: true, width: 280 },
    {
      title: '审核状态',
      key: 'reviewStatus',
      width: 120,
      render: (_value, contract) => (
        <span data-testid={`review-status-${contract.id}`}>
          {contractReviewStatusLabel(reviewStatus === 'unknown' ? 'unknown' : reviewStatus.has(contract.id) ? 'pending' : 'none')}
        </span>
      ),
    },
    {
      title: '操作',
      key: 'review',
      width: 210,
      render: (_value, contract) => (
        <Space size={0}>
          <Button type="link" data-testid={`open-detail-${contract.id}`} onClick={() => navigate(`/contracts/${contract.id}`)}>
            详情
          </Button>
          <Button
            type="link"
            data-testid={`open-review-${contract.id}`}
            onClick={() => navigate(reviewWorkbenchPath(contract.id))}
          >
            发起智能审核
          </Button>
        </Space>
      ),
    },
    {
      title: '文件',
      key: 'files',
      width: 220,
      render: (_value, contract) => {
        const linked = linkedFiles[contract.id];
        if (linked === 'loading') {
          return '正在查询';
        }
        if (Array.isArray(linked)) {
          return linked.length === 0 ? '没有关联文件' : linked.map((file) => file.filename).join('、');
        }
        if (typeof linked === 'string') {
          return (
            <Space direction="vertical" size={0}>
              <span>{linked}</span>
              <Button type="link" onClick={() => void showLinkedFiles(contract.id)} disabled={submitting}>
                重试
              </Button>
            </Space>
          );
        }
        return (
          <Button type="link" onClick={() => void showLinkedFiles(contract.id)} disabled={submitting}>
            查看文件
          </Button>
        );
      },
    },
  ];

  return (
    <Space direction="vertical" size={16} style={{ display: 'flex' }}>
      <Typography.Title level={3} style={{ margin: 0 }}>
        合同管理
      </Typography.Title>
      <Typography.Paragraph type="secondary" style={{ margin: 0 }}>
        这里管理合同、文件和版本。PDF、DOCX、DOC、TXT 均可上传，大小不超过 20 MB；PDF、DOCX、TXT 可进入知识入库和智能审查，DOC 当前仅支持存档。TXT 支持 UTF-8、UTF-8 BOM、GB18030，正文最多 100,000 字符。{STORAGE_STATUS_NOTE}
        智能审核在单独的审核页进行。
      </Typography.Paragraph>
      <Card title="上传合同文件">
        <Space direction="vertical" size={12} style={{ display: 'flex' }}>
          <input
            ref={fileInput}
            type="file"
            accept={ACCEPT}
            disabled={submitting || Boolean(pendingContractId)}
            onChange={(event) => {
              const file = event.target.files?.[0];
              setSelected(file);
              setUploadError(undefined);
            }}
          />
          {selected ? (
            <Typography.Text>
              {selected.name} · {formatByteSize(selected.size)}
            </Typography.Text>
          ) : (
            <Typography.Text type="secondary">尚未选择文件</Typography.Text>
          )}
          {fileProblem ? <Alert type="warning" showIcon message={fileProblem} /> : null}
          {uploadError ? <Alert type="error" showIcon message={uploadError} /> : null}
          {submitting && progress !== undefined ? (
            <div>
              <Typography.Text>{progress === null ? '正在上传' : `正在上传 ${progress}%`}</Typography.Text>
              <Progress percent={progress ?? 0} status="active" showInfo={progress !== null} />
            </div>
          ) : null}
          {pendingContractId ? (
            <Alert
              type="warning"
              showIcon
              message="这份文件的合同已创建，但关联尚未完成"
              description="请先重试关联文件；完成前暂不能开始下一份，避免丢失恢复信息。"
            />
          ) : null}
          <Button type="primary" onClick={() => void upload()} disabled={submitting || Boolean(pendingContractId) || !selected || Boolean(fileProblem)}>
            {submitting ? '正在处理' : '上传'}
          </Button>
          {uploaded ? (
            <Alert
              type="success"
              showIcon
              message={uploaded.status === 'ready' ? '文件已保存' : `文件状态：${uploaded.status}`}
              description={
                <Space direction="vertical" size={4}>
                  <span>文件标识：{uploaded.id}</span>
                  <span>文件名：{uploaded.filename}</span>
                  <span>大小：{formatByteSize(uploaded.byteSize)}</span>
                  <span>
                    存储状态：{storedFileStatusLabel(uploaded.status)}（{uploaded.status}）
                  </span>
                  <span>校验和：{uploaded.checksumSha256}</span>
                  <span>{STORAGE_STATUS_NOTE}</span>
                </Space>
              }
            />
          ) : null}
        </Space>
      </Card>
      {uploaded ? (
        <Card title="登记合同并关联该文件">
          <Typography.Paragraph type="secondary">
            使用刚才返回的文件标识 {uploaded.id}
            {pendingContractId ? `。合同 ${pendingContractId} 已创建，再次提交只会重试关联文件。` : '。'}
            {!registered && !pendingContractId ? '每次只登记当前这份文件；登记成功后可开始下一份。' : ''}
          </Typography.Paragraph>
          {registerError ? <Alert type="error" showIcon message={registerError} style={{ marginBottom: 16 }} /> : null}
          {registered ? (
            <Space direction="vertical" size={12} style={{ display: 'flex' }}>
              <Alert
                type="success"
                showIcon
                message="本份合同已登记并关联文件"
                description={
                  <Space direction="vertical" size={4}>
                    <span>合同标识：{registered.id}</span>
                    <span>合同编号：{registered.contractNo}</span>
                    <span>
                      状态：{contractStatusLabel(registered.status)}（{registered.status}）
                    </span>
                    <span>
                      关联文件：
                      {(registered.files ?? []).length === 0
                        ? '详情里没有文件'
                        : (registered.files ?? []).map((file) => `${file.filename}（${file.fileId}）`).join('、')}
                    </span>
                  </Space>
                }
              />
              <Button onClick={startNextRegistration} disabled={submitting}>
                开始登记下一份合同
              </Button>
            </Space>
          ) : null}
          {!registered ? <Form<ContractDraft>
            form={contractForm}
            layout="vertical"
            disabled={submitting}
            initialValues={{ currency: 'CNY' }}
            onFinish={(values) => void register(values)}
          >
            <Form.Item name="contractNo" label="合同编号" rules={[{ required: true, message: '填写合同编号' }]}>
              <Input maxLength={64} />
            </Form.Item>
            <Form.Item name="title" label="标题" rules={[{ required: true, message: '填写标题' }]}>
              <Input maxLength={200} />
            </Form.Item>
            <Form.Item name="contractType" label="合同类型" rules={[{ required: true, message: '填写合同类型' }]}>
              <Input maxLength={50} />
            </Form.Item>
            <Form.Item name="counterpartyName" label="相对方" rules={[{ required: true, message: '填写相对方' }]}>
              <Input maxLength={200} />
            </Form.Item>
            <Form.Item name="amount" label="金额" rules={[{ required: true, message: '填写金额' }]}>
              <Input placeholder="例如 1000.00" />
            </Form.Item>
            <Form.Item name="currency" label="币种" rules={[{ required: true, message: '填写币种' }]}>
              <Input maxLength={3} />
            </Form.Item>
            <Button type="primary" htmlType="submit" disabled={submitting}>
              {submitting ? '正在提交' : pendingContractId ? '重试关联文件' : '登记并关联'}
            </Button>
          </Form> : null}
        </Card>
      ) : null}
      {listError ? <Alert type="error" showIcon message={listError} /> : null}
      <Card title="文件">
        <Typography.Paragraph type="secondary">
          来自 GET /api/v1/files。共 {files.total} 条，本页 {files.items.length} 条。
        </Typography.Paragraph>
        <Table
          rowKey="id"
          columns={fileColumns}
          dataSource={files.items}
          loading={listsLoading}
          pagination={false}
          locale={{ emptyText: listError ? '列表没有加载成功' : '没有文件' }}
        />
      </Card>
      <Card title="合同">
        <Typography.Paragraph type="secondary">
          来自 GET /api/v1/contracts。共 {contracts.total} 条，本页 {contracts.items.length} 条。合同列表本身不带回文件，点“查看文件”才会请求该合同的文件接口。审核状态只反映已经查到的待审批任务。发起智能审核会带上合同标识。
        </Typography.Paragraph>
        <Form
          layout="inline"
          style={{ marginBottom: 16, rowGap: 12 }}
          onFinish={(values: { contractNo?: string; contractName?: string; status?: string }) => {
            setContractQuery({
              contractNo: values.contractNo,
              contractName: values.contractName,
              status: values.status,
            });
          }}
        >
          <Form.Item name="contractNo" label="合同编号">
            <Input allowClear maxLength={64} />
          </Form.Item>
          <Form.Item name="contractName" label="名称">
            <Input allowClear maxLength={200} />
          </Form.Item>
          <Form.Item name="status" label="状态">
            <Select allowClear placeholder="全部" style={{ width: 140 }} options={contractStatusOptions()} />
          </Form.Item>
          <Button htmlType="submit" disabled={listsLoading || submitting}>
            查询
          </Button>
        </Form>
        <Table
          rowKey="id"
          columns={contractColumns}
          dataSource={contracts.items}
          loading={listsLoading}
          pagination={false}
          scroll={{ x: 1320 }}
          locale={{ emptyText: listError ? '列表没有加载成功' : '没有合同' }}
        />
      </Card>
      <Button onClick={() => void loadLists()} disabled={listsLoading || submitting}>
        刷新
      </Button>
    </Space>
  );
}
