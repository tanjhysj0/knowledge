"""CrossEncoder 重排器单测：排序、直通降级、单条短路、模型名解析。"""
import pytest

from app.services.retrieval import RetrievalHit
from app.services.retrieval.cross_encoder import CrossEncoderReranker


class _FakeModel:
    """固定返回预置分数的 CrossEncoder 替身。"""

    def __init__(self, scores):
        self._scores = scores
        self.pairs = None

    def predict(self, pairs):
        self.pairs = pairs
        return self._scores


def _hit(document_id: int, score: float = 0.0) -> RetrievalHit:
    return RetrievalHit(
        document_id=document_id,
        chunk_index=0,
        content=f"doc-{document_id}",
        score=score,
        strategy="dense",
    )


def _reranker(scores) -> CrossEncoderReranker:
    reranker = CrossEncoderReranker(model_name="fake-model")
    reranker._model = _FakeModel(scores)  # 跳过真实模型加载
    return reranker


class TestCrossEncoderReranker:
    @pytest.mark.asyncio
    async def test_sorts_by_model_score(self):
        reranker = _reranker([0.1, 0.9, 0.5])

        result = await reranker.rerank("q", [_hit(1), _hit(2), _hit(3)])

        assert [hit.document_id for hit in result] == [2, 3, 1]
        assert [hit.score for hit in result] == [0.9, 0.5, 0.1]

    @pytest.mark.asyncio
    async def test_predicts_query_doc_pairs(self):
        reranker = _reranker([0.3, 0.7])

        await reranker.rerank("q", [_hit(1), _hit(2)])

        assert reranker._model.pairs == [("q", "doc-1"), ("q", "doc-2")]

    @pytest.mark.asyncio
    async def test_model_failure_passthrough(self):
        reranker = CrossEncoderReranker(model_name="fake-model")
        hits = [_hit(1), _hit(2)]

        def boom(_query, _contents):
            raise RuntimeError("model unavailable")

        reranker._score = boom

        assert await reranker.rerank("q", hits) == hits

    @pytest.mark.asyncio
    async def test_single_hit_short_circuit(self):
        reranker = CrossEncoderReranker(model_name="fake-model")
        hits = [_hit(1)]

        assert await reranker.rerank("q", hits) == hits
        assert reranker._model is None  # 未触发模型加载

    def test_model_name_defaults_to_settings(self):
        from app.core.config import get_settings

        reranker = CrossEncoderReranker()

        assert reranker.model_name == get_settings().retrieval_reranker_model

    def test_model_name_override(self):
        assert CrossEncoderReranker(model_name="custom").model_name == "custom"
