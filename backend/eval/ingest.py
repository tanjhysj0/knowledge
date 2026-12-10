"""评测语料隔离入库：passage 级单 chunk、manifest 记录外部 id 映射。

设计要点：

- 一条 passage 直接作为一条 ``documents`` 记录、一个 chunk，避免公开数据
  集的 passage 边界与业务分块策略不一致；
- 向量写入复用 :class:`app.services.vector_store.VectorStoreService` 的同步
  psycopg2 通道，避免 asyncpg 直接绑定 pgvector 类型；
- BM25 tokens 与文档元数据走异步会话批量写入；
- manifest 记录 ``document_id`` 列表与双向映射，重置时只删除本次评测写入
  的文档，不触碰业务数据。
"""
import asyncio
import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from eval.datasets import EvalDataset

logger = logging.getLogger(__name__)

EVAL_PATH_PREFIX = "eval://"
MAX_FILE_PATH_LEN = 512
# 单批写入文档数；向量由同步 psycopg2 executemany 写入，批次不宜过大。
DOCUMENT_BATCH_SIZE = 500
DELETE_BATCH_SIZE = 500


def dataset_slug(name: str) -> str:
    """数据集名 → 稳定文件 slug（保留中文，非法字符折叠为 ``-``）。"""
    slug = re.sub(r"[^\w\-]+", "-", name.strip().lower(), flags=re.UNICODE)
    slug = re.sub(r"-{2,}", "-", slug).strip("-")
    return slug or "dataset"


def document_file_path(slug: str, external_id: str) -> str:
    """外部 passage id → ``documents.file_path`` 占位路径（用于回查 id）。

    超长 id 用 sha1 截断，保证不超过 ``file_path`` 的 512 字符上限；映射
    关系以 manifest 为准。
    """
    path = f"{EVAL_PATH_PREFIX}{slug}/{external_id}"
    if len(path) <= MAX_FILE_PATH_LEN:
        return path
    digest = hashlib.sha1(external_id.encode("utf-8")).hexdigest()
    return f"{EVAL_PATH_PREFIX}{slug}/{digest}"


def manifest_path(work_dir: Path, dataset_name: str) -> Path:
    """manifest 固定落在工作目录下，文件名由数据集 slug 决定。"""
    return Path(work_dir) / f"{dataset_slug(dataset_name)}.manifest.json"


def read_manifest(path: Path) -> Optional[Dict[str, Any]]:
    """读取 manifest；不存在返回 ``None``，格式非法抛 ``ValueError``。"""
    target = Path(path)
    if not target.is_file():
        return None
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"manifest JSON 解析失败: {target}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"manifest 顶层必须是 JSON 对象: {target}")
    return payload


def _validate_manifest_environment(
    manifest: Dict[str, Any],
    settings: Any,
    *,
    provider: Any = None,
    profile_id: Optional[str] = None,
) -> None:
    """旧 manifest 只能在其原始数据库与 embedding 环境中删除或复用。

    指定了词嵌入配置时，环境身份按该配置（而非 settings）比对：同一个
    配置才能复用已有向量，否则必须重建。
    """
    if provider is not None:
        expected = {
            "db_name": settings.postgres_db,
            "embedding_provider": "http",
            "embedding_model": getattr(provider, "model_name", None)
            or settings.embedding_model,
            "embedding_profile_id": profile_id or "",
        }
    else:
        expected = {
            "db_name": settings.postgres_db,
            "embedding_provider": settings.embedding_provider,
            "embedding_model": settings.embedding_model,
            "embedding_profile_id": "",
        }
    mismatches = [
        f"{field}: manifest={manifest.get(field)!r}, 当前={value!r}"
        for field, value in expected.items()
        if (manifest.get(field) or "") != value
    ]
    if mismatches:
        raise ValueError(
            "manifest 与当前数据库或 embedding 环境不匹配，拒绝删除或复用: "
            + "; ".join(mismatches)
        )


