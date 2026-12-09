"""检索层评测 runner：复用真实混合检索管线，但注入无 LLM 组件。

评测只关心检索质量，因此：

- ``StaticQueryPlanner``：不做 LLM 查询规划，直接把原问题作为唯一子查询；
- ``PassThroughReranker``：不做 LLM 重排，保留 RRF 融合顺序；
- ``NoOpEvidenceAgent``：不跑证据循环，直接返回融合后的证据包。

这三个组件都带一个非 ``None`` 的 ``_llm`` 占位属性，避免管线在调用时
触发真实 LLM 工厂解析。
"""
import asyncio
import time
from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from app.services.retrieval.embedding_plan import EmbeddingProfileResolutionError
from app.services.retrieval.evidence import EvidencePack
from app.services.retrieval.pipeline import HybridRetrievalPipeline
from app.services.retrieval.planner import QueryPlan
from eval.datasets import EvalDataset
from eval.ir_metrics import evaluate_ranked
from eval.metrics import MetricsSummary
from eval.timing import (
    LatencySummary,
    ReliabilitySummary,
    aggregate_reliability,
    summarize_latency,
)


@dataclass(frozen=True)
class QueryRunRecord:
    """单次正式检索的时延与执行状态。"""

    query_id: str
    total_ms: float
    success: bool
    timeout: bool = False
    empty: bool = False
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, object]:
        return {
            "query_id": self.query_id,
            "total_ms": self.total_ms,
            "success": self.success,
            "timeout": self.timeout,
            "empty": self.empty,
            "error": self.error,
        }


@dataclass
class RunQueriesResult:
    """所有 query 的排序结果与未映射命中数。"""

    ranked: Dict[str, List[Tuple[str, float]]] = field(default_factory=dict)
    records: Dict[str, QueryRunRecord] = field(default_factory=dict)
    cold_start_ms: Optional[float] = None
    unmapped: int = 0


@dataclass
class StrategyRun:
    """单个策略组合的评测结果。"""

    name: str
    strategies: List[str]
    summary: MetricsSummary
    ranked: Dict[str, List[Tuple[str, float]]]
    elapsed_sec: float
    latency: LatencySummary
    reliability: ReliabilitySummary
    records: Dict[str, QueryRunRecord] = field(default_factory=dict)
    cold_start_ms: Optional[float] = None
    unmapped: int = 0


class StaticQueryPlanner:
    """固定计划的 planner：原问题单子查询 + 指定策略集合。"""

    def __init__(self, strategies: Sequence[str]):
        self._strategies = list(strategies)
        self._llm = object()  # 占位：阻止管线解析真实 LLM

    async def plan(
        self, question: str, history: Optional[List[Dict[str, str]]] = None
    ) -> QueryPlan:
        return QueryPlan(
            sub_queries=[question],
            strategies=list(self._strategies),
        )


class PassThroughReranker:
    """直通重排器：原样返回融合结果。"""

    _llm = object()

    async def rerank(self, question: str, hits):
        return hits


class NoOpEvidenceAgent:
    """空证据代理：不判断、不补充检索，直接返回证据包。"""

    _llm = object()

    async def run(
        self,
        question: str,
        plan: QueryPlan,
        document_ids: List[int],
        evidence,
    ) -> EvidencePack:
        return EvidencePack(hits=list(evidence))


