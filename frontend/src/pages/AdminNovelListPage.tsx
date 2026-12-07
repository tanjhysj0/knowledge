/**
 * /admin 小说列表页：分页列表 + 「新建小说」入口。
 *
 * 编辑跳转独立编辑页 /admin/novels/:id（与新建共用同一页面组件），
 * 新建跳转 /admin/novels/new。上传/删除等管理能力保留在本页。
 */
import { useState, useEffect, useCallback } from 'react';
import { useNavigate } from 'react-router-dom';
import { documentApi, embeddingProfilesApi } from '../services/api';
import type { Document, ModelProfile } from '../types';
import CoverImage from '../components/CoverImage';
import { formatDate, formatFileSize, getDisplayTitle } from '../utils/format';

const PAGE_SIZE = 10;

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

/** 小说分页列表：封面缩略图 | 小说名 | 大小 | 上传时间 | 编辑/删除。 */
// eslint-disable-next-line max-lines-per-function -- 列表 + 重建索引弹窗集中于此，弹窗抽组件见后续任务
function NovelList({ onEdit }: { onEdit: (doc: Document) => void }) {
  const [documents, setDocuments] = useState<Document[]>([]);
  const [total, setTotal] = useState(0);
  const [totalPages, setTotalPages] = useState(0);
  const [currentPage, setCurrentPage] = useState(1);
  const [deletingId, setDeletingId] = useState<number | null>(null);
  // 重建索引弹窗：目标小说、可选词嵌入配置与提交状态。
  const [rebuildTarget, setRebuildTarget] = useState<Document | null>(null);
  // 当前仍存在的词嵌入配置：列表中仅这些可作为重建目标。
  const [availableProfiles, setAvailableProfiles] = useState<ModelProfile[]>([]);
  const [rebuildProfileId, setRebuildProfileId] = useState('');
  // 原配置已删除时的提示（仍展示历史模型名，但不能再选它重建）。
  const [rebuildHint, setRebuildHint] = useState<string | null>(null);
  const [rebuildError, setRebuildError] = useState<string | null>(null);
  const [rebuilding, setRebuilding] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const fetchDocuments = useCallback(async (page: number) => {
    try {
      setError(null);
      // #63：管理端需要全量视图（含 pending/processing/failed）。
      const response = await documentApi.list(page, PAGE_SIZE, true);
      setDocuments(response.items);
      setTotal(response.total);
      setTotalPages(response.total_pages);
      setCurrentPage(response.page);
    } catch (err) {
      setError('加载小说列表失败');
      console.error('Failed to load documents:', err);
    }
  }, []);

  useEffect(() => {
    fetchDocuments(1);
  }, [fetchDocuments]);

  // 词嵌入配置列表：用于列表徽标判断「配置是否仍存在」，打开弹窗时刷新。
  const loadProfiles = useCallback(async () => {
    try {
      const list = await embeddingProfilesApi.list();
      setAvailableProfiles(list);
      return list;
    } catch (err) {
      setAvailableProfiles([]);
      console.error('Failed to load embedding profiles:', err);
      return [];
    }
  }, []);

  useEffect(() => {
    loadProfiles();
  }, [loadProfiles]);

  // #63：列表中存在未完成索引的小说（pending/processing）时，2s 后自动
  // 刷新当前页轮询状态；全部终态后停止轮询。
  useEffect(() => {
    const hasUnfinished = documents.some(
      (doc) => doc.status === 'pending' || doc.status === 'processing'
    );
    if (!hasUnfinished) return;
    const timer = setTimeout(() => fetchDocuments(currentPage), 2000);
    return () => clearTimeout(timer);
  }, [documents, currentPage, fetchDocuments]);

  const handleDelete = async (id: number) => {
    setDeletingId(id);
    try {
      await documentApi.delete(id);
      // 当前页删除后仅剩 0 条时回退一页，否则刷新当前页。
      if (documents.length === 1 && currentPage > 1) {
        fetchDocuments(currentPage - 1);
      } else {
        fetchDocuments(currentPage);
      }
    } catch (err) {
      setError('删除失败');
      console.error('Delete failed:', err);
    } finally {
      setDeletingId(null);
    }
  };

  const handlePageChange = (page: number) => {
    if (page < 1 || page > totalPages) return;
    fetchDocuments(page);
  };

  // 重建索引：选项只来自配置中仍存在的词嵌入模型；原配置已删除时回退到默认配置。
  const openRebuild = async (doc: Document) => {
    setRebuildTarget(doc);
    setRebuildError(null);
    setRebuildHint(null);
    const list = await loadProfiles();
    const currentId = doc.embedding_profile_id ?? '';
    const stillExists =
      currentId !== '' && list.some((profile) => profile.id === currentId);
    // 当前配置仍在则默认选它；否则回退到默认配置（再退第一条）。
    const fallback = list.find((profile) => profile.is_default) ?? list[0];
    setRebuildProfileId(stillExists ? currentId : (fallback?.id ?? ''));
    if (currentId && !stillExists) {
      setRebuildHint(
        `原模型 ${doc.embedding_model || ''} 的配置已删除，无法再用它重建；` +
          '请选择下面仍存在的配置'
      );
    } else if (list.length === 0) {
      setRebuildHint('暂无词嵌入配置，请先到「词嵌入设置」添加后再重建');
    }
  };

  const closeRebuild = () => {
    setRebuildTarget(null);
    setRebuildError(null);
    setRebuildHint(null);
  };

  // 提交重建：后端重置 pending 并重新入队，列表轮询自动刷新进度条。
  const handleRebuild = async () => {
    if (!rebuildTarget) return;
    if (!rebuildProfileId) {
      setRebuildError('请先选择词嵌入模型');
      return;
    }
    // 双保险：只允许提交仍然存在的配置，已删除的配置无法重建。
    if (
      !availableProfiles.some((profile) => profile.id === rebuildProfileId)
    ) {
      setRebuildError('所选词嵌入配置已不存在，请重新选择');
      return;
    }
    setRebuilding(true);
    setRebuildError(null);
    try {
      await documentApi.reindex(rebuildTarget.id, rebuildProfileId || null);
      closeRebuild();
      fetchDocuments(currentPage);
    } catch (err) {
      // 维度不一致等业务错误由后端 detail 透出，直接展示给用户。
      const detail = (err as { response?: { data?: { detail?: string } } })
        .response?.data?.detail;
      setRebuildError(detail || '重建索引失败');
      console.error('Rebuild index failed:', err);
    } finally {
      setRebuilding(false);
    }
  };

  return (
    <div className="bg-white rounded-lg shadow">
      {error && (
        <div className="error-message" onClick={() => setError(null)}>
          {error}
        </div>
      )}
      {documents.length > 0 ? (
        <>
          {documents.map((doc) => {
            // 原配置已删除：仍展示历史模型名，但重建时不能再选它。
            const profileMissing =
              !!doc.embedding_profile_id &&
              !availableProfiles.some(
                (profile) => profile.id === doc.embedding_profile_id
              );
            return (
              <div key={doc.id} className="doc-item" data-testid="novel-list-item">
              <CoverThumb doc={doc} />
              <div className="doc-item-info">
                <div className="doc-item-name">
                  {getDisplayTitle(doc)}
                  <StatusBadge doc={doc} />
                  {/* 当前索引使用的词嵌入模型：逐条记录，重建时可更换。 */}
                  <span
                    className={`doc-embedding-badge${
                      profileMissing ? ' doc-embedding-badge-missing' : ''
                    }`}
                    data-testid="doc-embedding-model"
                  >
                    词嵌入 · {doc.embedding_model || '系统默认'}
                    {profileMissing ? '（配置已删除）' : ''}
                  </span>
                </div>
                <div className="doc-item-meta">
                  <span>{formatFileSize(doc.size)}</span>
                  <span>{formatDate(doc.created_at)}</span>
                  <span>.{doc.file_type.toUpperCase()}</span>
                </div>
                {/* #64：processing 展示进度条与百分比，随轮询递增。 */}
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
              <div className="doc-item-actions">
                {/* 重建索引：除处理中的小说外均可重建，可重新选择词嵌入模型。 */}
                {doc.status !== 'processing' && (
                  <button
                    className="pagination-btn"
                    data-testid="novel-reindex-btn"
                    onClick={() => openRebuild(doc)}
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
                  onClick={() => handleDelete(doc.id)}
                >
                  {deletingId === doc.id ? '删除中...' : '删除'}
                </button>
              </div>
            </div>
            );
          })}
          {totalPages > 1 && (
            <div className="pagination">
              <button
                className="pagination-btn"
                onClick={() => handlePageChange(currentPage - 1)}
                disabled={currentPage <= 1}
              >
                上一页
              </button>
              <span className="pagination-info">
                第 {currentPage} / {totalPages} 页，共 {total} 本小说
              </span>
              <button
                className="pagination-btn"
                onClick={() => handlePageChange(currentPage + 1)}
                disabled={currentPage >= totalPages}
              >
                下一页
              </button>
            </div>
          )}
        </>
      ) : (
        <div className="empty-state">暂无小说，请先上传</div>
      )}

      {rebuildTarget && (
        <div
          className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/40 p-4"
          onClick={closeRebuild}
          data-testid="reindex-modal"
        >
          <div
            className="mt-16 w-full rounded-lg bg-white shadow-xl"
            style={{ maxWidth: 520 }}
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between border-b border-slate-200 px-4 py-3">
              <h3 className="text-base font-semibold text-slate-800">
                重建索引 · {getDisplayTitle(rebuildTarget)}
              </h3>
              <button
                type="button"
                onClick={closeRebuild}
                className="text-slate-400 hover:text-slate-600"
                data-testid="reindex-cancel-icon"
              >
                ✕
              </button>
            </div>
            <div className="space-y-3 px-4 py-4">
              <div>
                <label className="mb-1 block text-sm font-medium text-slate-700">
                  词嵌入模型
                </label>
                <select
                  value={rebuildProfileId}
                  onChange={(e) => setRebuildProfileId(e.target.value)}
                  data-testid="reindex-model-select"
                  className="w-full rounded-md border border-slate-300 px-2 py-1.5 text-sm"
                >
                  <option value="" disabled hidden>
                    请选择词嵌入模型
                  </option>
                  {availableProfiles.map((profile) => (
                    <option key={profile.id} value={profile.id}>
                      {profile.name}（{profile.model}）
                      {profile.is_default ? ' · 默认' : ''}
                      {profile.id === rebuildTarget.embedding_profile_id
                        ? ' · 当前模型'
                        : ''}
                    </option>
                  ))}
                </select>
                <p className="mt-1 text-xs text-slate-400">
                  只能选择配置中仍存在的词嵌入模型；所选模型维度需与现有索引一致，
                  重建会重新解析、分块并写入向量，进度在本行实时刷新。
                </p>
                {rebuildHint && (
                  <div
                    className="mt-2 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-700"
                    data-testid="reindex-hint"
                  >
                    {rebuildHint}
                  </div>
                )}
              </div>
              {rebuildError && (
                <div
                  className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700"
                  data-testid="reindex-error"
                >
                  {rebuildError}
                </div>
              )}
              <div className="flex justify-end gap-2">
                <button
                  type="button"
                  className="pagination-btn"
                  onClick={closeRebuild}
                  disabled={rebuilding}
                  data-testid="reindex-cancel-btn"
                >
                  取消
                </button>
                <button
                  type="button"
                  className="novel-submit-btn"
                  onClick={handleRebuild}
                  disabled={rebuilding || !rebuildProfileId}
                  data-testid="reindex-confirm-btn"
                >
                  {rebuilding ? '重建中...' : '开始重建'}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

/** 小说管理列表页：分页列表 + 新建入口，列表与重建索引弹窗内聚于 NovelList。 */
export default function AdminNovelListPage() {
  const navigate = useNavigate();

  return (
    <div className="p-6">
      <div className="admin-list-header">
        <h1 className="text-2xl font-bold">小说管理</h1>
        <button
          className="novel-submit-btn"
          data-testid="novel-create-btn"
          onClick={() => navigate('/admin/novels/new')}
        >
          新建小说
        </button>
      </div>
      <NovelList onEdit={(doc) => navigate(`/admin/novels/${doc.id}`)} />
    </div>
  );
}
