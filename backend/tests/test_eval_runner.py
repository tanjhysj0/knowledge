"""评测检索 runner 单测：静态 planner、直通 reranker、空 agent 与外部 id 映射。"""
import asyncio
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from app.services.retrieval import RetrievalHit
from app.services.retrieval.bm25 import BM25Retriever
from app.services.retrieval.dense import DenseRetriever
from app.services.retrieval.evidence import EvidencePack
from eval.datasets import CorpusDoc, EvalDataset, EvalQuery
from eval.runner import (
    NoOpEvidenceAgent,
    PassThroughReranker,
    StaticQueryPlanner,
    build_eval_pipeline,
    build_eval_retrievers,
    run_queries,
)


class FakeRetriever:
    """固定返回预置命中的检索器替身。"""

    def __init__(self, strategy: str, hits_by_query: dict[str, list[RetrievalHit]]):
        self.strategy = strategy
        self._hits = hits_by_query
        self.calls: list[tuple[str, list[int] | None, int]] = []

    async def retrieve(self, query, document_ids=None, top_k=5):
        self.calls.append((query, document_ids, top_k))
        return list(self._hits.get(query, []))[:top_k]


def _hit(document_id: int, score: float, chunk_index: int = 0) -> RetrievalHit:
    return RetrievalHit(
        document_id=document_id,
        chunk_index=chunk_index,
        content=f"doc-{document_id}",
        score=score,
        strategy="dense",
    )


def _dataset() -> EvalDataset:
    return EvalDataset(
        name="tiny",
        corpus=[CorpusDoc(id="d1", text="a"), CorpusDoc(id="d2", text="b")],
        queries=[EvalQuery(id="q1", text="hello", relevant={"d1": 1})],
    )


def _pipeline(retriever: FakeRetriever, k: int = 5):
    return build_eval_pipeline(
        retrievers={retriever.strategy: retriever},
        strategies=[retriever.strategy],
        top_k=k,
        fused_top_n=k,
    )


class TestStaticComponents:
    @pytest.mark.asyncio
    async def test_static_planner_uses_question_and_strategies(self):
        planner = StaticQueryPlanner(["dense", "bm25"])

        plan = await planner.plan("hello")

        assert plan.sub_queries == ["hello"]
        assert plan.strategies == ["dense", "bm25"]

    @pytest.mark.asyncio
    async def test_pass_through_reranker_keeps_order(self):
        hits = [_hit(1, 0.9), _hit(2, 0.8)]

        assert await PassThroughReranker().rerank("q", hits) == hits

    @pytest.mark.asyncio
    async def test_noop_agent_returns_evidence(self):
        hits = [_hit(1, 0.9)]
        plan = await StaticQueryPlanner(["dense"]).plan("q")

        pack = await NoOpEvidenceAgent().run("q", plan, [1], hits)

        assert pack.hits == hits