def build_eval_pipeline(
    retrievers: Mapping[str, object],
    strategies: Sequence[str],
    *,
    top_k: int,
    fused_top_n: int,
    final_top_n: Optional[int] = None,
    reranker: Optional[object] = None,
    planner: Optional[object] = None,
    evidence_loop: bool = False,
    diversity_lambda: Optional[float] = None,
) -> HybridRetrievalPipeline:
    """组装评测专用管线（默认不调用 LLM）。

    ``reranker`` 缺省为直通（保留 RRF 融合顺序）；传入真实重排器即可评测
    重排环节对检索指标的影响。

    ``planner`` 缺省为 :class:`StaticQueryPlanner`（原问题单查询，历史口径）；
    传入真实 ``QueryPlanner`` 即评测查询规划环节。

    ``evidence_loop`` 为 ``True`` 时不注入空代理，让管线按线上逻辑自建
    :class:`~app.services.retrieval.agent.EvidenceAgent`（补充检索复用管线
    自身的并行检索入口），从而评测证据循环。
    """
    names = list(dict.fromkeys(strategies))
    if not names:
        raise ValueError("至少需要一个检索策略")
    selected = dict(retrievers)
    for retriever in selected.values():
        # Dense/BM25 默认吞异常保障线上降级，评测时改为上抛真实错误。
        if hasattr(retriever, "strict"):
            retriever.strict = True
    return HybridRetrievalPipeline(
        retrievers=selected,
        planner=planner if planner is not None else StaticQueryPlanner(names),
        reranker=reranker if reranker is not None else PassThroughReranker(),
        # agent=None 时管线自建真实证据循环（绑定自身检索入口）。
        agent=None if evidence_loop else NoOpEvidenceAgent(),
        top_k=top_k,
        fused_top_n=fused_top_n,
        final_top_n=final_top_n,
        strategies=names,
        strict=True,
        diversity_lambda=diversity_lambda,
    )


def build_eval_retrievers(
    strategy_names: Sequence[str],
    available: Optional[Mapping[str, object]] = None,
) -> Dict[str, object]:
    """按名称取检索器；``available`` 可注入（单测避免加载 embedding 模型）。

    dense 检索走与线上完全相同的业务路径 ``resolve_query_embedding_plan``：
    按文档记录的 ``embedding_profile_id`` 解析同款模型，保证建索引与检索
    模型一致；strict 模式下配置失效会抛异常停止评测。
    """
    names = list(dict.fromkeys(strategy_names))
    if not names:
        raise ValueError("至少需要一个检索策略")
    if available is None:
        from app.services.retrieval.assembly import build_retrievers

        # 只构造本次评测需要的策略，避免 BM25-only 场景无谓加载 embedding。
        available = build_retrievers(only=names)
    missing = [name for name in names if name not in available]
    if missing:
        raise ValueError(f"检索策略不可用: {', '.join(missing)}")
    return {name: available[name] for name in names}


async def run_queries(  # noqa: C901, PLR0913  串行检索含预热/超时/降级分支，参数为编排所需
    dataset: EvalDataset,
    pipeline: HybridRetrievalPipeline,
    document_to_external: Mapping[int, str],
    document_ids: Optional[Sequence[int]],
    k: int,
    *,
    timeout_sec: Optional[float] = None,
    warmup: int = 0,
) -> RunQueriesResult:
    """串行执行检索；预热不计入正式分布，单条失败转为空排序。"""
    if k <= 0:
        raise ValueError("k 必须为正整数")
    if timeout_sec is not None and timeout_sec <= 0:
        raise ValueError("timeout_sec 必须为正数")
    if warmup < 0:
        raise ValueError("warmup 不能为负数")

    scope = list(document_ids) if document_ids else []
    # 外部 id → 内部 document_id：query 自带 scope 时按书收窄检索范围。
    external_to_document = {
        external: internal for internal, external in document_to_external.items()
    }
    result = RunQueriesResult()

    def query_scope(query) -> List[int]:
        if not query.scope:
            return scope
        resolved = [
            external_to_document[external]
            for external in query.scope
            if external in external_to_document
        ]
        if not resolved:
            raise ValueError(f"query {query.id} 的 scope 没有对应的已入库文档")
        return resolved

    async def execute(query) -> Tuple[List[Tuple[str, float]], QueryRunRecord, int]:
        started = time.perf_counter()
        operation = None
        try:
            query_document_ids = query_scope(query)
            if timeout_sec is not None:
                # shield 保留底层任务；超时后先排空执行器线程，再启动下一条。
                operation = asyncio.create_task(
                    pipeline.retrieve(query.text, query_document_ids)
                )
                pack = await asyncio.wait_for(
                    asyncio.shield(operation), timeout=timeout_sec
                )
            else:
                pack = await pipeline.retrieve(query.text, query_document_ids)
        except asyncio.TimeoutError:
            if operation is not None:
                await asyncio.gather(operation, return_exceptions=True)
            return [], QueryRunRecord(
                query_id=query.id,
                total_ms=float(timeout_sec) * 1000,
                success=False,
                timeout=True,
                empty=True,
                error="检索超时；已等待底层任务结束",
            ), 0
        except EmbeddingProfileResolutionError:
            # 词嵌入配置失效：建索引与检索模型已不一致，继续评测无意义，
            # 直接向上抛出让 CLI 停止整个测试（非单条失败）。
            raise
        except Exception as exc:  # noqa: BLE001 — 单条失败不能中断整批评测
            return [], QueryRunRecord(
                query_id=query.id,
                total_ms=(time.perf_counter() - started) * 1000,
                success=False,
                empty=True,
                error=f"{type(exc).__name__}: {exc}",
            ), 0

        seen = set()
        ranked: List[Tuple[str, float]] = []
        unmapped = 0
        for hit in pack.hits:
            external_id = document_to_external.get(hit.document_id)
            if external_id is None:
                unmapped += 1
                continue
            if external_id in seen:
                continue
            seen.add(external_id)
            ranked.append((external_id, float(hit.score)))
        ranked = ranked[:k]
        return ranked, QueryRunRecord(
            query_id=query.id,
            total_ms=(time.perf_counter() - started) * 1000,
            success=True,
            empty=not ranked,
        ), unmapped

    for query in dataset.queries[:warmup]:
        _, record, _ = await execute(query)
        if result.cold_start_ms is None:
            result.cold_start_ms = record.total_ms

    for query in dataset.queries:
        ranked, record, unmapped = await execute(query)
        result.ranked[query.id] = ranked
        result.records[query.id] = record
        result.unmapped += unmapped

    return result


