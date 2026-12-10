"""#66：Dense 检索器——复用现有 bge-m3 embedding + PG/pgvector COSINE 检索。

逻辑自 ``RAGService._search_chunks`` 迁移而来（阈值过滤保留），异常
一律吞掉返回空列表（单路降级不阻断整体问答）。
"""
import asyncio
from typing import Callable, Dict, List, Optional, Tuple

from app.services.embedding import EmbeddingProvider, get_embedding_provider
from app.services.retrieval import RetrievalHit
from app.services.retrieval.embedding_plan import QueryPlan, resolve_query_embedding_plan
from app.services.vector_store import VectorStoreService

# 迁移自 rag.RETRIEVAL_SCORE_THRESHOLD：向量存储对 COSINE 检索返回的
# ``distance`` 字段实为余弦相似度（越大越相关），低于该阈值视为假命中。
SCORE_THRESHOLD = 0.5


class DenseRetriever:
    """PG/pgvector dense 向量检索（策略名 ``dense``）。

    #89：``_granularity`` 可选过滤粒度（paragraph/scene/summary）；
    None 不过滤。子类通过覆写该类属性实现多粒度检索器。
    """

    strategy = "dense"
    # #79：settings 开关字段名自描述（装配层按类属性过滤，无独立映射表）。
    switch = "retrieval_dense_enabled"
    # #89：多粒度索引——子类覆写该属性以限定搜索粒度。
    _granularity: Optional[str] = "scene"

    def __init__(
        self,
        vector_store: Optional[VectorStoreService] = None,
        strict: bool = False,
        plan_resolver: Optional[
            Callable[[Optional[List[int]]], "QueryPlan"]
        ] = None,
    ) -> None:
        """注入向量存储、严格模式与计划解析器，初始化计划缓存。"""
        # 底层存储可注入（单测 mock）；默认每次构造新实例与旧行为一致。
        self._vector_store = vector_store or VectorStoreService()
        # 线上默认降级；评测装配会开启严格模式以保留真实失败状态。
        self.strict = strict
        # 检索计划解析可注入（单测）；默认按小说记录的词嵌入配置分组。
        # 注入为 None 时在 _resolve_plan 里按当前 strict 动态调用，确保
        # 评测后置开启 strict 也能生效。
        self._plan_resolver = plan_resolver
        # 同一请求内多个子查询复用同一计划（provider 构造涉及密钥解析）。
        self._plan_cache: Dict[Tuple[int, ...], QueryPlan] = {}

    def _embed_query(
        self, query: str, provider: Optional[EmbeddingProvider]
    ) -> List[List[float]]:
        """生成查询向量，保留 mock 短路与严格模式的异常行为。"""
        try:
            provider = provider or get_embedding_provider()
            if getattr(provider, "is_mock", False) is True:
                return []
            return provider.embed_texts([query])
        except Exception:  # noqa: BLE001 — 线上降级，评测严格上抛
            if self.strict:
                raise
            return []

    def _search_sync(
        self,
        query: str,
        document_ids: Optional[List[int]],
        top_k: int,
        provider: Optional[EmbeddingProvider] = None,
    ) -> List[RetrievalHit]:
        if not query or not query.strip():
            return []

        # mock 短路与严格模式异常处理集中在 _embed_query，保持原降级语义。
        query_vectors = self._embed_query(query, provider)
        if not query_vectors:
            return []

        try:
            raw_hits = self._vector_store.search(
                query_embedding=query_vectors[0],
                limit=top_k,
                document_ids=document_ids or None,
                granularity=self._granularity,
            )
        except Exception:  # noqa: BLE001 — 线上降级，评测严格上抛
            if self.strict:
                raise
            return []

        hits: List[RetrievalHit] = []
        for hit in raw_hits or []:
            similarity = hit.get("distance")
            if similarity is not None and float(similarity) < SCORE_THRESHOLD:
                continue
            hits.append(
                RetrievalHit(
                    document_id=hit.get("document_id"),
                    chunk_index=hit.get("chunk_index"),
                    content=hit.get("content") or "",
                    score=float(similarity) if similarity is not None else 0.0,
                    strategy=self.strategy,
                    granularity=self._granularity or "scene",
                )
            )
        return hits

    async def retrieve(
        self,
        query: str,
        document_ids: Optional[List[int]] = None,
        top_k: int = 5,
    ) -> List[RetrievalHit]:
        """按小说记录的词嵌入模型分组检索，合并后取相似度最高的 top_k。

        取消时等待已启动的同步线程结束，避免隐藏并发。
        """
        loop = asyncio.get_running_loop()
        try:
            plan = await self._resolve_plan(document_ids)
        except Exception:  # noqa: BLE001 — 计划解析失败不降级全局模型
            if self.strict:
                raise
            # 不降级到全局模型：文档向量与全局模型可能不在同一语义空间，
            # 用错误模型生成 query 会污染召回。返回空，由 BM25 兜底。
            return []

        operations = [
            loop.run_in_executor(
                None, self._search_sync, query, ids, top_k, provider
            )
            for provider, ids in plan
        ]
        try:
            groups = await asyncio.shield(asyncio.gather(*operations))
        except asyncio.CancelledError:
            # 已运行的线程无法强制取消，先排空再把取消传播给上层。
            await asyncio.gather(*operations, return_exceptions=True)
            raise

        hits = [hit for group in groups for hit in group]
        hits.sort(key=lambda item: item.score, reverse=True)
        return hits[:top_k]

    async def _resolve_plan(
        self, document_ids: Optional[List[int]]
    ) -> QueryPlan:
        """解析并缓存检索计划（同一实例 = 同一次问答请求）。"""
        key = tuple(document_ids or ())
        cached = self._plan_cache.get(key)
        if cached is not None:
            return cached
        if self._plan_resolver is None:
            # 默认按小说记录的词嵌入配置分组；strict 随实例当前状态生效。
            plan = await resolve_query_embedding_plan(
                document_ids, strict=self.strict
            )
        else:
            plan = await self._plan_resolver(document_ids)
        self._plan_cache[key] = plan
        return plan
