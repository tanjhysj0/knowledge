"""#66：HybridRetrievalPipeline 编排单测（全部组件 mock）。

验证数据流：planner → 六路检索 → RRF 融合 → reranker → agent，以及
各类降级路径（首个子查询命中即停、单路失败、未知策略跳过）。

#74：检索器集合全部经构造注入；QueryPlan 线索由检索器可选
``decorate_query`` 钩子自行消费，管线不感知 settings 开关。

#75：可选 ``strategies`` 白名单——生效集合 = 白名单 ∩ 注入集合 ∩
Planner 建议；``None`` 等价于不限定；证据循环补充检索不逃逸白名单。

#79：生效集合为对象子集（:attr:`_active_retrievers`）且注入默认 planner
——planner 建议 ⊆ 生效集合，与并行检索 / 证据循环共用单一来源。
"""
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services.retrieval import RetrievalHit
from app.services.retrieval.agent import JUDGE_MARKER, PLAN_QUERIES_MARKER
from app.services.retrieval.assembly import settings as assembly_settings
from app.services.retrieval.evidence import EvidencePack
from app.services.retrieval.pipeline import HybridRetrievalPipeline
from app.services.retrieval.planner import AVAILABLE_STRATEGIES_LINE, QueryPlan


def _hit(doc_id: int, chunk: int, score: float = 0.8) -> RetrievalHit:
    return RetrievalHit(
        document_id=doc_id, chunk_index=chunk, content=f"c{chunk}",
        score=score, strategy="dense",
    )


def _retriever(strategy: str, hits=None):
    retriever = MagicMock()
    retriever.strategy = strategy
    # 显式置 None：MagicMock 会自建 ``decorate_query`` 属性，覆盖为 None
    # 模拟“未实现钩子”的检索器（管线应透传原始 query）。
    retriever.decorate_query = None
    retriever.retrieve = AsyncMock(return_value=hits or [])
    return retriever


def _planner(plan: QueryPlan):
    planner = MagicMock()
    planner._llm = MagicMock()
    planner.plan = AsyncMock(return_value=plan)
    return planner


def _reranker():
    reranker = MagicMock()
    reranker._llm = MagicMock()
    reranker.rerank = AsyncMock(side_effect=lambda question, hits: hits)
    return reranker


def _agent(pack: EvidencePack):
    agent = MagicMock()
    agent._llm = MagicMock()
    agent.run = AsyncMock(return_value=pack)
    return agent


def _pipeline(  # noqa: PLR0913, PLR0917  测试工厂辅助函数，参数集中
    retrievers, planner, reranker, agent, fused_top_n=5, top_k=5,
    strategies=None,
):
    return HybridRetrievalPipeline(
        retrievers=retrievers,
        planner=planner,
        reranker=reranker,
        agent=agent,
        top_k=top_k,
        fused_top_n=fused_top_n,
        max_iterations=2,
        strategies=strategies,
    )


class TestDecorateQuery:
    """#74：检索器经可选 ``decorate_query`` 钩子自行消费 QueryPlan 线索。"""

    @pytest.mark.asyncio
    async def test_calls_retriever_decorate_query_hook(self):
        """实现钩子的检索器收到装饰后的检索词。"""
        dense = _retriever("dense", [_hit(1, 0)])
        dense.decorate_query = MagicMock(side_effect=lambda q, plan: f"{q} 线索")
        plan = QueryPlan(sub_queries=["q"], entities=["张三"], strategies=["dense"])
        pipeline = _pipeline({"dense": dense}, _planner(plan), _reranker(),
                             _agent(EvidencePack([])))

        await pipeline._run_hybrid_queries("q", plan, [1])

        dense.decorate_query.assert_called_once_with("q", plan)
        dense.retrieve.assert_awaited_once_with("q 线索", [1], 5)

    @pytest.mark.asyncio
    async def test_no_hook_passes_raw_query(self):
        """未实现钩子的检索器（如 dense/bm25）透传原始 query。"""
        dense = _retriever("dense", [_hit(1, 0)])
        plan = QueryPlan(sub_queries=["q"], strategies=["dense"])
        pipeline = _pipeline({"dense": dense}, _planner(plan), _reranker(),
                             _agent(EvidencePack([])))

        await pipeline._run_hybrid_queries("q", plan, [1])

        dense.retrieve.assert_awaited_once_with("q", [1], 5)

    @pytest.mark.asyncio
    async def test_pipeline_ignores_settings_switches(self, monkeypatch):
        """#74：settings 开关只在装配层生效，注入集合不受影响。"""
        dense = _retriever("dense", [_hit(1, 0)])
        plan = QueryPlan(sub_queries=["q"], strategies=["dense"])
        pipeline = _pipeline({"dense": dense}, _planner(plan), _reranker(),
                             _agent(EvidencePack([])))

        # 开关关闭后注入的 dense 检索器仍被调用
        monkeypatch.setattr(assembly_settings, "retrieval_dense_enabled", False)
        fused = await pipeline._run_hybrid_queries("q", plan, [1])

        assert len(fused) == 1