@dataclass
class IngestResult:
    """一次评测入库的结果与 manifest 内容。"""

    dataset_name: str
    dataset_format: str
    work_dir: str
    manifest_path: str
    document_ids: List[int]
    external_to_document: Dict[str, int]
    document_to_external: Dict[int, str]
    corpus_count: int
    embedding_provider: str
    embedding_model: str
    db_name: str
    embedding_profile_id: str = ""
    elapsed_sec: float = 0.0
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "dataset_name": self.dataset_name,
            "dataset_format": self.dataset_format,
            "work_dir": self.work_dir,
            "manifest_path": self.manifest_path,
            "document_ids": list(self.document_ids),
            "external_to_document": dict(self.external_to_document),
            "document_to_external": {
                str(key): value for key, value in self.document_to_external.items()
            },
            "corpus_count": self.corpus_count,
            "embedding_provider": self.embedding_provider,
            "embedding_model": self.embedding_model,
            "db_name": self.db_name,
            "embedding_profile_id": self.embedding_profile_id,
            "elapsed_sec": self.elapsed_sec,
            "created_at": self.created_at,
        }

    @classmethod
    def from_manifest(cls, path: Path) -> "IngestResult":
        payload = read_manifest(path)
        if payload is None:
            raise FileNotFoundError(f"manifest 不存在: {path}")
        return cls(
            dataset_name=str(payload.get("dataset_name") or ""),
            dataset_format=str(payload.get("dataset_format") or ""),
            work_dir=str(payload.get("work_dir") or Path(path).parent),
            manifest_path=str(path),
            document_ids=[int(value) for value in payload.get("document_ids", [])],
            external_to_document={
                str(key): int(value)
                for key, value in (payload.get("external_to_document") or {}).items()
            },
            document_to_external={
                int(key): str(value)
                for key, value in (payload.get("document_to_external") or {}).items()
            },
            corpus_count=int(payload.get("corpus_count") or 0),
            embedding_provider=str(payload.get("embedding_provider") or ""),
            embedding_model=str(payload.get("embedding_model") or ""),
            db_name=str(payload.get("db_name") or ""),
            embedding_profile_id=str(payload.get("embedding_profile_id") or ""),
            elapsed_sec=float(payload.get("elapsed_sec") or 0.0),
            created_at=str(payload.get("created_at") or ""),
        )


def _document_rows(
    dataset: EvalDataset,
    slug: str,
    *,
    embedding_profile_id: str = "",
    embedding_model: str = "",
) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
    """构造 documents 插入行，并返回 ``file_path → external_id`` 映射。

    每行标记 ``source=eval``（前台不展示、不参与前台检索），并记录建索引
    所用的词嵌入配置，供检索路径按 ``embedding_profile_id`` 解析同款模型，
    保证建索引与检索模型一致。
    """
    from app.models.document import DOCUMENT_SOURCE_EVAL

    rows: List[Dict[str, Any]] = []
    path_to_external: Dict[str, str] = {}
    for doc in dataset.corpus:
        path = document_file_path(slug, doc.id)
        if path in path_to_external:
            raise ValueError(f"评测文档路径冲突: {path}")
        path_to_external[path] = doc.id
        rows.append(
            {
                "filename": f"[eval] {doc.id}"[:255],
                "title": doc.id[:255],
                "file_path": path,
                "file_type": "txt",
                "size": len(doc.text.encode("utf-8")),
                "chunk_count": 1,
                "status": "ready",
                "progress": 100,
                "source": DOCUMENT_SOURCE_EVAL,
                "embedding_profile_id": embedding_profile_id or "",
                "embedding_model": embedding_model or "",
            }
        )
    return rows, path_to_external


def _chunks(values: Sequence[int], size: int) -> Iterable[Sequence[int]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]


