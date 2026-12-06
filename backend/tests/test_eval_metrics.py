"""评测指标纯函数单测（Recall / Precision / MRR / nDCG）。"""
import pytest

from eval.metrics import (
    QueryMetrics,
    aggregate_metrics,
    evaluate_query,
    mrr_at_k,
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
)


class TestRecallAtK:
    def test_counts_relevant_in_top_k(self):
        ranked = ["a", "b", "c", "d"]
        relevant = {"b": 1, "d": 1, "x": 1}

        assert recall_at_k(ranked, relevant, 3) == pytest.approx(1 / 3)

    def test_perfect_recall(self):
        assert recall_at_k(["a", "b"], {"a": 1, "b": 1}, 5) == 1.0

    def test_dedupes_ranked_ids_before_counting(self):
        assert recall_at_k(["a", "a", "b"], {"a": 1}, 2) == 1.0

    def test_no_relevant_returns_zero(self):
        assert recall_at_k(["a"], {"b": 1}, 5) == 0.0

    def test_invalid_k_raises(self):
        with pytest.raises(ValueError):
            recall_at_k(["a"], {"a": 1}, 0)


class TestMRRAtK:
    def test_first_relevant_rank(self):
        assert mrr_at_k(["x", "a", "b"], {"a": 1}, 10) == pytest.approx(0.5)

    def test_no_relevant_returns_zero(self):
        assert mrr_at_k(["x", "y"], {"a": 1}, 10) == 0.0

    def test_relevant_outside_k_returns_zero(self):
        assert mrr_at_k(["x", "a"], {"a": 1}, 1) == 0.0

    def test_dedupes_before_ranking(self):
        # 重复命中去重后 "a" 排第 2，而不是按原始下标排第 3。
        assert mrr_at_k(["x", "x", "a"], {"a": 1}, 10) == pytest.approx(0.5)


class TestNDCGAtK:
    def test_perfect_binary_ranking_is_one(self):
        assert ndcg_at_k(["a", "b"], {"a": 1, "b": 1}, 2) == pytest.approx(1.0)

    def test_relevant_at_lower_rank_is_penalized(self):
        high = ndcg_at_k(["a", "x"], {"a": 1}, 2)
        low = ndcg_at_k(["x", "a"], {"a": 1}, 2)

        assert high > low

    def test_graded_relevance_uses_ideal_order(self):
        assert ndcg_at_k(["a", "b"], {"a": 3, "b": 1}, 2) == pytest.approx(1.0)
        assert ndcg_at_k(["b", "a"], {"a": 3, "b": 1}, 2) < 1.0

    def test_zero_relevance_is_ignored(self):
        assert ndcg_at_k(["a"], {"a": 0}, 5) == 0.0


class TestPrecisionAtK:
    def test_uses_k_as_denominator(self):
        assert precision_at_k(["a"], {"a": 1}, 4) == pytest.approx(0.25)

    def test_dedupes_ranked_ids(self):
        assert precision_at_k(["a", "a"], {"a": 1}, 2) == pytest.approx(0.5)


class TestEvaluateAndAggregate:
    def test_returns_none_for_query_without_relevant(self):
        assert evaluate_query(["a"], {}, 5) is None

    def test_returns_all_metrics(self):
        metrics = evaluate_query(["x", "a"], {"a": 1}, 2)

        assert metrics is not None
        assert metrics.recall == pytest.approx(1.0)
        assert metrics.mrr == pytest.approx(0.5)
        assert 0.0 < metrics.ndcg < 1.0
        assert metrics.precision == pytest.approx(0.5)

    def test_aggregate_means_over_queries(self):
        rows = [
            QueryMetrics(recall=1.0, precision=0.5, mrr=1.0, ndcg=1.0),
            QueryMetrics(recall=0.0, precision=0.0, mrr=0.0, ndcg=0.0),
        ]

        summary = aggregate_metrics(rows)

        assert summary.count == 2
        assert summary.recall == pytest.approx(0.5)
        assert summary.precision == pytest.approx(0.25)
        assert summary.mrr == pytest.approx(0.5)
        assert summary.ndcg == pytest.approx(0.5)

    def test_aggregate_empty_returns_zero(self):
        summary = aggregate_metrics([])

        assert summary.count == 0
        assert summary.recall == 0.0
        assert summary.mrr == 0.0
        assert summary.ndcg == 0.0