class TestRunHybridQueries:
    @pytest.mark.asyncio
    async def test_fuses_hits_from_all_strategies(self):
        dense = _retriever("dense", [_hit(1, 0)])
        bm25 = _retriever("bm25", [_hit(1, 1)])
        plan = QueryPlan(sub_queries=["q"], strategies=["dense", "bm25"])
        pipeline = _pipeline(
            {"dense": dense, "bm25": bm25}, _planner(plan), _reranker(),
            _agent(EvidencePack([])),
        )

        fused = await pipeline._run_hybrid_queries("q", plan, [1])

        assert {h.chunk_index for h in fused} == {0, 1}
        dense.retrieve.assert_awaited_once()
        bm25.retrieve.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_unknown_strategy_skipped(self):
        dense = _retriever("dense", [_hit(1, 0)])
        plan = QueryPlan(sub_queries=["q"], strategies=["dense", "weird"])
        pipeline = _pipeline({"dense": dense}, _planner(plan), _reranker(),
                             _agent(EvidencePack([])))

        fused = await pipeline._run_hybrid_queries("q", plan, [1])
        assert len(fused) == 1

    @pytest.mark.asyncio
    async def test_single_retriever_failure_degrades(self):
        dense = _retriever("dense", [_hit(1, 0)])
        broken = _retriever("bm25")
        broken.retrieve = AsyncMock(side_effect=RuntimeError("bm25 down"))
        plan = QueryPlan(sub_queries=["q"], strategies=["dense", "bm25"])
        pipeline = _pipeline(
            {"dense": dense, "bm25": broken}, _planner(plan), _reranker(),
            _agent(EvidencePack([])),
        )

        fused = await pipeline._run_hybrid_queries("q", plan, [1])
        assert len(fused) == 1  # dense 命中保留，bm25 失败降级为空


