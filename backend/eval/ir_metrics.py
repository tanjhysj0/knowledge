"""使用 ir_measures 计算检索指标，保持项目报告的数据结构不变。"""
from typing import Dict, Mapping, Sequence, Tuple

from eval.metrics import MetricsSummary, aggregate_metrics


def evaluate_ranked(
    ranked: Mapping[str, Sequence[Tuple[str, float]]],
    qrels: Mapping[str, Mapping[str, int]],
    k: int,
) -> MetricsSummary:
    """计算 Recall/Precision/MRR/nDCG；无 qrels 的 query 不参与均值。"""
    if k <= 0:
        raise ValueError("k 必须为正整数")
    evaluated_qrels = {
        query_id: {doc_id: score for doc_id, score in docs.items() if score > 0}
        for query_id, docs in qrels.items()
    }
    evaluated_qrels = {
        query_id: docs for query_id, docs in evaluated_qrels.items() if docs
    }
    if not evaluated_qrels:
        return aggregate_metrics([])

    try:
        import ir_measures
        from ir_measures import P, RR, Recall, nDCG
    except ImportError as exc:
        raise RuntimeError(
            "缺少 ir_measures 依赖，请先执行 make eval-install"
        ) from exc

    recall_metric = Recall @ k
    precision_metric = P @ k
    mrr_metric = RR @ k
    ndcg_metric = nDCG @ k
    run = {
        query_id: {doc_id: float(score) for doc_id, score in ranked.get(query_id, [])}
        for query_id in evaluated_qrels
    }
    values = ir_measures.calc_aggregate(
        [recall_metric, precision_metric, mrr_metric, ndcg_metric],
        evaluated_qrels,
        run,
    )
    return MetricsSummary(
        count=len(evaluated_qrels),
        recall=float(values[recall_metric]),
        precision=float(values[precision_metric]),
        mrr=float(values[mrr_metric]),
        ndcg=float(values[ndcg_metric]),
    )