class TestRunQueries:
    @pytest.mark.asyncio
    async def test_maps_document_ids_to_external_ids(self):
        retriever = FakeRetriever("dense", {"hello": [_hit(2, 0.9), _hit(1, 0.8)]})
        pipeline = _pipeline(retriever)

        result = await run_queries(
            dataset=_dataset(),
            pipeline=pipeline,
            document_to_external={1: "d1", 2: "d2"},
            document_ids=[1, 2],
            k=5,
        )

        assert [doc_id for doc_id, _ in result.ranked["q1"]] == ["d2", "d1"]
        assert result.unmapped == 0
        assert result.records["q1"].success is True
        assert result.records["q1"].total_ms >= 0
        assert result.cold_start_ms is None
        assert retriever.calls == [("hello", [1, 2], 5)]

    @pytest.mark.asyncio
    async def test_query_scope_narrows_retrieval_range(self):
        """query 自带 scope 时只在那批文档内检索（多书数据集按书限定）。"""
        retriever = FakeRetriever("dense", {"hello": [_hit(2, 0.9)]})
        pipeline = _pipeline(retriever)
        dataset = EvalDataset(
            name="multi",
            corpus=[
                CorpusDoc(id="b1-p1", text="a"),
                CorpusDoc(id="b2-p1", text="b"),
            ],
            queries=[
                EvalQuery(
                    id="q1",
                    text="hello",
                    relevant={"b2-p1": 1},
                    scope=["b2-p1"],
                )
            ],
        )

        result = await run_queries(
            dataset=dataset,
            pipeline=pipeline,
            document_to_external={1: "b1-p1", 2: "b2-p1"},
            document_ids=[1, 2],
            k=5,
        )

        assert retriever.calls == [("hello", [2], 5)]
        assert result.records["q1"].success is True

    @pytest.mark.asyncio
    async def test_dedupes_and_truncates(self):
        retriever = FakeRetriever(
            "dense",
            {"hello": [_hit(1, 0.9), _hit(1, 0.8), _hit(2, 0.7)]},
        )
        pipeline = _pipeline(retriever)

        result = await run_queries(
            dataset=_dataset(),
            pipeline=pipeline,
            document_to_external={1: "d1", 2: "d2"},
            document_ids=[1, 2],
            k=1,
        )

        assert [doc_id for doc_id, _ in result.ranked["q1"]] == ["d1"]

    @pytest.mark.asyncio
    async def test_skips_hits_outside_manifest(self):
        retriever = FakeRetriever("dense", {"hello": [_hit(99, 0.9), _hit(1, 0.8)]})
        pipeline = _pipeline(retriever)

        result = await run_queries(
            dataset=_dataset(),
            pipeline=pipeline,
            document_to_external={1: "d1"},
            document_ids=None,
            k=5,
        )

        assert [doc_id for doc_id, _ in result.ranked["q1"]] == ["d1"]
        assert result.unmapped == 1

    @pytest.mark.asyncio
    async def test_failure_becomes_empty_ranking_and_failed_record(self):
        class FailingPipeline:
            async def retrieve(self, question, document_ids):
                raise RuntimeError("boom")

        result = await run_queries(
            dataset=_dataset(),
            pipeline=FailingPipeline(),
            document_to_external={1: "d1"},
            document_ids=[1],
            k=5,
        )

        assert result.ranked["q1"] == []
        assert result.records["q1"].success is False
        assert result.records["q1"].timeout is False
        assert result.records["q1"].empty is True
        assert "boom" in result.records["q1"].error

    @pytest.mark.asyncio
    async def test_dense_dependency_failure_is_not_reported_as_success(self):
        retriever = DenseRetriever(vector_store=MagicMock())
        pipeline = _pipeline(retriever)

        # 检索侧 provider 由 embedding_plan 解析（按小说词嵌入配置）；
        # 计划解析（数据库）失败后不再降级全局模型，异常必须向上暴露，
        # 不能被记录成“成功但空结果”。
        with patch(
            "app.services.retrieval.embedding_plan.get_session_maker",
            side_effect=RuntimeError("db down"),
        ), patch(
            "app.services.retrieval.embedding_plan.get_embedding_provider",
            side_effect=RuntimeError("embedding down"),
        ):
            result = await run_queries(
                dataset=_dataset(),
                pipeline=pipeline,
                document_to_external={1: "d1"},
                document_ids=[1],
                k=5,
            )

        assert result.records["q1"].success is False
        assert "db down" in result.records["q1"].error

    @pytest.mark.asyncio
    async def test_bm25_dependency_failure_is_not_reported_as_success(self):
        def broken_factory():
            raise RuntimeError("bm25 database down")

        pipeline = _pipeline(BM25Retriever(session_factory=broken_factory))

        result = await run_queries(
            dataset=_dataset(),
            pipeline=pipeline,
            document_to_external={1: "d1"},
            document_ids=[1],
            k=5,
        )

        assert result.records["q1"].success is False
        assert "bm25 database down" in result.records["q1"].error

    @pytest.mark.asyncio
    async def test_timeout_drains_worker_before_starting_next_query(self):
        active = 0
        max_active = 0
        lock = threading.Lock()

        def blocking_retrieve():
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
            try:
                time.sleep(0.1)
                return EvidencePack(hits=[])
            finally:
                with lock:
                    active -= 1

        class BlockingPipeline:
            async def retrieve(self, question, document_ids):
                loop = asyncio.get_running_loop()
                return await loop.run_in_executor(None, blocking_retrieve)

        dataset = _dataset()
        dataset.queries.append(
            EvalQuery(id="q2", text="second", relevant={"d1": 1})
        )

        result = await run_queries(
            dataset=dataset,
            pipeline=BlockingPipeline(),
            document_to_external={1: "d1"},
            document_ids=[1],
            k=5,
            timeout_sec=0.01,
        )

        assert all(record.timeout for record in result.records.values())
        assert max_active == 1

    @pytest.mark.asyncio
    async def test_timeout_uses_configured_upper_bound(self):
        class SlowPipeline:
            async def retrieve(self, question, document_ids):
                import asyncio
                await asyncio.sleep(0.05)

        result = await run_queries(
            dataset=_dataset(),
            pipeline=SlowPipeline(),
            document_to_external={1: "d1"},
            document_ids=[1],
            k=5,
            timeout_sec=0.01,
        )

        assert result.ranked["q1"] == []
        assert result.records["q1"].timeout is True
        assert result.records["q1"].success is False
        assert result.records["q1"].total_ms == pytest.approx(10.0)

    @pytest.mark.asyncio
    async def test_warmup_is_separate_from_measured_queries(self):
        retriever = FakeRetriever("dense", {"hello": [_hit(1, 0.9)]})
        pipeline = _pipeline(retriever)

        result = await run_queries(
            dataset=_dataset(),
            pipeline=pipeline,
            document_to_external={1: "d1"},
            document_ids=[1],
            k=5,
            warmup=1,
        )

        assert len(retriever.calls) == 2
        assert result.cold_start_ms is not None
        assert list(result.records) == ["q1"]