class TestRetrieve:
    @pytest.mark.asyncio
    async def test_full_orchestration_order(self):
        """plan → 检索融合 → rerank → agent.run 的完整数据流。"""
        dense = _retriever("dense", [_hit(1, 0, score=0.9)])
        plan = QueryPlan(sub_queries=["q"], strategies=["dense"])
        planner = _planner(plan)
        reranker = _reranker()
        agent = _agent(EvidencePack(hits=[_hit(1, 0)]))
        pipeline = _pipeline({"dense": dense}, planner, reranker, agent)

        pack = await pipeline.retrieve("Q", [1], history=[{"role": "user", "content": "hi"}])

        planner.plan.assert_awaited_once_with("Q", [{"role": "user", "content": "hi"}])
        dense.retrieve.assert_awaited_once_with("q", [1], 5)
        reranker.rerank.assert_awaited_once()
        agent.run.assert_awaited_once()
        assert pack.hits[0].chunk_index == 0

    @pytest.mark.asyncio
    async def test_all_sub_queries_executed_in_parallel(self):
        """#71：所有子查询并行执行（不再首个命中即停）。"""
        dense = _retriever("dense", [_hit(1, 0)])
        plan = QueryPlan(sub_queries=["q1", "q2"], strategies=["dense"])
        pipeline = _pipeline({"dense": dense}, _planner(plan), _reranker(),
                             _agent(EvidencePack([])))

        await pipeline.retrieve("Q", [1])

        assert dense.retrieve.await_count == 2
        assert sorted(c.args[0] for c in dense.retrieve.await_args_list) == ["q1", "q2"]

    @pytest.mark.asyncio
    async def test_sub_query_hits_merged_and_deduped(self):
        """#71：多子查询命中合并去重（相同 chunk 保留高分），按分排序截断。"""
        dense = _retriever("dense")
        dense.retrieve = AsyncMock(side_effect=[
            [_hit(1, 0, score=0.9)],                 # q1 → chunk 0（高分）
            [_hit(1, 0, score=0.8), _hit(1, 1, score=0.7)],  # q2 → chunk 0（重复）+ chunk 1
        ])
        plan = QueryPlan(sub_queries=["q1", "q2"], strategies=["dense"])
        pipeline = _pipeline({"dense": dense}, _planner(plan), _reranker(),
                             _agent(EvidencePack([])))

        await pipeline.retrieve("Q", [1])

        assert dense.retrieve.await_count == 2
        rerank_input = pipeline._reranker.rerank.await_args.args[1]
        # 去重后只剩 chunk 0 / chunk 1 两条（分数断言在 test_fusion 覆盖）
        assert len(rerank_input) == 2
        assert {h.chunk_index for h in rerank_input} == {0, 1}

    @pytest.mark.asyncio
    async def test_all_sub_queries_empty_returns_empty(self):
        """#71：所有子查询无命中 → 空结果。"""
        dense = _retriever("dense", [])
        plan = QueryPlan(sub_queries=["q1", "q2"], strategies=["dense"])
        pipeline = _pipeline({"dense": dense}, _planner(plan), _reranker(),
                             _agent(EvidencePack([])))

        await pipeline.retrieve("Q", [1])

        assert dense.retrieve.await_count == 2


class _FakeEvidenceLLM:
    """按 prompt 任务标记返回确定性判定：第一次证据不足，之后足够。"""

    def __init__(self):
        self.judge_calls = 0

    async def chat(self, messages, **kwargs):
        content = messages[0]["content"]
        if PLAN_QUERIES_MARKER in content:
            return '{"queries": ["补充查询"]}'
        if JUDGE_MARKER in content:
            self.judge_calls += 1
            return "INSUFFICIENT" if self.judge_calls == 1 else "SUFFICIENT"
        raise AssertionError(f"unexpected prompt: {content[:80]!r}")


