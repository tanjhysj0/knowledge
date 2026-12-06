"""检索评测指标：Recall@k / Precision@k / MRR@k / nDCG@k（纯函数，无第三方依赖）。"""
import math
from dataclasses import dataclass
from typing import Dict, Iterable, List, Mapping, Sequence, Union

# 相关文档映射：``{doc_id: relevance}``；也接受 ``[doc_id, ...]`` 形式。
RelevanceInput = Union[Mapping[str, int], Iterable[str]]


@dataclass(frozen=True)
class QueryMetrics:
    """单条 query 的评测指标。"""

    recall: float
    precision: float
    mrr: float
    ndcg: float


@dataclass(frozen=True)
class MetricsSummary:
    """多条 query 的指标均值。"""

    count: int
    recall: float
    precision: float
    mrr: float
    ndcg: float

    def to_dict(self) -> Dict[str, float]:
        return {
            "count": self.count,
            "recall": self.recall,
            "precision": self.precision,
            "mrr": self.mrr,
            "ndcg": self.ndcg,
        }


def _validate_k(k: int) -> None:
    if k <= 0:
        raise ValueError("k 必须为正整数")


def _normalize_relevant(relevant: RelevanceInput) -> Dict[str, int]:
    """统一为 ``{doc_id: 正整数相关度}``；相关度 <= 0 视为不相关。"""
    if isinstance(relevant, Mapping):
        result: Dict[str, int] = {}
        for doc_id, score in relevant.items():
            value = int(score)
            if value > 0:
                result[str(doc_id)] = value
        return result
    return {str(doc_id): 1 for doc_id in relevant}


def _dedupe(ranked_ids: Sequence[str]) -> List[str]:
    """按首次出现顺序去重（同一文档可能被多路检索重复返回）。"""
    seen = set()
    result: List[str] = []
    for doc_id in ranked_ids:
        key = str(doc_id)
        if key in seen:
            continue
        seen.add(key)
        result.append(key)
    return result


def recall_at_k(ranked_ids: Sequence[str], relevant: RelevanceInput, k: int) -> float:
    """Recall@k：top-k 命中的相关文档数 / 全部相关文档数。"""
    _validate_k(k)
    relevant_map = _normalize_relevant(relevant)
    if not relevant_map:
        return 0.0
    top_k = _dedupe(ranked_ids)[:k]
    hits = sum(1 for doc_id in top_k if doc_id in relevant_map)
    return hits / len(relevant_map)


def precision_at_k(
    ranked_ids: Sequence[str], relevant: RelevanceInput, k: int
) -> float:
    """Precision@k：top-k 命中的相关文档数 / k。"""
    _validate_k(k)
    relevant_map = _normalize_relevant(relevant)
    if not relevant_map:
        return 0.0
    top_k = _dedupe(ranked_ids)[:k]
    hits = sum(1 for doc_id in top_k if doc_id in relevant_map)
    return hits / k


def mrr_at_k(ranked_ids: Sequence[str], relevant: RelevanceInput, k: int) -> float:
    """MRR@k：第一个相关文档排名的倒数；top-k 内无相关文档返回 0。"""
    _validate_k(k)
    relevant_map = _normalize_relevant(relevant)
    if not relevant_map:
        return 0.0
    for rank, doc_id in enumerate(_dedupe(ranked_ids)[:k], start=1):
        if doc_id in relevant_map:
            return 1.0 / rank
    return 0.0


def _dcg(gains: Sequence[int]) -> float:
    """折损累计增益：``sum((2^rel - 1) / log2(rank + 1))``，rank 从 1 开始。"""
    return sum(
        (2 ** gain - 1) / math.log2(index + 2)
        for index, gain in enumerate(gains)
    )


def ndcg_at_k(ranked_ids: Sequence[str], relevant: RelevanceInput, k: int) -> float:
    """nDCG@k：按 graded relevance 计算折损增益并除以理想排序的 IDCG。"""
    _validate_k(k)
    relevant_map = _normalize_relevant(relevant)
    if not relevant_map:
        return 0.0

    top_k = _dedupe(ranked_ids)[:k]
    gains = [relevant_map.get(doc_id, 0) for doc_id in top_k]
    ideal_gains = sorted(relevant_map.values(), reverse=True)[:k]
    ideal = _dcg(ideal_gains)
    if ideal <= 0:
        return 0.0
    return _dcg(gains) / ideal


def evaluate_query(
    ranked_ids: Sequence[str], relevant: RelevanceInput, k: int
) -> QueryMetrics | None:
    """单条 query 评测；没有相关标注时返回 ``None``（由调用方跳过）。"""
    if not _normalize_relevant(relevant):
        return None
    return QueryMetrics(
        recall=recall_at_k(ranked_ids, relevant, k),
        precision=precision_at_k(ranked_ids, relevant, k),
        mrr=mrr_at_k(ranked_ids, relevant, k),
        ndcg=ndcg_at_k(ranked_ids, relevant, k),
    )


def aggregate_metrics(rows: Iterable[QueryMetrics]) -> MetricsSummary:
    """对多条 query 的指标取算术平均；空输入返回全 0。"""
    items = list(rows)
    if not items:
        return MetricsSummary(count=0, recall=0.0, precision=0.0, mrr=0.0, ndcg=0.0)
    count = len(items)
    return MetricsSummary(
        count=count,
        recall=sum(row.recall for row in items) / count,
        precision=sum(row.precision for row in items) / count,
        mrr=sum(row.mrr for row in items) / count,
        ndcg=sum(row.ndcg for row in items) / count,
    )
