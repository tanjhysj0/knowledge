"""真实 RAGService 流式端到端评测；计时包装只存在于评测进程。"""
import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from eval.datasets import EvalDataset, EvalQuery
from eval.timing import (
    LatencySummary,
    ReliabilitySummary,
    aggregate_reliability,
    summarize_latency,
)


def ensure_real_llm_provider(provider: Any) -> None:
    """正式端到端评测禁止使用 E2E MockLLMProvider。"""
    if provider.__class__.__name__ == "MockLLMProvider":
        raise RuntimeError("正式 RAG 评测禁止 MockLLMProvider")


@dataclass
class QualityScores:
    """单条回答的三项归一化评分；失败或缺标注保持 ``None``。"""

    answer_correctness: Optional[float] = None
    groundedness: Optional[float] = None
    answer_relevance: Optional[float] = None
    errors: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "answer_correctness": self.answer_correctness,
            "groundedness": self.groundedness,
            "answer_relevance": self.answer_relevance,
            "errors": dict(self.errors),
        }


@dataclass(frozen=True)
class ScoreSummary:
    """只对实际取得的评分求均值，缺失评分不补零。"""

    sample_count: int
    mean: Optional[float]

    def to_dict(self) -> Dict[str, Any]:
        return {"sample_count": self.sample_count, "mean": self.mean}


@dataclass(frozen=True)
class QualitySummary:
    answer_correctness: ScoreSummary
    groundedness: ScoreSummary
    answer_relevance: ScoreSummary

    def to_dict(self) -> Dict[str, Any]:
        return {
            "answer_correctness": self.answer_correctness.to_dict(),
            "groundedness": self.groundedness.to_dict(),
            "answer_relevance": self.answer_relevance.to_dict(),
        }


@dataclass
class RagQueryResult:
    """一条真实流式 RAG 请求的回答、上下文、时延和质量。"""

    query_id: str
    question: str
    answer: str
    reference_answer: Optional[str]
    contexts: List[str]
    sources: List[str]
    total_ms: float
    retrieval_ms: Optional[float]
    generation_ms: Optional[float]
    ttft_ms: Optional[float]
    success: bool
    timeout: bool = False
    error: Optional[str] = None
    quality: QualityScores = field(default_factory=QualityScores)

    @property
    def empty(self) -> bool:
        return not self.answer.strip()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "query_id": self.query_id,
            "question": self.question,
            "answer": self.answer,
            "reference_answer": self.reference_answer,
            "contexts": list(self.contexts),
            "sources": list(self.sources),
            "timing_ms": {
                "total": self.total_ms,
                "retrieval": self.retrieval_ms,
                "generation": self.generation_ms,
                "ttft": self.ttft_ms,
            },
            "success": self.success,
            "timeout": self.timeout,
            "empty_answer": self.empty,
            "error": self.error,
            "quality": self.quality.to_dict(),
        }


@dataclass
class RagRunResult:
    """一组正式 RAG 请求；预热记录只保留首次冷启动时延。"""

    records: Dict[str, RagQueryResult]
    cold_start_ms: Optional[float] = None

    @property
    def latency(self) -> LatencySummary:
        return summarize_latency(record.total_ms for record in self.records.values())

    @property
    def reliability(self) -> ReliabilitySummary:
        return aggregate_reliability(self.records.values())

    @property
    def quality(self) -> QualitySummary:
        return aggregate_quality(self.records.values())


def _score_summary(values: Sequence[Optional[float]]) -> ScoreSummary:
    available = [float(value) for value in values if value is not None]
    return ScoreSummary(
        sample_count=len(available),
        mean=sum(available) / len(available) if available else None,
    )


def aggregate_quality(records: Sequence[RagQueryResult]) -> QualitySummary:
    items = list(records)
    return QualitySummary(
        answer_correctness=_score_summary(
            [item.quality.answer_correctness for item in items]
        ),
        groundedness=_score_summary([item.quality.groundedness for item in items]),
        answer_relevance=_score_summary(
            [item.quality.answer_relevance for item in items]
        ),
    )


