"""真实 RAG 端到端评测运行器单测；fake 仅用于测试，不进入正式评测。"""
import asyncio
from unittest.mock import patch

import pytest

from eval.datasets import CorpusDoc, EvalDataset, EvalQuery
from eval.rag_runner import (
    QualityScores,
    ensure_real_llm_provider,
    evaluate_rag_dataset,
    run_rag_query,
)


class FakeRagService:
    """模拟真实服务的 aretrieve → answer_stream 调用顺序。"""

    def __init__(self, *, delay=0.0, stream_error=False):
        self.delay = delay
        self.stream_error = stream_error

    async def aretrieve(self, question, document_ids=None, top_k=5):
        await asyncio.sleep(0)
        return [{"document_id": 1, "content": "林黛玉进贾府", "distance": 1.0}]

    async def answer_stream(self, question, document_ids=None, top_k=5):
        await self.aretrieve(question, document_ids, top_k)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.stream_error:
            yield {"chunk": "", "done": True, "sources": [], "error": "LLM 失败"}
            return
        yield {"chunk": "林黛玉", "done": False, "sources": ["doc_1"], "error": None}
        yield {"chunk": "", "done": True, "sources": ["doc_1"], "error": None}


def _query() -> EvalQuery:
    return EvalQuery(
        id="g1",
        text="谁进贾府？",
        relevant={"n1": 1},
        reference_answer="林黛玉进贾府。",
    )


@pytest.mark.asyncio
async def test_streams_real_service_and_records_stage_latencies():
    result = await run_rag_query(
        FakeRagService(), _query(), document_ids=[1], top_k=5, timeout_sec=1
    )

    assert result.answer == "林黛玉"
    assert result.contexts == ["林黛玉进贾府"]
    assert result.sources == ["doc_1"]
    assert result.success is True
    assert result.empty is False
    assert result.total_ms > 0
    assert result.retrieval_ms is not None
    assert result.generation_ms is not None
    assert result.ttft_ms is not None


@pytest.mark.asyncio
async def test_generation_latency_starts_when_retrieval_finishes():
    with patch(
        "eval.rag_runner.time.perf_counter",
        side_effect=[0.0, 1.0, 2.0, 3.0, 5.0],
    ):
        result = await run_rag_query(
            FakeRagService(), _query(), document_ids=[1], top_k=5, timeout_sec=1
        )

    assert result.total_ms == pytest.approx(5000.0)
    assert result.retrieval_ms == pytest.approx(1000.0)
    assert result.generation_ms == pytest.approx(3000.0)
    assert result.ttft_ms == pytest.approx(3000.0)


@pytest.mark.asyncio
async def test_stream_error_is_not_a_successful_answer():
    result = await run_rag_query(
        FakeRagService(stream_error=True),
        _query(),
        document_ids=[1],
        top_k=5,
        timeout_sec=1,
    )

    assert result.success is False
    assert "LLM 失败" in result.error


@pytest.mark.asyncio
async def test_rag_timeout_uses_upper_bound_and_skips_judge():
    result = await run_rag_query(
        FakeRagService(delay=0.05),
        _query(),
        document_ids=[1],
        top_k=5,
        timeout_sec=0.01,
    )

    assert result.success is False
    assert result.timeout is True
    assert result.total_ms == pytest.approx(10.0)


@pytest.mark.asyncio
async def test_dataset_warmup_is_not_scored_or_included_in_samples():
    dataset = EvalDataset(
        name="tiny",
        corpus=[CorpusDoc(id="n1", text="林黛玉进贾府")],
        queries=[_query()],
    )
    services = []

    def service_factory():
        service = FakeRagService()
        services.append(service)
        return service

    class FakeJudge:
        calls = 0

        def evaluate(self, record):
            self.calls += 1
            return QualityScores(
                answer_correctness=1.0,
                groundedness=0.8,
                answer_relevance=0.6,
            )

    judge = FakeJudge()
    result = await evaluate_rag_dataset(
        dataset,
        document_ids=[1],
        service_factory=service_factory,
        judge=judge,
        top_k=5,
        timeout_sec=1,
        warmup=1,
    )

    assert len(services) == 2
    assert judge.calls == 1
    assert result.cold_start_ms is not None
    assert list(result.records) == ["g1"]
    assert result.quality.answer_correctness.mean == pytest.approx(1.0)
    assert result.quality.answer_relevance.sample_count == 1


def test_mock_llm_is_forbidden_for_formal_rag_eval():
    from app.services.mock_llm import MockLLMProvider

    with pytest.raises(RuntimeError, match="MockLLM"):
        ensure_real_llm_provider(MockLLMProvider())
