"""线上 RAG 默认重排配置接管与未配置回退测试。"""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.rag import RAGService


def _rag(resolver_result):
    rag = RAGService.__new__(RAGService)
    rag._vector_store = MagicMock()
    rag._request = None
    rag._retrievers = {}
    rag._resolve_default_reranker = AsyncMock(return_value=resolver_result)
    return rag


@pytest.mark.asyncio
async def test_default_remote_reranker_is_injected_into_online_pipeline():
    remote = object()
    rag = _rag(remote)
    pack = MagicMock()

    with patch("app.services.retrieval.pipeline.HybridRetrievalPipeline") as pipeline:
        pipeline.return_value.retrieve = AsyncMock(return_value=pack)
        result = await rag.retrieve_evidence("问题", [1], top_k=7)

    assert result is pack
    assert pipeline.call_args.kwargs["reranker"] is remote
    rag._resolve_default_reranker.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_no_default_profile_keeps_existing_llm_reranker():
    rag = _rag(None)
    pack = MagicMock()

    with patch("app.services.retrieval.pipeline.HybridRetrievalPipeline") as pipeline:
        pipeline.return_value.retrieve = AsyncMock(return_value=pack)
        await rag.retrieve_evidence("问题", [1])

    assert pipeline.call_args.kwargs["reranker"] is None


@pytest.mark.asyncio
async def test_e2e_mock_request_does_not_load_real_remote_reranker():
    """E2E 必须沿用 Mock LLM 重排，不能受业务库真实远程配置影响。"""
    rag = RAGService.__new__(RAGService)
    rag._request = MagicMock()
    rag._request.headers = {"x-e2e-test": "true"}
    remote = object()

    with patch(
        "app.services.rerank_profile.build_default_reranker",
        new=AsyncMock(return_value=remote),
    ):
        result = await rag._resolve_default_reranker()

    assert result is None
