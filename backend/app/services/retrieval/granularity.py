"""#89：多粒度检索器——段落级 / 章节摘要级的 dense 与 BM25 检索。

场景级（~500字）复用现有 ``dense`` / ``bm25`` 策略，其基类已默认
``_granularity = "scene"``。本模块只追加细粒度与粗粒度的检索器。
"""
from typing import Optional

from app.services.retrieval.bm25 import BM25Retriever
from app.services.retrieval.dense import DenseRetriever

# ── Dense 粒度假索器 ────────────────────────────────────────────────


class ParagraphDenseRetriever(DenseRetriever):
    """段落级（~200 字）dense 检索——补充细节精确定位。"""

    strategy = "dense_paragraph"
    switch = "retrieval_dense_paragraph_enabled"
    rrf_weight_setting = "retrieval_paragraph_weight"
    _granularity: Optional[str] = "paragraph"


class SummaryDenseRetriever(DenseRetriever):
    """章节摘要级（~800 字）dense 检索——提供高层全局视角。"""

    strategy = "dense_summary"
    switch = "retrieval_dense_summary_enabled"
    rrf_weight_setting = "retrieval_summary_weight"
    _granularity: Optional[str] = "summary"


# ── BM25 粒度假索器 ──────────────────────────────────────────────────


class ParagraphBM25Retriever(BM25Retriever):
    """段落级（~200 字）BM25 检索——关键词精确定位。"""

    strategy = "bm25_paragraph"
    switch = "retrieval_bm25_paragraph_enabled"
    rrf_weight_setting = "retrieval_paragraph_weight"
    _granularity: Optional[str] = "paragraph"


class SummaryBM25Retriever(BM25Retriever):
    """章节摘要级（~800 字）BM25 检索——高层关键词匹配。"""

    strategy = "bm25_summary"
    switch = "retrieval_bm25_summary_enabled"
    rrf_weight_setting = "retrieval_summary_weight"
    _granularity: Optional[str] = "summary"