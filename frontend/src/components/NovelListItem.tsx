import type { Document, ModelProfile } from '../types';
import CoverImage from './CoverImage';
import { formatDate, formatFileSize, getDisplayTitle } from '../utils/format';

/** #64：处理状态 → 中文标签与徽标样式（排队中/处理中/就绪/失败）。 */
const STATUS_LABELS: Record<Document['status'], string> = {
  pending: '排队中',
  processing: '处理中',
  ready: '就绪',
  failed: '失败',
};

/** 列表行封面缩略图：有封面显示 img，无封面显示默认封面图（#53）。 */
function CoverThumb({ doc }: { doc: Document }) {
  return (
    <CoverImage
      path={doc.cover_image_path}
      imgClassName="doc-item-cover"
      defaultClassName="doc-item-cover"
      alt={`${getDisplayTitle(doc)} 封面`}
    />
  );
}

/** #64：处理状态徽标；processing 附进度百分比（进度条另在行内展示）。 */
function StatusBadge({ doc }: { doc: Document }) {
  const percent = doc.status === 'processing' ? ` ${doc.progress ?? 0}%` : '';
  return (
    <span
      className={`doc-status doc-status-${doc.status}`}
      data-testid="doc-status-badge"
    >
      {STATUS_LABELS[doc.status] ?? doc.status}
      {percent}
    </span>
  );
}

/** 当前词嵌入配置是否存在，以及对应的历史配置提示。 */
function EmbeddingBadge({ doc, profileMissing }: { doc: Document; profileMissing: boolean }) {
  return (
    <span
      className={`doc-embedding-badge${profileMissing ? ' doc-embedding-badge-missing' : ''}`}
      data-testid="doc-embedding-model"
    >
      词嵌入 · {doc.embedding_model || '系统默认'}
      {profileMissing ? '（配置已删除）' : ''}
    </span>
  );
}

interface NovelItemActionsProps {
  doc: Document;
  deletingId: number | null;
  onEdit: (doc: Document) => void;
  onOpenRebuild: (doc: Document) => void;
  onDelete: (id: number) => void;
}

/** 小说行的重建、编辑与删除操作。 */
function NovelItemActions({
  doc,
  deletingId,
  onEdit,
  onOpenRebuild,
  onDelete,
}: NovelItemActionsProps) {
  return (
    <div className="doc-item-actions">
      {doc.status !== 'processing' && (
        <button
          className="pagination-btn"
          data-testid="novel-reindex-btn"
          onClick={() => onOpenRebuild(doc)}
        >
          重建索引
        </button>
      )}
      <button
        className="pagination-btn"
        data-testid="novel-edit-btn"
        onClick={() => onEdit(doc)}
      >
        编辑
      </button>
      <button
        className="pagination-btn"
        style={{ color: '#f44336', borderColor: '#f44336' }}
        disabled={deletingId === doc.id}
        onClick={() => onDelete(doc.id)}
      >
        {deletingId === doc.id ? '删除中...' : '删除'}
      </button>
    </div>
  );
}

interface NovelListItemProps extends NovelItemActionsProps {
  availableProfiles: ModelProfile[];
}

/** 单本小说的封面、元信息、索引进度与操作。 */
export default function NovelListItem(props: NovelListItemProps) {
  const { doc, availableProfiles } = props;
  const profileMissing =
    !!doc.embedding_profile_id &&
    !availableProfiles.some((profile) => profile.id === doc.embedding_profile_id);
  return (
    <div className="doc-item" data-testid="novel-list-item">
      <CoverThumb doc={doc} />
      <div className="doc-item-info">
        <div className="doc-item-name">
          {getDisplayTitle(doc)}
          <StatusBadge doc={doc} />
          <EmbeddingBadge doc={doc} profileMissing={profileMissing} />
        </div>
        <div className="doc-item-meta">
          <span>{formatFileSize(doc.size)}</span>
          <span>{formatDate(doc.created_at)}</span>
          <span>.{doc.file_type.toUpperCase()}</span>
        </div>
        {doc.status === 'processing' && (
          <div className="doc-item-progress" data-testid="doc-progress-bar">
            <div className="doc-progress-track">
              <div
                className="doc-progress-fill"
                data-testid="doc-progress-fill"
                style={{ width: `${doc.progress ?? 0}%` }}
              />
            </div>
            <span className="doc-progress-percent">{doc.progress ?? 0}%</span>
          </div>
        )}
        {doc.status === 'failed' && doc.error_message && (
          <div className="doc-item-error" data-testid="doc-error-message">
            {doc.error_message}
          </div>
        )}
      </div>
      <NovelItemActions {...props} />
    </div>
  );
}
