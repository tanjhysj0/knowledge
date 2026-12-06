"""评测报告 schema 与展示单测。"""
from eval.metrics import MetricsSummary
from eval.rag_runner import QualityScores, RagQueryResult, RagRunResult
from eval.report import EvalReport, RagEvalReport
from eval.runner import QueryRunRecord, StrategyRun
from eval.timing import aggregate_reliability, summarize_latency


def _report() -> EvalReport:
    records = {
        "q1": QueryRunRecord(query_id="q1", total_ms=100, success=True),
        "q2": QueryRunRecord(
            query_id="q2", total_ms=200, success=True, empty=True
        ),
    }
    run = StrategyRun(
        name="dense",
        strategies=["dense"],
        summary=MetricsSummary(count=2, recall=1, precision=0.5, mrr=1, ndcg=1),
        ranked={"q1": [("d1", 1.0)], "q2": []},
        elapsed_sec=0.3,
        latency=summarize_latency(record.total_ms for record in records.values()),
        reliability=aggregate_reliability(records.values()),
        records=records,
        cold_start_ms=500,
    )
    return EvalReport(
        dataset="tiny",
        corpus_count=2,
        query_count=2,
        evaluated_query_count=2,
        k=10,
        embedding_provider="http",
        embedding_model="BAAI/bge-m3",
        db_name="knowledge_eval",
        strategies={"dense": run},
    )


def test_report_schema_contains_latency_and_reliability():
    payload = _report().to_dict(save_per_query=True)

    assert payload["schema_version"] == 2
    dense = payload["strategies"]["dense"]
    assert dense["latency"]["sample_count"] == 2
    assert dense["latency"]["p50_ms"] == 150
    assert dense["reliability"]["empty_rate"] == 0.5
    assert dense["cold_start_ms"] == 500
    assert dense["measurements"]["q2"]["empty"] is True


def test_markdown_reports_latency_and_rates():
    markdown = _report().to_markdown()

    assert "P50(ms)" in markdown
    assert "P95(ms)" in markdown
    assert "150.0" in markdown
    assert "50.0%" in markdown
    assert "500.0" in markdown


def _rag_report() -> RagEvalReport:
    successful = RagQueryResult(
        query_id="g1",
        question="谁进贾府？",
        answer="林黛玉",
        reference_answer="林黛玉进贾府。",
        contexts=["林黛玉进贾府"],
        sources=["doc_1"],
        total_ms=1000,
        retrieval_ms=300,
        generation_ms=700,
        ttft_ms=500,
        success=True,
        quality=QualityScores(
            answer_correctness=1.0,
            groundedness=0.8,
            answer_relevance=0.9,
        ),
    )
    timeout = RagQueryResult(
        query_id="g2",
        question="谁被压五行山？",
        answer="",
        reference_answer="孙悟空。",
        contexts=[],
        sources=[],
        total_ms=2000,
        retrieval_ms=None,
        generation_ms=None,
        ttft_ms=None,
        success=False,
        timeout=True,
    )
    return RagEvalReport(
        dataset="tiny",
        corpus_count=2,
        query_count=2,
        top_k=5,
        embedding_provider="http",
        embedding_model="BAAI/bge-m3",
        db_name="knowledge_eval",
        llm_model="real-model",
        judge_model="real-model",
        run=RagRunResult(
            records={"g1": successful, "g2": timeout}, cold_start_ms=1500
        ),
        config={"trulens_db": "eval-results/tiny/trulens.sqlite"},
    )


def test_rag_report_separates_quality_latency_and_missing_samples():
    payload = _rag_report().to_dict(save_per_query=True)

    assert payload["schema_version"] == 2
    assert payload["evaluation_type"] == "rag_end_to_end"
    assert payload["quality"]["answer_correctness"]["mean"] == 1.0
    assert payload["quality"]["answer_correctness"]["sample_count"] == 1
    assert payload["latency"]["total"]["sample_count"] == 2
    assert payload["latency"]["ttft"]["sample_count"] == 1
    assert payload["reliability"]["timeout_rate"] == 0.5
    assert payload["per_query"]["g2"]["quality"]["answer_correctness"] is None


def test_rag_markdown_discloses_quality_and_timeout():
    markdown = _rag_report().to_markdown()

    assert "回答正确性" in markdown
    assert "Groundedness" in markdown
    assert "P50(ms)" in markdown
    assert "超时率" in markdown
    assert "50.0%" in markdown
