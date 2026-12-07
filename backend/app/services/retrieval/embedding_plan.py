"""按小说记录的词嵌入配置解析检索用 query embedding provider。

对话检索的 query 向量必须与小说向量处于同一语义空间：单本小说用其
``embedding_profile_id`` 对应的模型，跨小说时按配置分组分别检索。
解析失败的配置回退全局 provider（降级优先于报错，不阻断问答）。
"""
import asyncio
import logging
from typing import Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_session_maker
from app.models.document import Document
from app.services import embedding_profile as embedding_profile_service
from app.services.embedding import EmbeddingProvider, get_embedding_provider

settings = get_settings()
logger = logging.getLogger(__name__)

# 每个元素为 ``(query 向量 provider, 该 provider 负责的小说 id 列表)``；
# ``None`` 表示不限定小说（全库检索）。
QueryPlan = List[Tuple[EmbeddingProvider, Optional[List[int]]]]


async def resolve_query_embedding_plan(
    document_ids: Optional[List[int]],
) -> QueryPlan:
    """返回本次检索应使用的 provider 分组。

    - 未限定小说：直接沿用全局 provider；
    - 限定小说：按各自记录的 ``embedding_profile_id`` 分组，同配置只构造
      一次 provider（不同模型分别生成 query 向量）；
    - 数据库或配置不可用：整体回退全局 provider。
    """
    if not document_ids:
        return [(get_embedding_provider(), None)]

    try:
        return await _grouped_plan(document_ids)
    except Exception as exc:  # noqa: BLE001 — 计划解析失败降级为全局模型
        logger.warning(
            "resolve query embedding plan failed, fallback to global: %s", exc
        )
        return [(get_embedding_provider(), list(document_ids))]


async def _grouped_plan(document_ids: List[int]) -> QueryPlan:
    session_maker = get_session_maker()
    async with session_maker() as db:
        result = await db.execute(
            select(Document.id, Document.embedding_profile_id).where(
                Document.id.in_(document_ids)
            )
        )
        profile_by_doc = {row.id: row.embedding_profile_id for row in result.all()}

        # 按配置分组；两本小说用同一配置时共用同一个 provider 实例。
        groups: Dict[Optional[str], List[int]] = {}
        for doc_id in document_ids:
            groups.setdefault(profile_by_doc.get(doc_id), []).append(doc_id)

        plan: QueryPlan = []
        for profile_id, ids in groups.items():
            provider = (
                await _build_profile_provider(db, profile_id) if profile_id else None
            )
            plan.append((provider or get_embedding_provider(), ids))
        return plan


async def _build_profile_provider(
    db: AsyncSession, profile_id: str
) -> Optional[EmbeddingProvider]:
    """按配置构造一次性远端 provider；配置不存在或不可用时返回 ``None``。"""
    row = await embedding_profile_service.get_profile_row(db, profile_id)
    if row is None:
        logger.warning("embedding profile %s not found, fallback to global", profile_id)
        return None
    try:
        # 维度读取会访问同步连接，丢到线程池避免阻塞事件循环。
        loop = asyncio.get_running_loop()
        dim = await loop.run_in_executor(None, _vector_dim)
        return await embedding_profile_service.build_index_provider(db, row, dim=dim)
    except Exception as exc:  # noqa: BLE001 — 密钥/端点异常降级全局模型
        logger.warning("build provider for profile %s failed: %s", profile_id, exc)
        return None


def _vector_dim() -> int:
    """检索查询向量的维度：与全局向量表保持一致。"""
    try:
        return get_embedding_provider().dim
    except Exception:  # noqa: BLE001 — provider 不可用时回退配置维度
        return settings.embedding_dim or 1024
