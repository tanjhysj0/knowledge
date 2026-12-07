"""按小说记录的词嵌入配置解析检索用 query embedding provider。

对话检索的 query 向量必须与小说向量处于同一语义空间：单本小说用其
``embedding_profile_id`` 对应的模型，跨小说时按配置分组分别检索。
配置已删除 / 构造失败时**绝不降级全局模型**（会与文档向量空间不匹配，
污染召回），而是跳过该组由 BM25 兜底；数据库整体不可用等异常向上抛出，
由调用方按 strict 模式决定暴露失败或降级为空。

strict 模式（离线评测）下，配置不存在或不可用会抛
:class:`EmbeddingProfileResolutionError` 直接停止测试——评测数据的向量
是用某配置建的，检索时该配置若已失效，继续跑出的指标无意义，必须 fail
fast。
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


class EmbeddingProfileResolutionError(Exception):
    """strict 模式下，文档记录的词嵌入配置不存在或不可用。

    评测检索必须与建索引使用同一模型；配置失效时继续检索会得到无意义
    指标，故直接抛异常停止测试，由 CLI 转为非零退出。
    """


async def resolve_query_embedding_plan(
    document_ids: Optional[List[int]],
    *,
    strict: bool = False,
) -> QueryPlan:
    """返回本次检索应使用的 provider 分组。

    - 未限定小说：直接沿用全局 provider；
    - 限定小说：按各自记录的 ``embedding_profile_id`` 分组，同配置只构造
      一次 provider（不同模型分别生成 query 向量）；
    - 文档有 ``profile_id`` 但配置已删除 / 构造失败：**不降级全局模型**
      （query 向量会与文档向量不在同一语义空间，污染召回），非 strict 时
      跳过该组由 BM25 兜底；strict 时抛 :class:`EmbeddingProfileResolutionError`
      停止测试；
    - 数据库整体不可用等基础设施异常：向上抛出，由调用方（DenseRetriever）
      按 strict 模式决定是暴露失败还是降级为空结果——本函数绝不静默用
      错误模型兜底。
    """
    if not document_ids:
        return [(get_embedding_provider(), None)]

    return await _grouped_plan(document_ids, strict=strict)


async def _grouped_plan(document_ids: List[int], *, strict: bool = False) -> QueryPlan:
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
            if not profile_id:
                # 文档未指定配置：与建索引时一致，沿用全局 provider。
                plan.append((get_embedding_provider(), ids))
                continue
            provider = await _build_profile_provider(db, profile_id)
            if provider is None:
                # 配置已删除或构造失败：不能降级到全局模型（向量空间不匹配）。
                if strict:
                    # 评测场景：配置失效意味着建索引与检索模型已不一致，
                    # 继续跑出的指标无意义，直接停止测试。
                    raise EmbeddingProfileResolutionError(
                        f"embedding profile {profile_id!r} 不存在或不可用，"
                        f"无法保证检索与建索引模型一致（涉及 {len(ids)} 篇文档）"
                    )
                # 线上场景：跳过该组，由 BM25 兜底，避免把无关结果排进召回。
                logger.error(
                    "embedding profile %s 不可用，跳过 %d 篇文档的 dense 检索",
                    profile_id,
                    len(ids),
                )
                continue
            plan.append((provider, ids))
        return plan


async def _build_profile_provider(
    db: AsyncSession, profile_id: str
) -> Optional[EmbeddingProvider]:
    """按配置构造一次性远端 provider；配置不存在或不可用时返回 ``None``。"""
    row = await embedding_profile_service.get_profile_row(db, profile_id)
    if row is None:
        logger.warning("embedding profile %s not found, skip its documents", profile_id)
        return None
    try:
        # 维度读取会访问同步连接，丢到线程池避免阻塞事件循环。
        loop = asyncio.get_running_loop()
        dim = await loop.run_in_executor(None, _vector_dim)
        return await embedding_profile_service.build_index_provider(db, row, dim=dim)
    except Exception as exc:  # noqa: BLE001 — 密钥/端点异常跳过该组文档
        logger.warning("build provider for profile %s failed: %s", profile_id, exc)
        return None


def _vector_dim() -> int:
    """检索查询向量的维度：与全局向量表保持一致。"""
    try:
        return get_embedding_provider().dim
    except Exception:  # noqa: BLE001 — provider 不可用时回退配置维度
        return settings.embedding_dim or 1024