async def run_rag_query(  # noqa: C901  流式回答分阶段计时，分支集中不宜拆分
    service: Any,
    query: EvalQuery,
    *,
    document_ids: Sequence[int],
    top_k: int,
    timeout_sec: float,
) -> RagQueryResult:
    """消费真实流式回答，并在不重复检索的前提下拆分各阶段时延。"""
    if timeout_sec <= 0:
        raise ValueError("timeout_sec 必须为正数")

    started = time.perf_counter()
    contexts: List[str] = []
    sources: List[str] = []
    chunks: List[str] = []
    retrieval_ms: Optional[float] = None
    ttft_ms: Optional[float] = None
    generation_started_at: Optional[float] = None
    original_aretrieve = service.aretrieve

    async def timed_aretrieve(*args, **kwargs):
        nonlocal retrieval_ms, generation_started_at
        retrieval_started = time.perf_counter()
        hits = await original_aretrieve(*args, **kwargs)
        generation_started_at = time.perf_counter()
        retrieval_ms = (generation_started_at - retrieval_started) * 1000
        contexts[:] = [str(hit.get("content", "")) for hit in hits or []]
        return hits

    async def consume() -> None:
        nonlocal ttft_ms, sources
        async for event in service.answer_stream(
            query.text, document_ids=list(document_ids), top_k=top_k
        ):
            if event.get("error"):
                raise RuntimeError(str(event["error"]))
            chunk = event.get("chunk") or ""
            if chunk:
                if ttft_ms is None:
                    ttft_ms = (time.perf_counter() - started) * 1000
                chunks.append(str(chunk))
            if event.get("sources") is not None:
                sources = list(event.get("sources") or [])

    timeout = False
    error: Optional[str] = None
    success = True
    service.aretrieve = timed_aretrieve
    try:
        await asyncio.wait_for(consume(), timeout=timeout_sec)
    except asyncio.TimeoutError:
        timeout = True
        success = False
        error = "端到端请求超时"
    except Exception as exc:  # noqa: BLE001 — 单条失败不中断整批评测
        success = False
        error = f"{type(exc).__name__}: {exc}"
    finally:
        service.aretrieve = original_aretrieve

    total_ms = (
        timeout_sec * 1000 if timeout else (time.perf_counter() - started) * 1000
    )
    generation_ms = (
        max(0.0, total_ms - (generation_started_at - started) * 1000)
        if generation_started_at is not None
        else None
    )
    return RagQueryResult(
        query_id=query.id,
        question=query.text,
        answer="".join(chunks),
        reference_answer=query.reference_answer,
        contexts=contexts,
        sources=sources,
        total_ms=total_ms,
        retrieval_ms=retrieval_ms,
        generation_ms=generation_ms,
        ttft_ms=ttft_ms,
        success=success,
        timeout=timeout,
        error=error,
    )


def _query_document_ids(
    query: EvalQuery,
    document_ids: Sequence[int],
    external_to_document: Optional[Mapping[str, int]],
) -> List[int]:
    """query 自带 scope 时收窄到该书文档；缺省沿用整次评测的检索范围。"""
    if not query.scope or external_to_document is None:
        return list(document_ids)
    resolved = [
        external_to_document[external]
        for external in query.scope
        if external in external_to_document
    ]
    if not resolved:
        raise ValueError(f"query {query.id} 的 scope 没有对应的已入库文档")
    return resolved


async def evaluate_rag_dataset(  # noqa: PLR0913  评测编排参数较多，集中传参更清晰
    dataset: EvalDataset,
    *,
    document_ids: Sequence[int],
    service_factory: Callable[[], Any],
    judge: Any,
    top_k: int,
    timeout_sec: float,
    warmup: int = 1,
    external_to_document: Optional[Mapping[str, int]] = None,
) -> RagRunResult:
    """串行执行预热与正式请求；只有成功请求进入 LLM 评审。"""
    if warmup < 0:
        raise ValueError("warmup 不能为负数")

    cold_start_ms: Optional[float] = None
    for query in dataset.queries[:warmup]:
        record = await run_rag_query(
            service_factory(),
            query,
            document_ids=_query_document_ids(query, document_ids, external_to_document),
            top_k=top_k,
            timeout_sec=timeout_sec,
        )
        if cold_start_ms is None:
            cold_start_ms = record.total_ms

    records: Dict[str, RagQueryResult] = {}
    for query in dataset.queries:
        record = await run_rag_query(
            service_factory(),
            query,
            document_ids=_query_document_ids(query, document_ids, external_to_document),
            top_k=top_k,
            timeout_sec=timeout_sec,
        )
        if record.success:
            try:
                record.quality = judge.evaluate(record)
            except Exception as exc:  # noqa: BLE001 — 评审失败不等于质量 0 分
                record.quality = QualityScores(
                    errors={"trulens": f"{type(exc).__name__}: {exc}"}
                )
        records[query.id] = record
    return RagRunResult(records=records, cold_start_ms=cold_start_ms)
