"""#66：Fusion（RRF）纯函数单测。"""
import pytest

from app.services.retrieval import RetrievalHit
from app.services.retrieval.fusion import (
    RRF_K,
    merge_hits,
    normalize_scores,
    rrf_fusion,
)


def _hit(
    doc_id: int, chunk: int, strategy: str, score: float = 0.8, content: str = "x"
) -> RetrievalHit:
    return RetrievalHit(
        document_id=doc_id, chunk_index=chunk, content=content,
        score=score, strategy=strategy,
    )


class TestRRFFusion:
    def test_merges_and_ranks_across_strategies(self):
        groups = {
            "dense": [_hit(1, 0, "dense", 0.9), _hit(2, 0, "dense", 0.8)],
            "bm25": [_hit(3, 0, "bm25", 5.0), _hit(1, 0, "bm25", 4.0)],  # (1,0) 重复
        }
        fused = rrf_fusion(groups, top_n=10)
        keys = [(h.document_id, h.chunk_index) for h in fused]
        assert (1, 0) in keys
        assert (2, 0) in keys
        assert (3, 0) in keys
        # 标准 RRF：同块被多路命中时分数累加，(1,0) 应排首位。
        by_key = {(h.document_id, h.chunk_index): h for h in fused}
        assert by_key[(1, 0)].score == pytest.approx(
            1 / (RRF_K + 1) + 1 / (RRF_K + 2)
        )
        assert by_key[(3, 0)].score == pytest.approx(1 / (RRF_K + 1))
        assert fused[0].document_id == 1

    def test_accumulation_beats_higher_single_route_rank(self):
        """多路共识应胜过单路更高名次——这正是累加与取 max 的分水岭。"""
        groups = {
            "dense": [
                _hit(9, 0, "dense"),
                _hit(8, 0, "dense"),
                _hit(7, 0, "dense"),
                _hit(1, 0, "dense"),
            ],
            "bm25": [_hit(1, 0, "bm25")],
        }
        fused = rrf_fusion(groups, top_n=10)
        # (1,0) = dense rank3 (1/64) + bm25 rank0 (1/61) > (9,0) = dense rank0 (1/61)
        assert fused[0].document_id == 1

    def test_dedupes_same_chunk_accumulating_scores(self):
        """同一块只保留一条，但分数按各路累加。"""
        groups = {
            "dense": [_hit(2, 0, "dense", 0.9), _hit(1, 0, "dense", 0.8)],
            "bm25": [_hit(1, 0, "bm25", 5.0)],
        }
        fused = rrf_fusion(groups, top_n=10)
        by_key = {(h.document_id, h.chunk_index): h for h in fused}
        assert len(by_key) == 2
        assert by_key[(1, 0)].score == pytest.approx(
            1 / (RRF_K + 2) + 1 / (RRF_K + 1)
        )

    def test_truncates_to_top_n(self):
        groups = {"dense": [_hit(i, 0, "dense", 0.9) for i in range(10)]}
        fused = rrf_fusion(groups, top_n=3)
        assert len(fused) == 3
        assert [h.document_id for h in fused] == [0, 1, 2]

    def test_applies_strategy_weights(self):
        groups = {"dense": [_hit(1, 0, "dense", 0.9)], "bm25": [_hit(2, 0, "bm25", 5.0)]}
        fused = rrf_fusion(groups, top_n=10, weights={"dense": 10.0, "bm25": 1.0})
        assert fused[0].document_id == 1  # dense 高权重排前

    def test_unknown_strategy_defaults_to_weight_one(self):
        groups = {"dense": [_hit(1, 0, "dense", 0.9)], "weird": [_hit(2, 0, "weird", 5.0)]}
        fused = rrf_fusion(groups, top_n=10)
        assert len(fused) == 2

    def test_empty_groups_returns_empty(self):
        assert rrf_fusion({}, top_n=5) == []

    def test_keeps_chapter_hint_from_lower_scored_duplicate(self):
        chapter_hit = _hit(1, 0, "chapter", 1.0)
        chapter_hit.chapter = "第3章"
        groups = {
            "dense": [_hit(2, 0, "dense", 0.9), _hit(1, 0, "dense", 0.8)],
            "chapter": [chapter_hit],
        }
        fused = rrf_fusion(groups, top_n=10)
        by_key = {(h.document_id, h.chunk_index): h for h in fused}
        assert by_key[(1, 0)].chapter == "第3章"