class TestStrategiesWhitelist:
    """#75：调用方 ``strategies`` 白名单——生效集合 = 白名单 ∩ 注入集合 ∩
    Planner 建议；``None`` 等价于不限定；证据循环补充检索不逃逸。"""

    @pytest.mark.asyncio
    async def test_whitelist_filters_planner_strategies(self):
        """planner 建议含白名单外策略时，只调用白名单内的检索器。"""
        dense = _retriever("dense", [_hit(1, 0)])
        bm25 = _retriever("bm25", [_hit(1, 1)])
        entity = _retriever("entity", [_hit(1, 2)])
        plan = QueryPlan(sub_queries=["q"], strategies=["dense", "bm25", "entity"])
        pipeline = _pipeline(
            {"dense": dense, "bm25": bm25, "entity": entity},
            _planner(plan), _reranker(), _agent(EvidencePack([])),
            strategies=["dense", "bm25"],
        )

        fused = await pipeline._run_hybrid_queries("q", plan, [1])

        assert {h.chunk_index for h in fused} == {0, 1}
        dense.retrieve.assert_awaited_once()
        bm25.retrieve.assert_awaited_once()
        entity.retrieve.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_none_whitelist_runs_all_planner_strategies(self):
        """``None`` 白名单等价于不限定：planner ∩ 注入集合全部调用。"""
        dense = _retriever("dense", [_hit(1, 0)])
        bm25 = _retriever("bm25", [_hit(1, 1)])
        plan = QueryPlan(sub_queries=["q"], strategies=["dense", "bm25"])
        pipeline = _pipeline(
            {"dense": dense, "bm25": bm25}, _planner(plan), _reranker(),
            _agent(EvidencePack([])),
        )

        fused = await pipeline._run_hybrid_queries("q", plan, [1])

        assert {h.chunk_index for h in fused} == {0, 1}
        dense.retrieve.assert_awaited_once()
        bm25.retrieve.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_empty_whitelist_retrieves_nothing(self):
        """空白名单 ``[]`` 降级为空结果：任何检索器都不被调用。"""
        dense = _retriever("dense", [_hit(1, 0)])
        plan = QueryPlan(sub_queries=["q"], strategies=["dense"])
        pipeline = _pipeline(
            {"dense": dense}, _planner(plan), _reranker(),
            _agent(EvidencePack([])), strategies=[],
        )

        fused = await pipeline._run_hybrid_queries("q", plan, [1])

        assert fused == []
        dense.retrieve.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_whitelist_intersects_with_injected_retrievers(self):
        """白名单含未注入策略时按交集过滤，不报错也不调用。"""
        dense = _retriever("dense", [_hit(1, 0)])
        plan = QueryPlan(sub_queries=["q"], strategies=["dense", "bm25"])
        pipeline = _pipeline(
            {"dense": dense}, _planner(plan), _reranker(),
            _agent(EvidencePack([])), strategies=["dense", "chapter"],
        )

        fused = await pipeline._run_hybrid_queries("q", plan, [1])

        assert len(fused) == 1
        dense.retrieve.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_evidence_loop_does_not_escape_whitelist(self):
        """证据循环补充检索复用并行检索入口：最终证据 strategy ⊆ 白名单。"""
        dense = _retriever("dense")
        dense.retrieve = AsyncMock(side_effect=[
            [_hit(1, 0)],   # 首轮检索
            [_hit(1, 1)],   # 补充检索（judge 不足后）
        ])
        bm25 = _retriever("bm25", [_hit(1, 9)])
        plan = QueryPlan(sub_queries=["q"], strategies=["dense", "bm25"])
        pipeline = HybridRetrievalPipeline(
            retrievers={"dense": dense, "bm25": bm25},
            planner=_planner(plan),
            reranker=_reranker(),
            strategies=["dense"],
            top_k=5,
            fused_top_n=5,
        )
        # 用假 LLM 驱动默认构造的 EvidenceAgent——其 retrieve_fn 已绑定
        # 管线并行检索入口 ``_run_hybrid_queries``（真实装配路径）。
        pipeline._agent._llm = _FakeEvidenceLLM()

        pack = await pipeline.retrieve("Q", [1])

        assert {h.strategy for h in pack.hits} <= {"dense"}
        assert pack.iterations == 1  # 确实发生过一轮补充检索
        bm25.retrieve.assert_not_awaited()
        # 首轮 + 补充轮均走白名单约束
        assert dense.retrieve.await_count == 2


class _CapturePlannerLLM:
    """记录 planner prompt 的假 LLM：返回固定计划（strategies 仅 dense）。"""

    def __init__(self):
        self.prompts: list = []

    async def chat(self, messages, **kwargs):
        self.prompts.append(messages[0]["content"])
        return json.dumps(
            {"sub_queries": ["q"], "strategies": ["dense"]}, ensure_ascii=False
        )


