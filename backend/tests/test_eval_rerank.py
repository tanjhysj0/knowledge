"""评测重排环节单测：覆盖「评测链路能否反映重排影响」这一能力。

历史 baseline 使用直通重排（PassThroughReranker），指标只反映召回质量；
本文件保证：注入重排器后，重排结果确实进入 ranked 与指标，且不注入时
顺序与历史口径保持一致。
"""
import pytest

from app.services.retrieval import RetrievalHit
from eval.datasets import CorpusDoc, EvalDataset, EvalQuery
from eval.metrics import aggregate_metrics, evaluate_query
from eval.runner import build_eval_pipeline, run_queries


class FakeRetriever:
    """固定返回预置命中的检索器替身。"""

    strategy = "dense"

    def __init__(self, hits: list[RetrievalHit]):
        self._hits = hits

    async def retrieve(self, query, document_ids=None, top_k=5):
        return list(self._hits)[:top_k]


class RecordingReranker:
    """整体反转命中的确定性重排器，记录调用入参。"""

    # 与 PassThroughReranker 一致：非 None 占位阻止管线解析真实 LLM。
    _llm = object()

    def __init__(self):
        self.calls: list[tuple[str, list[RetrievalHit]]] = []

    async def rerank(self, question, hits):
        self.calls.append((question, list(hits)))
        return list(reversed(hits))


class PromoteReranker:
    """把指定文档提到首位的重排器，模拟「把证据排到最前」。"""

    _llm = object()

    def __init__(self, document_id: int):
        self._document_id = document_id

    async def rerank(self, question, hits):
        return sorted(hits, key=lambda hit: hit.document_id != self._document_id)


def _hit(document_id: int, score: float) -> RetrievalHit:
    return RetrievalHit(
        document_id=document_id,
        chunk_index=0,
        content=f"doc-{document_id}",
        score=score,
        strategy="dense",
    )


def _dataset() -> EvalDataset:
    """qrels 指向 d2，而召回顺序是 d1 在前，重排可改变命中位置。"""
    return EvalDataset(
        name="rerank-tiny",
        corpus=[CorpusDoc(id="d1", text="a"), CorpusDoc(id="d2", text="b")],
        queries=[EvalQuery(id="q1", text="hello", relevant={"d2": 1})],
    )


async def _run(reranker):
    pipeline = build_eval_pipeline(
        retrievers={"dense": FakeRetriever([_hit(1, 0.9), _hit(2, 0.8)])},
        strategies=["dense"],
        top_k=2,
        fused_top_n=2,
        final_top_n=2,
        reranker=reranker,
    )
    return await run_queries(
        dataset=_dataset(),
        pipeline=pipeline,
        document_to_external={1: "d1", 2: "d2"},
        document_ids=[1, 2],
        k=2,
    )


class TestEvalRerank:
    @pytest.mark.asyncio
    async def test_default_pipeline_keeps_fusion_order(self):
        """不注入重排器时保持融合顺序，与历史 baseline 口径一致。"""
        result = await _run(None)

        assert [doc for doc, _ in result.ranked["q1"]] == ["d1", "d2"]

    @pytest.mark.asyncio
    async def test_reranker_order_reaches_ranked(self):
        """注入重排器后，其输出顺序必须成为最终 ranked 顺序。"""
        result = await _run(RecordingReranker())

        assert [doc for doc, _ in result.ranked["q1"]] == ["d2", "d1"]

    @pytest.mark.asyncio
    async def test_reranker_can_improve_mrr(self):
        """重排把相关文档提到首位时，指标应同步提升（证明评测能测出重排收益）。"""
        dataset = _dataset()
        relevant = dataset.qrels()["q1"]

        def mrr_of(ranked):
            ids = [doc for doc, _ in ranked]
            return aggregate_metrics([evaluate_query(ids, relevant, 2)]).mrr

        baseline = mrr_of((await _run(None)).ranked["q1"])
        improved = mrr_of((await _run(PromoteReranker(2))).ranked["q1"])

        assert baseline == pytest.approx(0.5)
        assert improved == pytest.approx(1.0)

    @pytest.mark.asyncio
    async def test_reranker_receives_fused_candidates(self):
        """重排器收到的应是融合后的候选集合（而非原始单路命中）。"""
        reranker = RecordingReranker()

        await _run(reranker)

        assert len(reranker.calls) == 1
        question, hits = reranker.calls[0]
        assert question == "hello"
        assert [hit.document_id for hit in hits] == [1, 2]
