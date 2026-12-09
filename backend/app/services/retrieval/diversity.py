"""#87：MMR（Maximal Marginal Relevance）多样性选择。

推理型问题的答案往往需要互补的多条证据，而标准 top-k 会返回冗余的相似
块。本模块在重排之后、最终收口之前按 MMR 重新挑选，兼顾相关度与多样性。

相似度来源复用 ``vector_chunks.embedding``，无需额外推理；向量缺失或取数
异常时降级为原顺序，保证不丢证据。
"""
import math
from typing import Awaitable, Callable, Dict, List, Optional, Tuple

from app.services.retrieval import RetrievalHit

# (document_id, chunk_index) → 向量
EmbeddingMap = Dict[Tuple[int, int], List[float]]
EmbeddingLoader = Callable[[List[RetrievalHit]], Awaitable[EmbeddingMap]]
SimilarityFn = Callable[[RetrievalHit, RetrievalHit], float]


def _cosine(left: List[float], right: List[float]) -> float:
    """余弦相似度；任一向量为空或零向量时返回 0。"""
    if not left or not right:
        return 0.0
    dot = sum(x * y for x, y in zip(left, right))
    norm_left = math.sqrt(sum(x * x for x in left))
    norm_right = math.sqrt(sum(y * y for y in right))
    if norm_left == 0 or norm_right == 0:
        return 0.0
    return dot / (norm_left * norm_right)


def mmr_select(
    hits: List[RetrievalHit],
    k: int,
    lambda_: float,
    similarity: SimilarityFn,
) -> List[RetrievalHit]:
    """按 MMR 从已按相关度降序的候选中选出 ``k`` 条。

    ``score`` 需已归一化到 [0, 1]。``lambda_=1`` 退化为纯相关度排序，
    ``lambda_=0`` 只追求多样性。
    """
    if k <= 0 or not hits:
        return []
    candidates = list(hits)
    selected = [candidates.pop(0)]
    while candidates and len(selected) < k:
        best_index = 0
        best_value: Optional[float] = None
        for index, candidate in enumerate(candidates):
            redundancy = max(
                (similarity(candidate, chosen) for chosen in selected),
                default=0.0,
            )
            value = lambda_ * candidate.score - (1.0 - lambda_) * redundancy
            if best_value is None or value > best_value:
                best_index, best_value = index, value
        selected.append(candidates.pop(best_index))
    return selected


async def select_diverse(
    hits: List[RetrievalHit],
    k: int,
    lambda_: float,
    embedding_loader: EmbeddingLoader,
) -> List[RetrievalHit]:
    """取向量后执行 MMR；任何失败都降级为原顺序前 ``k`` 条。"""
    candidates = list(hits)
    if len(candidates) <= k:
        return candidates
    try:
        embeddings = await embedding_loader(candidates)
    except Exception:  # noqa: BLE001 — 多样性是增益项，失败不得阻断检索
        return candidates[:k]
    if not embeddings:
        return candidates[:k]

    def similarity(left: RetrievalHit, right: RetrievalHit) -> float:
        vec_left = embeddings.get((left.document_id, left.chunk_index))
        vec_right = embeddings.get((right.document_id, right.chunk_index))
        if vec_left is None or vec_right is None:
            return 0.0
        return _cosine(vec_left, vec_right)

    return mmr_select(candidates, k, lambda_, similarity)


def _as_floats(value: object) -> List[float]:
    """把向量列的值（序列或字符串）统一转成 float 列表。"""
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip().strip("[]")
        if not text:
            return []
        return [float(item) for item in text.split(",")]
    return [float(item) for item in value]  # type: ignore[union-attr]


async def load_chunk_embeddings(
    hits: List[RetrievalHit],
    session_factory: Optional[object] = None,
) -> EmbeddingMap:
    """批量读取候选块的向量（按 (document_id, chunk_index) 定位）。"""
    from sqlalchemy import select, tuple_

    from app.core.database import get_session_maker
    from app.models.retrieval_index import VectorChunk

    keys = [(hit.document_id, hit.chunk_index) for hit in hits]
    if not keys:
        return {}
    factory = session_factory or get_session_maker()
    async with factory() as db:  # type: ignore[operator]
        stmt = select(
            VectorChunk.document_id,
            VectorChunk.chunk_index,
            VectorChunk.embedding,
        ).where(
            tuple_(VectorChunk.document_id, VectorChunk.chunk_index).in_(keys)
        )
        rows = (await db.execute(stmt)).all()
    return {
        (document_id, chunk_index): _as_floats(embedding)
        for document_id, chunk_index, embedding in rows
    }
