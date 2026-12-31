import { Alert, Button, Form, Input, Space, Table, Typography, Upload } from 'antd';
import { useEffect, useState } from 'react';
import {
  createPolicy,
  disablePolicy,
  downloadPolicy,
  listPolicies,
  type PolicyItem,
} from '../../api/policies';
import { RequestError } from '../../api/request';

const STATUS_LABELS: Record<string, string> = {
  active: '启用',
  disabled: '停用',
};

export function policyStatusLabel(status: string): string {
  return STATUS_LABELS[status] ?? status;
}

export function PoliciesScreen({
  allowed,
  items,
  error,
  onCreate,
  onDisable,
  onDownload,
}: {
  allowed: boolean;
  items: PolicyItem[];
  error?: string;
  onCreate: (values: { title: string; file: File }) => void;
  onDisable: (id: string) => void;
  onDownload: (item: PolicyItem) => void;
}) {
  const [form] = Form.useForm<{ title: string }>();
  const [file, setFile] = useState<File>();
  const [uploadKey, setUploadKey] = useState(0);

  if (!allowed) {
    return <Alert type="error" showIcon message="无权管理条款库" />;
  }
  return (
    <Space direction="vertical" size={16} style={{ display: 'flex' }}>
      <Typography.Title level={4} style={{ margin: 0 }}>条款库</Typography.Title>
      <Typography.Paragraph type="secondary" style={{ margin: 0 }}>
        维护本租户审核所依据的制度与范本。停用后保留记录，不物理删除。
      </Typography.Paragraph>
      {error ? <Alert type="error" showIcon message={error} /> : null}
      <Form
        form={form}
        layout="inline"
        onFinish={(values) => {
          if (!file) {
            return;
          }
          onCreate({ title: values.title, file });
          form.resetFields();
          setFile(undefined);
          setUploadKey((value) => value + 1);
        }}
      >
        <Form.Item name="title" rules={[{ required: true, message: '请填写条款标题' }]}>
          <Input placeholder="条款标题" maxLength={200} />
        </Form.Item>
        <Form.Item>
          <Upload
            key={uploadKey}
            accept=".pdf,.docx,.doc,.txt"
            maxCount={1}
            beforeUpload={(selected) => {
              setFile(selected);
              return false;
            }}
            onRemove={() => {
              setFile(undefined);
            }}
          >
            <Button>选择文件</Button>
          </Upload>
        </Form.Item>
        <Form.Item>
          <Button type="primary" htmlType="submit" disabled={!file}>保存条款</Button>
        </Form.Item>
      </Form>
      <Table<PolicyItem>
        rowKey="id"
        pagination={false}
        dataSource={items}
        columns={[
          { title: '标题', dataIndex: 'title' },
          { title: '文件', dataIndex: 'filename' },
          { title: '状态', dataIndex: 'status', render: (value: string) => policyStatusLabel(value) },
          {
            title: '操作',
            render: (_value, row) => (
              <Space>
                <Button onClick={() => onDownload(row)}>下载</Button>
                {row.status === 'active' ? (
                  <Button danger onClick={() => onDisable(row.id)}>停用</Button>
                ) : null}
              </Space>
            ),
          },
        ]}
      />
    </Space>
  );
}

export default function PoliciesPage() {
  const [access, setAccess] = useState<'loading' | 'ready' | 'forbidden'>('loading');
  const [items, setItems] = useState<PolicyItem[]>([]);
  const [error, setError] = useState<string>();

  const load = async () => {
    const rows = await listPolicies();
    setItems(rows);
    setAccess('ready');
  };

  useEffect(() => {
    void load().catch((cause: unknown) => {
      if (cause instanceof RequestError && cause.status === 403) {
        setAccess('forbidden');
        return;
      }
      setError(cause instanceof Error ? cause.message : '条款列表加载失败');
      setAccess('ready');
    });
  }, []);

  if (access === 'loading') {
    return <Alert type="info" showIcon message="正在加载条款库" />;
  }

  return (
    <PoliciesScreen
      allowed={access === 'ready'}
      items={items}
      error={error}
      onCreate={({ title, file }) => {
        setError(undefined);
        void createPolicy(title, file).then(load).catch((cause: unknown) => {
          setError(cause instanceof Error ? cause.message : '条款保存失败');
        });
      }}
      onDisable={(id) => {
        setError(undefined);
        void disablePolicy(id).then(load).catch((cause: unknown) => {
          setError(cause instanceof Error ? cause.message : '停用失败');
        });
      }}
      onDownload={(item) => {
        setError(undefined);
        void downloadPolicy(item.id, item.filename).catch((cause: unknown) => {
          setError(cause instanceof Error ? cause.message : '下载失败');
        });
      }}
    />
  );
}