async def delete_eval_documents(document_ids: Sequence[int]) -> int:
    """按 document_id 批量清理评测语料（向量/BM25/元数据/图谱/文档行）。

    只删除 ``source=eval`` 的文档及其关联数据；即使 manifest 损坏、混入了
    业务文档 id，也不会误删业务数据。返回实际删除的评测文档数。
    """
    from sqlalchemy import delete, select

    from app.core.database import get_session_maker
    from app.models.document import DOCUMENT_SOURCE_EVAL, Document
    from app.models.graph import GraphEntity, GraphRelation
    from app.models.retrieval_index import (
        Bm25Chunk,
        ChapterAnchor,
        DocumentText,
        EntityAnchor,
        EventAnchor,
        VectorChunk,
    )

    requested = [int(value) for value in document_ids]
    if not requested:
        return 0

    session_maker = get_session_maker()
    async with session_maker() as db:
        # 先确认哪些 id 确实是评测语料（source=eval），只清理这些。
        result = await db.execute(
            select(Document.id).where(
                Document.id.in_(requested),
                Document.source == DOCUMENT_SOURCE_EVAL,
            )
        )
        eval_ids = [int(row) for row in result.scalars().all()]
        if not eval_ids:
            await db.commit()
            return 0

        for chunk in _chunks(eval_ids, DELETE_BATCH_SIZE):
            for model in (
                VectorChunk,
                Bm25Chunk,
                ChapterAnchor,
                EntityAnchor,
                EventAnchor,
                DocumentText,
            ):
                await db.execute(delete(model).where(model.document_id.in_(chunk)))
            await db.execute(
                delete(GraphRelation).where(GraphRelation.document_id.in_(chunk))
            )
            await db.execute(
                delete(GraphEntity).where(GraphEntity.document_id.in_(chunk))
            )
            await db.execute(
                delete(Document).where(
                    Document.id.in_(chunk),
                    Document.source == DOCUMENT_SOURCE_EVAL,
                )
            )
        await db.commit()
    return len(eval_ids)


async def _insert_documents(
    dataset: EvalDataset,
    slug: str,
    external_to_document: Dict[str, int],
    document_to_external: Dict[int, str],
    *,
    embedding_profile_id: str = "",
    embedding_model: str = "",
) -> None:
    """批量写入 documents，并在每批提交前登记 ID 供失败清理使用。"""
    from sqlalchemy import insert, select

    from app.core.database import get_session_maker
    from app.models.document import Document

    rows, path_to_external = _document_rows(
        dataset,
        slug,
        embedding_profile_id=embedding_profile_id,
        embedding_model=embedding_model,
    )
    session_maker = get_session_maker()

    async with session_maker() as db:
        for start in range(0, len(rows), DOCUMENT_BATCH_SIZE):
            batch = rows[start : start + DOCUMENT_BATCH_SIZE]
            await db.execute(insert(Document), batch)

            paths = [row["file_path"] for row in batch]
            result = await db.execute(
                select(Document.id, Document.file_path).where(
                    Document.file_path.in_(paths)
                )
            )
            for document_id, path in result.all():
                external_id = path_to_external[path]
                external_to_document[external_id] = int(document_id)
                document_to_external[int(document_id)] = external_id
            await db.commit()
            logger.info(
                "评测文档入库进度: %d/%d", min(start + len(batch), len(rows)), len(rows)
            )


async def _insert_indexes(
    dataset: EvalDataset,
    external_to_document: Dict[str, int],
    batch_size: int,
    provider: Any = None,
) -> None:
    """批量生成 embedding 与 BM25 tokens，写入向量表与 BM25 表。"""
    from sqlalchemy import insert

    from app.core.config import get_settings
    from app.core.database import get_session_maker
    from app.models.retrieval_index import Bm25Chunk
    from app.services.embedding import get_embedding_provider
    from app.services.retrieval.bm25 import tokenize
    from app.services.vector_store import VectorStoreService

    settings = get_settings()
    provider = provider or get_embedding_provider()
    dim = int(getattr(provider, "dim", settings.embedding_dim))
    vector_store = VectorStoreService(dim=dim)
    loop = asyncio.get_running_loop()
    session_maker = get_session_maker()

    corpus = dataset.corpus
    for start in range(0, len(corpus), batch_size):
        batch = corpus[start : start + batch_size]
        texts = [doc.text for doc in batch]
        document_ids = [external_to_document[doc.id] for doc in batch]

        vectors = await loop.run_in_executor(None, provider.embed_texts, texts)
        if len(vectors) != len(texts):
            raise RuntimeError(
                f"embedding 返回数量不匹配: 期望 {len(texts)}，实际 {len(vectors)}"
            )
        for vector in vectors:
            if len(vector) != dim:
                raise RuntimeError(
                    f"embedding 维度不匹配: 期望 {dim}，实际 {len(vector)}"
                )

        vector_rows = [
            {
                "document_id": document_id,
                "chunk_index": 0,
                "content": text,
                "embedding": list(vector),
                # #89：多粒度索引——从 corpus 条目读取粒度（默认 scene）。
                "granularity": doc.granularity,
            }
            for document_id, text, vector in zip(document_ids, texts, vectors)
        ]
        await loop.run_in_executor(None, vector_store.insert_many, vector_rows)

        tokens_list = await loop.run_in_executor(
            None, lambda: [tokenize(text) for text in texts]
        )
        bm25_rows = [
            {
                "document_id": document_id,
                "chunk_index": 0,
                "content": text,
                "tokens": tokens,
                # #89：多粒度索引——从 corpus 条目读取粒度（默认 scene）。
                "granularity": doc.granularity,
            }
            for document_id, text, tokens in zip(document_ids, texts, tokens_list)
        ]
        async with session_maker() as db:
            await db.execute(insert(Bm25Chunk), bm25_rows)
            await db.commit()

        logger.info(
            "评测索引构建进度: %d/%d", min(start + len(batch), len(corpus)), len(corpus)
        )


