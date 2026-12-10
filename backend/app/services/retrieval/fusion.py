"""#66：RRF（Reciprocal Rank Fusion）多路结果融合（纯函数，无外部依赖）。"""
from typing import Dict, Iterable, List

from app.services.retrieval import RetrievalHit

# RRF 平滑常数（经典取值 60）。
RRF_K = 60

# 每路命中内部按 score 降序排列后的归一化打分：rank 越小分越高。
_DEFAULT_WEIGHTS = {
    "dense": 1.0,
    "bm25": 1.0,
    "entity": 1.0,
    "event": 1.0,
    "chapter": 1.0,
    "graph": 1.0,
}


def _dedupe_key(hit: RetrievalHit) -> tuple:
    """#89：去重键包含粒度，不同粒度的同一 chunk 视为独立实体。

    场景级命中与段落级命中代表不同粒度的证据，在 RRF 融合时各自贡献分数。
    """
    return (hit.document_id, hit.chunk_index, hit.granularity or "scene")


def rrf_fusion(
    hit_groups: Dict[str, List[RetrievalHit]],
    top_n: int,
    weights: Dict[str, float] | None = None,
    k: int = RRF_K,
) -> List[RetrievalHit]:
    """按 RRF 合并多路命中并去重。

    :param hit_groups: ``{strategy: hits}``（各路 hits 应按自身分数降序）。
    :param top_n: 融合后保留条数。
    :param weights: 各路权重（缺省 1.0）；未列出的策略按 1.0 计。
    :param k: RRF 平滑常数。

    标准 RRF：同一 (document_id, chunk_index) 被多路命中时**分数累加**，
    仅保留一条记录（``strategy`` 取首次命中者），低分命中携带的
    ``chapter`` 元数据补充到该记录上；融合分数写入 ``score``。
    """
    merged: Dict[tuple, RetrievalHit] = {}
    for strategy, hits in hit_groups.items():
        weight = (weights or _DEFAULT_WEIGHTS).get(strategy, 1.0)
        for rank, hit in enumerate(hits):
            key = _dedupe_key(hit)
            rrf = weight / (k + rank + 1)
            existing = merged.get(key)
            if existing is None:
                hit.score = rrf
                merged[key] = hit
            else:
                # 多路共识累加：这是 RRF 相对「取最强单路」的核心价值。
                existing.score += rrf
                if hit.chapter and not existing.chapter:
                    # 相同 key 命中携带章节线索时补充到已合并记录上。
                    existing.chapter = hit.chapter

    ranked = sorted(merged.values(), key=lambda h: h.score, reverse=True)
    return ranked[:top_n]


def merge_hits(*groups: List[RetrievalHit]) -> List[RetrievalHit]:
    """多组命中按 (document_id, chunk_index) 去重合并，保留最高分。

    供子查询并行探测后的结果合并使用（各子查询的 fused 分数同为 RRF
    量级，直接比较公平）；低分重复命中携带章节线索时补充到高分命中上。
    返回未排序列表，调用方按需排序截断。
    """
    merged: Dict[tuple, RetrievalHit] = {}
    for hits in groups:
        for hit in hits or []:
            key = _dedupe_key(hit)
            existing = merged.get(key)
            if existing is None or hit.score > existing.score:
                merged[key] = hit
            elif hit.chapter and not existing.chapter:
                existing.chapter = hit.chapter
    return list(merged.values())


def normalize_scores(hits: Iterable[RetrievalHit]) -> List[RetrievalHit]:
    """RRF 分数归一化到 [0, 1]（供 evidence 事件展示，分数只用于排序对比）。"""
    result = list(hits)
    if not result:
        return result
    max_score = max(h.score for h in result)
    if max_score <= 0:
        return result
    for hit in result:
        hit.score = hit.score / max_score
    return result
