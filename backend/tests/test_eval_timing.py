"""评测时延与可靠性统计单测。"""
import pytest

from eval.timing import aggregate_reliability, summarize_latency
from eval.runner import QueryRunRecord


def test_latency_summary_uses_linear_percentiles():
    summary = summarize_latency([100.0, 200.0, 300.0, 400.0])

    assert summary.sample_count == 4
    assert summary.p50_ms == pytest.approx(250.0)
    assert summary.p95_ms == pytest.approx(385.0)
    assert summary.p99_ms == pytest.approx(397.0)
    assert summary.max_ms == pytest.approx(400.0)


def test_latency_summary_keeps_empty_samples_explicit():
    summary = summarize_latency([])

    assert summary.sample_count == 0
    assert summary.p50_ms is None
    assert summary.p95_ms is None
    assert summary.p99_ms is None
    assert summary.max_ms is None


def test_reliability_counts_success_timeout_and_empty_independently():
    records = [
        QueryRunRecord(query_id="q1", total_ms=100, success=True),
        QueryRunRecord(query_id="q2", total_ms=1000, success=False, timeout=True),
        QueryRunRecord(query_id="q3", total_ms=120, success=True, empty=True),
    ]

    summary = aggregate_reliability(records)

    assert summary.sample_count == 3
    assert summary.success_count == 2
    assert summary.timeout_count == 1
    assert summary.empty_count == 1
    assert summary.success_rate == pytest.approx(2 / 3)
    assert summary.timeout_rate == pytest.approx(1 / 3)
    assert summary.empty_rate == pytest.approx(1 / 3)