class TestMergeHits:
    def test_merges_groups_deduping_by_doc_and_chunk(self):
        groups = [
            [_hit(1, 0, "dense", 0.9), _hit(2, 0, "dense", 0.8)],
            [_hit(1, 0, "bm25", 0.7), _hit(3, 0, "bm25", 0.6)],  # (1,0) 重复
        ]
        merged = merge_hits(*groups)
        by_key = {(h.document_id, h.chunk_index): h for h in merged}
        assert len(by_key) == 3

    def test_keeps_highest_score_on_duplicate(self):
        groups = [
            [_hit(1, 0, "dense", 0.9)],
            [_hit(1, 0, "bm25", 0.5)],
        ]
        merged = merge_hits(*groups)
        assert len(merged) == 1
        assert merged[0].score == 0.9
        assert merged[0].strategy == "dense"

    def test_supplements_chapter_hint_from_lower_scored_duplicate(self):
        chapter_hit = _hit(1, 0, "chapter", 0.4)
        chapter_hit.chapter = "第3章"
        groups = [[_hit(1, 0, "dense", 0.9)], [chapter_hit]]
        merged = merge_hits(*groups)
        assert merged[0].score == 0.9
        assert merged[0].chapter == "第3章"

    def test_empty_groups_return_empty(self):
        assert merge_hits([], []) == []


class TestRRFMultiGranularityDedup:
    """#89：多粒度 RRF 融合去重——不同粒度的同一 chunk 视为独立实体。"""

    def _hit_g(self, doc_id, chunk, strategy, score=0.8, granularity="scene"):
        return RetrievalHit(
            document_id=doc_id, chunk_index=chunk, content="x",
            score=score, strategy=strategy, granularity=granularity,
        )

    def test_different_granularity_not_deduped(self):
        """段落级和场景级的同一 (1,0) 不互斥，分别保留。"""
        groups = {
            "dense": [
                self._hit_g(1, 0, "dense", 0.9, "scene"),
                self._hit_g(1, 0, "dense_paragraph", 0.8, "paragraph"),
            ],
        }
        fused = rrf_fusion(groups, top_n=10)
        keys = {(h.document_id, h.chunk_index, h.granularity) for h in fused}
        assert len(keys) == 2
        assert (1, 0, "scene") in keys
        assert (1, 0, "paragraph") in keys

    def test_same_granularity_still_deduped(self):
        """同粒度的同一 chunk 仍被去重（分数累加）。"""
        groups = {
            "dense": [self._hit_g(1, 0, "dense", 0.9)],
            "bm25": [self._hit_g(1, 0, "bm25", 0.7)],
        }
        fused = rrf_fusion(groups, top_n=10)
        assert len(fused) == 1
        # 两路分数累加
        assert fused[0].score == pytest.approx(
            1 / (RRF_K + 1) + 1 / (RRF_K + 1)
        )

    def test_mixed_granularities_in_fusion(self):
        """场景 + 段落 + 摘要三路同时参与融合。"""
        groups = {
            "dense": [self._hit_g(1, 0, "dense", 0.9, "scene")],
            "dense_paragraph": [self._hit_g(1, 0, "dense_paragraph", 0.8, "paragraph")],
            "dense_summary": [self._hit_g(2, 0, "dense_summary", 0.7, "summary")],
        }
        fused = rrf_fusion(groups, top_n=10)
        # 三个不同实体：scene(1,0) + paragraph(1,0) + summary(2,0)
        assert len(fused) == 3


class TestNormalizeScores:
    def test_normalizes_to_unit_range(self):
        hits = [_hit(1, 0, "dense", 0.01), _hit(2, 0, "dense", 0.02), _hit(3, 0, "dense", 0.04)]
        normalized = normalize_scores(hits)
        assert max(h.score for h in normalized) == 1.0
        assert normalized[0].score < normalized[-1].score

    def test_empty_returns_empty(self):
        assert normalize_scores([]) == []