async def evaluate_dataset(  # noqa: PLR0913  多策略组合评测编排参数较多
    dataset: EvalDataset,
    document_to_external: Mapping[int, str],
    document_ids: Optional[Sequence[int]],
    strategy_sets: Sequence[Sequence[str]],
    k: int,
    *,
    retrieval_top_k: Optional[int] = None,
    fused_top_n: Optional[int] = None,
    final_top_n: Optional[int] = None,
    reranker: Optional[object] = None,
    planner: Optional[object] = None,
    evidence_loop: bool = False,
    diversity_lambda: Optional[float] = None,
    timeout_sec: Optional[float] = None,
    warmup: int = 0,
) -> Dict[str, StrategyRun]:
    """对多个策略组合分别跑检索并计算指标。

    ``planner`` / ``evidence_loop`` 透传给 :func:`build_eval_pipeline`，
    用于把查询规划与证据循环纳入评测口径。
    """
    if k <= 0:
        raise ValueError("k 必须为正整数")
    groups = [list(group) for group in strategy_sets if group]
    if not groups:
        raise ValueError("至少需要一个策略组合")

    top_k = retrieval_top_k if retrieval_top_k is not None else k
    fused = fused_top_n if fused_top_n is not None else k
    final = final_top_n if final_top_n is not None else None
    if top_k < k:
        raise ValueError("retrieval_top_k 不能小于 k")
    if fused < k:
        raise ValueError("fused_top_n 不能小于 k")
    if final is not None and final < k:
        raise ValueError("final_top_n 不能小于 k")

    all_names = list(dict.fromkeys(name for group in groups for name in group))
    retrievers = build_eval_retrievers(all_names)
    results: Dict[str, StrategyRun] = {}

    for group in groups:
        name = "+".join(group)
        pipeline = build_eval_pipeline(
            retrievers,
            group,
            top_k=top_k,
            fused_top_n=fused,
            final_top_n=final,
            reranker=reranker,
            planner=planner,
            evidence_loop=evidence_loop,
            diversity_lambda=diversity_lambda,
        )
        started = time.perf_counter()
        run = await run_queries(
            dataset,
            pipeline,
            document_to_external,
            document_ids,
            k,
            timeout_sec=timeout_sec,
            warmup=warmup,
        )
        elapsed = time.perf_counter() - started

        results[name] = StrategyRun(
            name=name,
            strategies=group,
            summary=evaluate_ranked(run.ranked, dataset.qrels(), k),
            ranked=run.ranked,
            elapsed_sec=elapsed,
            latency=summarize_latency(
                record.total_ms for record in run.records.values()
            ),
            reliability=aggregate_reliability(run.records.values()),
            records=run.records,
            cold_start_ms=run.cold_start_ms,
            unmapped=run.unmapped,
        )

    return results
