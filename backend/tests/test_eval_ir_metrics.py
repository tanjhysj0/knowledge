"""ir_measures 指标适配器单测。"""
import pytest

from eval.ir_metrics import evaluate_ranked
from eval.metrics import evaluate_query


pytest.importorskip("ir_measures")


def test_ir_measures_matches_native_metrics_for_binary_relevance():
    ranked = {"q1": [("d2", 0.9), ("d1", 0.8)], "q2": []}
    qrels = {"q1": {"d1": 1}, "q2": {"d3": 1}}

    actual = evaluate_ranked(ranked, qrels, k=2)

    expected_rows = [
        evaluate_query([doc_id for doc_id, _ in ranked["q1"]], qrels["q1"], 2),
        evaluate_query([], qrels["q2"], 2),
    ]
    assert actual.count == 2
    assert actual.recall == pytest.approx(
        sum(row.recall for row in expected_rows if row is not None) / 2
    )
    assert actual.precision == pytest.approx(0.25)
    assert actual.mrr == pytest.approx(0.25)
    assert actual.ndcg == pytest.approx(
        sum(row.ndcg for row in expected_rows if row is not None) / 2
    )


def test_ir_measures_uses_graded_relevance_for_ndcg():
    ranked = {"q1": [("d1", 1.0), ("d2", 0.9)]}
    qrels = {"q1": {"d1": 1, "d2": 3}}

    actual = evaluate_ranked(ranked, qrels, k=2)

    assert 0.0 < actual.ndcg < 1.0
