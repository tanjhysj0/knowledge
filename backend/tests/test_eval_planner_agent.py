"""评测口径补齐：真实 Planner 与证据循环可注入，历史口径默认不变。"""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.retrieval.agent import EvidenceAgent
from app.services.retrieval.planner import QueryPlanner
from eval.cli import build_parser
from eval.runner import (
    NoOpEvidenceAgent,
    StaticQueryPlanner,
    build_eval_pipeline,
)


def _retrievers():
    """最小检索器替身：只需自描述 strategy 名。"""
    retriever = MagicMock()
    retriever.strategy = "dense"
    return {"dense": retriever}


def test_default_pipeline_keeps_static_planner_and_noop_agent():
    """历史口径（默认参数）必须仍是静态计划 + 空证据代理。"""
    pipeline = build_eval_pipeline(
        _retrievers(), ["dense"], top_k=20, fused_top_n=20
    )

    assert isinstance(pipeline._planner, StaticQueryPlanner)
    assert isinstance(pipeline._agent, NoOpEvidenceAgent)


def test_pipeline_accepts_real_planner():
    """注入真实 planner 时管线必须使用它，而不是静默替换。"""
    planner = QueryPlanner()

    pipeline = build_eval_pipeline(
        _retrievers(), ["dense"], top_k=20, fused_top_n=20, planner=planner
    )

    assert pipeline._planner is planner
    assert isinstance(pipeline._agent, NoOpEvidenceAgent)


def test_pipeline_evidence_loop_uses_real_agent():
    """开启证据循环时必须是真实 EvidenceAgent（绑定管线检索入口）。"""
    pipeline = build_eval_pipeline(
        _retrievers(), ["dense"], top_k=20, fused_top_n=20, evidence_loop=True
    )

    assert isinstance(pipeline._agent, EvidenceAgent)
    assert not isinstance(pipeline._agent, NoOpEvidenceAgent)
    # 补充检索必须复用管线自身的并行检索入口，不能是空实现。
    assert pipeline._agent._retrieve_fn == pipeline._run_hybrid_queries


def test_retrieve_parses_planner_and_evidence_loop():
    """评测 CLI 必须接受 --planner llm 与 --evidence-loop on。"""
    args = build_parser().parse_args(
        [
            "retrieve",
            "--dataset",
            "tests/fixtures/eval/tiny_beir",
            "--planner",
            "llm",
            "--evidence-loop",
            "on",
        ]
    )

    assert args.planner == "llm"
    assert args.evidence_loop == "on"


def test_retrieve_defaults_keep_historical_config():
    """不显式指定时保持历史口径：静态计划 + 关闭证据循环。"""
    args = build_parser().parse_args(
        ["retrieve", "--dataset", "tests/fixtures/eval/tiny_beir"]
    )

    assert args.planner == "static"
    assert args.evidence_loop == "off"


@pytest.mark.asyncio
async def test_ensure_llm_ready_without_default_profile_stops():
    """无默认模型配置时评测必须明确失败，不能静默退化成无 LLM。"""
    from eval import cli as eval_cli

    with patch.object(
        eval_cli, "_load_default_model_profile", new=AsyncMock(return_value=None)
    ):
        with pytest.raises(SystemExit, match="默认模型配置"):
            await eval_cli._ensure_llm_ready()


@pytest.mark.asyncio
async def test_ensure_llm_ready_hydrates_runtime_model():
    """有默认配置时必须写入运行时单例并做一次真实调用探活。"""
    from app.services.runtime_config import get_runtime_model
    from eval import cli as eval_cli

    profile = {
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-flash",
        "api_key": "test-key",
    }
    with patch.object(
        eval_cli, "_load_default_model_profile", new=AsyncMock(return_value=profile)
    ):
        with patch.object(eval_cli, "_preflight_llm", new=AsyncMock()) as preflight:
            await eval_cli._ensure_llm_ready()

    runtime = get_runtime_model()
    assert runtime.model_name == "deepseek-flash"
    assert runtime.base_url == "https://api.deepseek.com"
    preflight.assert_awaited_once()