async def ingest_dataset(  # noqa: PLR0913  评测入库参数较多，均为可选配置项
    dataset: EvalDataset,
    work_dir: Path,
    *,
    batch_size: int = 32,
    reset: bool = True,
    dataset_format: str = "beir",
    provider: Any = None,
    embedding_profile_id: Optional[str] = None,
) -> IngestResult:
    """把评测语料写入业务库（标记 source=eval 隔离），并返回/复用 manifest。

    ``provider`` 可注入业务库中的词嵌入配置（线上同款模型）；不传则沿用
    settings 决定的全局 provider。``embedding_profile_id`` 会写进 documents
    行，供检索路径按配置解析同款模型，保证建索引与检索一致。
    """
    dataset.validate()
    if batch_size <= 0:
        raise ValueError("batch_size 必须为正整数")

    from app.core.config import get_settings
    from app.core.database import init_db

    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    manifest_file = manifest_path(work_dir, dataset.name)
    existing = read_manifest(manifest_file)
    settings = get_settings()
    if existing is not None:
        _validate_manifest_environment(
            existing, settings, provider=provider, profile_id=embedding_profile_id
        )

    await init_db()

    if existing is not None and not reset:
        logger.info("复用已有 manifest: %s", manifest_file)
        return IngestResult.from_manifest(manifest_file)

    if existing is not None:
        logger.info("重置已有评测语料: %d 条文档", len(existing.get("document_ids", [])))
        await delete_eval_documents(existing.get("document_ids", []))
        # 旧 ID 已删除，后续任何失败都不能留下指向旧数据的 manifest。
        manifest_file.unlink()

    # 建索引与 documents 行记录使用同一个模型名，保持单一真值。
    index_model_name = (
        getattr(provider, "model_name", None) or settings.embedding_model
        if provider is not None
        else settings.embedding_model
    )
    started = time.perf_counter()
    external_to_document: Dict[str, int] = {}
    document_to_external: Dict[int, str] = {}
    try:
        await _insert_documents(
            dataset,
            dataset_slug(dataset.name),
            external_to_document,
            document_to_external,
            embedding_profile_id=embedding_profile_id or "",
            embedding_model=index_model_name,
        )
        await _insert_indexes(dataset, external_to_document, batch_size, provider)

        result = IngestResult(
            dataset_name=dataset.name,
            dataset_format=dataset_format,
            work_dir=str(work_dir),
            manifest_path=str(manifest_file),
            document_ids=sorted(document_to_external),
            external_to_document=external_to_document,
            document_to_external=document_to_external,
            corpus_count=dataset.corpus_count,
            embedding_provider=(
                "http" if provider is not None else settings.embedding_provider
            ),
            embedding_model=index_model_name,
            db_name=settings.postgres_db,
            embedding_profile_id=embedding_profile_id or "",
            elapsed_sec=time.perf_counter() - started,
        )

        tmp = manifest_file.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(result.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp.replace(manifest_file)
        return result
    except Exception:
        # 文档、向量与 BM25 均分批提交，失败时按已登记 ID 统一回收。
        await delete_eval_documents(list(document_to_external))
        raise