class TestActiveRetrieversInjectedIntoPlanner:
    """#79：生效检索器对象集合 = 白名单 ∩ 注入集合，注入默认 planner。"""

    def test_active_retrievers_intersects_whitelist(self):
        """白名单 ∩ 注入集合 → 对象子集；``None`` 白名单等价注入全集。"""
        dense = _retriever("dense")
        entity = _retriever("entity")
        pipeline = _pipeline(
            {"dense": dense, "entity": entity}, _planner(QueryPlan()),
            _reranker(), _agent(EvidencePack([])), strategies=["dense"],
        )
        assert pipeline._active_retrievers == {"dense": dense}

        full = _pipeline(
            {"dense": dense, "entity": entity}, _planner(QueryPlan()),
            _reranker(), _agent(EvidencePack([])),
        )
        assert full._active_retrievers == {"dense": dense, "entity": entity}

    @pytest.mark.asyncio
    async def test_default_planner_prompt_reflects_active_set(self):
        """默认 planner 注入生效集合：prompt 可用策略列表 = 白名单 ∩ 注入集合。"""
        capture = _CapturePlannerLLM()
        dense = _retriever("dense", [_hit(1, 0)])
        entity = _retriever("entity", [_hit(1, 2)])
        pipeline = HybridRetrievalPipeline(
            retrievers={"dense": dense, "entity": entity},
            reranker=_reranker(),
            strategies=["dense"],
            top_k=5,
            fused_top_n=5,
        )
        # 不注入 planner：管线默认 QueryPlanner 已携带生效集合，仅挂接假 LLM
        pipeline._planner._llm = capture
        pipeline._agent = _agent(EvidencePack([]))

        await pipeline.retrieve("Q", [1])

        prompt = capture.prompts[0]
        line = next(
            ln for ln in prompt.splitlines() if ln.startswith(AVAILABLE_STRATEGIES_LINE)
        )
        assert line == AVAILABLE_STRATEGIES_LINE + "dense"
        # planner 建议与并行检索共用同一生效集合（白名单外 entity 从未被调用）
        entity.retrieve.assert_not_awaited()
        dense.retrieve.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_planner_plan_subset_of_active_retrievers(self):
        """真实 planner 经解析层过滤：plan.strategies ⊆ 生效集合。"""
        capture = _CapturePlannerLLM()
        capture.chat = AsyncMock(
            return_value=json.dumps(
                {"sub_queries": ["q"], "strategies": ["dense", "entity", "chapter"]}
            )
        )
        pipeline = HybridRetrievalPipeline(
            retrievers={"dense": _retriever("dense", [_hit(1, 0)]), "bm25": _retriever("bm25")},
            reranker=_reranker(),
            strategies=["dense", "bm25"],
            top_k=5,
            fused_top_n=5,
        )
        pipeline._planner._llm = capture
        pipeline._agent = _agent(EvidencePack([]))

        # 越界建议（entity/chapter）在解析层被过滤，plan.strategies ⊆ 生效集合
        plan = await pipeline._planner.plan("Q")
        assert plan.strategies == ["dense"]

        await pipeline.retrieve("Q", [1])
        # 并行检索与 plan 共用同一生效集合：bm25 注入但未建议 → 不被调用
        pipeline._retrievers["bm25"].retrieve.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_empty_active_set_retrieves_nothing(self):
        """生效集合本身为空 → 检索结果为空（符合现有语义）。"""
        capture = _CapturePlannerLLM()
        dense = _retriever("dense", [_hit(1, 0)])
        pipeline = HybridRetrievalPipeline(
            retrievers={"dense": dense},
            reranker=_reranker(),
            strategies=[],
            top_k=5,
            fused_top_n=5,
        )
        pipeline._planner._llm = capture
        pipeline._agent = _agent(EvidencePack([]))

        pack = await pipeline.retrieve("Q", [1])

        assert pack.hits == []
        dense.retrieve.assert_not_awaited()


class TestEvidenceLoopRefinement:
    """补充检索后的证据必须重新进入与首轮一致的重排和收口。"""

    @pytest.mark.asyncio
    async def test_supplementary_hits_are_reranked_and_capped(self):
        dense = _retriever("dense")
        dense.retrieve = AsyncMock(side_effect=[[_hit(1, 0)], [_hit(1, 1)]])
        plan = QueryPlan(sub_queries=["q"], strategies=["dense"])
        reranker = MagicMock()
        reranker._llm = MagicMock()
        rerank_calls = []

        async def rerank(question, hits):
            rerank_calls.append((question, list(hits)))
            # 补充轮反转顺序：若结果真按第二轮重排收口，补充命中应排第一。
            return list(hits) if len(rerank_calls) == 1 else list(reversed(hits))

        reranker.rerank = AsyncMock(side_effect=rerank)
        pipeline = HybridRetrievalPipeline(
            retrievers={"dense": dense},
            planner=_planner(plan),
            reranker=reranker,
            top_k=5,
            fused_top_n=5,
            final_top_n=1,
            max_iterations=2,
        )
        pipeline._agent._llm = _FakeEvidenceLLM()

        pack = await pipeline.retrieve("原始问题", [1])

        assert reranker.rerank.await_count == 2
        assert rerank_calls[1][0] == "原始问题"
        assert len(rerank_calls[1][1]) == 2
        assert len(pack.hits) == 1
        assert pack.hits[0].chunk_index == 1