class TestBuildRetrievers:
    def test_filters_by_requested_strategies(self):
        available = {"dense": object(), "bm25": object(), "graph": object()}

        selected = build_eval_retrievers(["dense", "graph"], available=available)

        assert selected == {"dense": available["dense"], "graph": available["graph"]}

    def test_unknown_strategy_raises(self):
        with pytest.raises(ValueError, match="weird"):
            build_eval_retrievers(["weird"], available={"dense": object()})

    def test_dense_default_resolver_passes_strict_flag(self, monkeypatch):
        """dense 未注入 plan_resolver 时走业务路径，并把 strict 传给解析器。"""
        from app.services.retrieval import dense as dense_module

        calls = {}

        async def _fake_resolve(document_ids, *, strict=False):
            calls["document_ids"] = document_ids
            calls["strict"] = strict
            return [("PROVIDER", document_ids)]

        monkeypatch.setattr(
            dense_module, "resolve_query_embedding_plan", _fake_resolve
        )

        retriever = DenseRetriever()
        retriever.strict = True  # 评测装配后置开启 strict
        plan = asyncio.run(retriever._resolve_plan([11, 12]))

        assert calls == {"document_ids": [11, 12], "strict": True}
        assert plan == [("PROVIDER", [11, 12])]

    def test_run_queries_stops_on_profile_resolution_failure(self):
        """配置失效异常必须向上传播，停止整个评测，而非记录为单条失败。"""
        from app.services.retrieval import embedding_plan

        dataset = EvalDataset(
            name="d",
            corpus=[CorpusDoc(id="d1", text="x")],
            queries=[EvalQuery(id="q1", text="hello")],
        )

        class _BoomPipeline:
            async def retrieve(self, query, scope):
                raise embedding_plan.EmbeddingProfileResolutionError("profile gone")

        with pytest.raises(
            embedding_plan.EmbeddingProfileResolutionError, match="profile gone"
        ):
            asyncio.run(
                run_queries(
                    dataset,
                    _BoomPipeline(),  # type: ignore[arg-type]
                    {1: "d1"},
                    [1],
                    10,
                )
            )
