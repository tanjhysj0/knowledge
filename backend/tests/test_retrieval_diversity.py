"""#87：MMR 多样性去冗余纯函数与降级契约。"""
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services.retrieval import RetrievalHit
from app.services.retrieval.diversity import mmr_select, select_diverse
from app.services.retrieval.evidence import EvidencePack
from app.services.retrieval.pipeline import HybridRetrievalPipeline
from app.services.retrieval.planner import QueryPlan


def _hit(chunk: int, content: str, score: float) -> RetrievalHit:
    return RetrievalHit(
        document_id=1, chunk_index=chunk, content=content,
        score=score, strategy="dense",
    )


def _same_content(a: RetrievalHit, b: RetrievalHit) -> float:
    """内容相同即视为完全相似，便于构造确定性用例。"""
    return 1.0 if a.content == b.content else 0.0


class TestMmrSelect:
    def test_prefers_diverse_when_lambda_below_one(self):
        """中间 λ 时，应跳过与已选高度相似的块。"""
        hits = [
            _hit(0, "same", 1.0),
            _hit(1, "same", 0.9),
            _hit(2, "other", 0.8),
        ]

        selected = mmr_select(hits, k=2, lambda_=0.5, similarity=_same_content)

        assert [h.chunk_index for h in selected] == [0, 2]

    def test_lambda_one_degrades_to_relevance_order(self):
        """λ=1 退化为纯相关性：保持原有顺序取前 k。"""
        hits = [
            _hit(0, "same", 1.0),
            _hit(1, "same", 0.9),
            _hit(2, "other", 0.8),
        ]

        selected = mmr_select(hits, k=2, lambda_=1.0, similarity=_same_content)

        assert [h.chunk_index for h in selected] == [0, 1]

    def test_never_selects_duplicate(self):
        """同一命中不得被重复选入。"""
        hits = [_hit(i, "same", 1.0 - i * 0.1) for i in range(4)]

        selected = mmr_select(hits, k=4, lambda_=0.3, similarity=_same_content)

        assert len(selected) == 4
        assert len({h.chunk_index for h in selected}) == 4

    def test_returns_all_when_k_exceeds_candidates(self):
        """k 大于候选数时返回全部候选。"""
        hits = [_hit(0, "a", 1.0), _hit(1, "b", 0.9)]

        selected = mmr_select(hits, k=10, lambda_=0.5, similarity=_same_content)

        assert len(selected) == 2

    def test_empty_candidates(self):
        assert mmr_select([], k=5, lambda_=0.5, similarity=_same_content) == []


class TestSelectDiverse:
    @pytest.mark.asyncio
    async def test_degrades_to_original_when_embeddings_missing(self):
        """向量缺失时保持原顺序，不因多样性降级而丢证据。"""
        hits = [_hit(0, "a", 1.0), _hit(1, "b", 0.9), _hit(2, "c", 0.8)]
        loader = AsyncMock(return_value={})

        selected = await select_diverse(
            hits, k=2, lambda_=0.5, embedding_loader=loader
        )

        assert [h.chunk_index for h in selected] == [0, 1]

    @pytest.mark.asyncio
    async def test_uses_embeddings_to_dedupe_similar(self):
        """有向量时按余弦相似度去冗余。"""
        hits = [_hit(0, "a", 1.0), _hit(1, "b", 0.9), _hit(2, "c", 0.8)]
        # 0 与 1 向量相同，2 正交。
        embeddings = {
            (1, 0): [1.0, 0.0],
            (1, 1): [1.0, 0.0],
            (1, 2): [0.0, 1.0],
        }
        loader = AsyncMock(return_value=embeddings)

        selected = await select_diverse(
            hits, k=2, lambda_=0.5, embedding_loader=loader
        )

        assert [h.chunk_index for h in selected] == [0, 2]

    @pytest.mark.asyncio
    async def test_loader_failure_degrades(self):
        """取向量异常时降级为原顺序，不阻断检索。"""
        hits = [_hit(0, "a", 1.0), _hit(1, "b", 0.9)]
        loader = AsyncMock(side_effect=RuntimeError("db down"))

        selected = await select_diverse(
            hits, k=1, lambda_=0.5, embedding_loader=loader
        )

        assert [h.chunk_index for h in selected] == [0]


def _build_pipeline(dense_hits, final_top_n, loader, diversity_lambda):
    dense = MagicMock()
    dense.strategy = "dense"
    dense.decorate_query = None
    dense.rrf_weight = None
    dense.retrieve = AsyncMock(return_value=dense_hits)

    reranker = MagicMock()
    reranker._llm = MagicMock()
    reranker.rerank = AsyncMock(side_effect=lambda question, hits: list(hits))

    planner = MagicMock()
    planner._llm = MagicMock()
    planner.plan = AsyncMock(
        return_value=QueryPlan(sub_queries=["q"], strategies=["dense"])
    )

    agent = MagicMock()
    agent._llm = MagicMock()
    agent.run = AsyncMock(
        side_effect=lambda question, plan, document_ids, evidence: EvidencePack(
            hits=list(evidence)
        )
    )

    pipeline = HybridRetrievalPipeline(
        retrievers={"dense": dense},
        planner=planner,
        reranker=reranker,
        agent=agent,
        top_k=5,
        fused_top_n=5,
        final_top_n=final_top_n,
        diversity_lambda=diversity_lambda,
        embedding_loader=loader,
    )
    return pipeline


class TestPipelineDiversity:
    @pytest.mark.asyncio
    async def test_applies_mmr_when_lambda_given(self):
        """显式开启时命中条数收口到 final_top_n，且跳过冗余邻居。"""
        hits = [
            _hit(0, "same", 1.0),
            _hit(1, "same", 0.9),
            _hit(2, "other", 0.8),
        ]
        loader = AsyncMock(
            return_value={(1, 0): [1.0, 0.0], (1, 1): [1.0, 0.0], (1, 2): [0.0, 1.0]}
        )
        pipeline = _build_pipeline(hits, 2, loader, diversity_lambda=0.5)

        pack = await pipeline.retrieve("Q", [1])

        assert [h.chunk_index for h in pack.hits] == [0, 2]
        loader.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_skips_mmr_by_default(self, monkeypatch):
        """未启用时直接截断，不触碰向量库。"""
        from app.services.retrieval.pipeline import settings

        monkeypatch.setattr(settings, "retrieval_diversity_enabled", False)
        hits = [
            _hit(0, "same", 1.0),
            _hit(1, "same", 0.9),
            _hit(2, "other", 0.8),
        ]
        loader = AsyncMock(return_value={})
        pipeline = _build_pipeline(hits, 2, loader, diversity_lambda=None)

        pack = await pipeline.retrieve("Q", [1])

        assert [h.chunk_index for h in pack.hits] == [0, 1]
        loader.assert_not_awaited()
