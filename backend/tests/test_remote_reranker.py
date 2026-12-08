"""远程重排协议、排序与故障原序降级测试。"""
from __future__ import annotations

import importlib

import httpx
import pytest

from app.services.retrieval import RetrievalHit


def _module():
    try:
        return importlib.import_module("app.services.retrieval.remote_reranker")
    except ModuleNotFoundError as exc:
        pytest.fail(f"远程重排器尚未实现: {exc}")


def _hits():
    return [
        RetrievalHit(
            document_id=1,
            chunk_index=index,
            content=f"候选 {index}",
            score=0.1,
            strategy="dense",
        )
        for index in range(3)
    ]


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class _Client:
    payload = {"results": []}
    requests: list[dict] = []
    error: Exception | None = None

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, headers=None, json=None):
        self.requests.append({"url": url, "headers": headers, "json": json})
        if self.error is not None:
            raise self.error
        return _Response(self.payload)


@pytest.mark.asyncio
async def test_generic_rerank_protocol_sorts_by_relevance_score(monkeypatch):
    module = _module()
    _Client.payload = {
        "results": [
            {"index": 0, "relevance_score": 0.2},
            {"index": 2, "relevance_score": 0.9},
            {"index": 1, "relevance_score": 0.5},
        ]
    }
    _Client.requests = []
    _Client.error = None
    monkeypatch.setattr(module.httpx, "AsyncClient", _Client)
    reranker = module.RemoteReranker(
        base_url="https://api.siliconflow.cn/v1/",
        api_key="sk-rerank",
        model="BAAI/bge-reranker-v2-m3",
    )

    result = await reranker.rerank("问题", _hits())

    assert [hit.chunk_index for hit in result] == [2, 1, 0]
    assert [hit.score for hit in result] == [0.9, 0.5, 0.2]
    assert _Client.requests == [
        {
            "url": "https://api.siliconflow.cn/v1/rerank",
            "headers": {"Authorization": "Bearer sk-rerank"},
            "json": {
                "model": "BAAI/bge-reranker-v2-m3",
                "query": "问题",
                "documents": ["候选 0", "候选 1", "候选 2"],
                "top_n": 3,
            },
        }
    ]


@pytest.mark.asyncio
async def test_aliyun_uses_reranks_endpoint(monkeypatch):
    module = _module()
    _Client.payload = {
        "results": [
            {"index": 1, "relevance_score": 0.9},
            {"index": 0, "relevance_score": 0.1},
        ]
    }
    _Client.requests = []
    monkeypatch.setattr(module.httpx, "AsyncClient", _Client)
    reranker = module.RemoteReranker(
        base_url="https://dashscope.aliyuncs.com/compatible-api/v1",
        api_key="sk-rerank",
        model="qwen3-rerank",
    )

    await reranker.rerank("问题", _hits()[:2])

    assert _Client.requests[0]["url"] == (
        "https://dashscope.aliyuncs.com/compatible-api/v1/reranks"
    )


@pytest.mark.asyncio
async def test_voyage_uses_top_k_and_data_response(monkeypatch):
    module = _module()
    _Client.payload = {
        "data": [
            {"index": 1, "relevance_score": 0.8},
            {"index": 0, "relevance_score": 0.3},
        ]
    }
    _Client.requests = []
    monkeypatch.setattr(module.httpx, "AsyncClient", _Client)
    reranker = module.RemoteReranker(
        base_url="https://api.voyageai.com/v1",
        api_key="sk-rerank",
        model="rerank-2.5",
    )

    result = await reranker.rerank("问题", _hits()[:2])

    assert [hit.chunk_index for hit in result] == [1, 0]
    assert _Client.requests[0]["url"] == "https://api.voyageai.com/v1/rerank"
    assert _Client.requests[0]["json"]["top_k"] == 2
    assert "top_n" not in _Client.requests[0]["json"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "payload"),
    [
        (httpx.ConnectError("连接失败"), {"results": []}),
        (None, {"results": "invalid"}),
        (None, {"unexpected": []}),
    ],
)
async def test_remote_failure_preserves_candidate_order(monkeypatch, error, payload):
    module = _module()
    _Client.error = error
    _Client.payload = payload
    monkeypatch.setattr(module.httpx, "AsyncClient", _Client)
    reranker = module.RemoteReranker(
        base_url="https://api.cohere.com/v2",
        api_key="sk-rerank",
        model="rerank-v3.5",
    )
    hits = _hits()

    result = await reranker.rerank("问题", hits)

    assert result == hits
    assert [hit.chunk_index for hit in result] == [0, 1, 2]


@pytest.mark.asyncio
async def test_single_candidate_skips_remote_call(monkeypatch):
    module = _module()

    def fail_client(*args, **kwargs):
        raise AssertionError("单条候选不应调用远程重排")

    monkeypatch.setattr(module.httpx, "AsyncClient", fail_client)
    reranker = module.RemoteReranker(
        base_url="https://api.jina.ai/v1",
        api_key="sk-rerank",
        model="jina-reranker-v3.5",
    )
    hits = _hits()[:1]

    assert await reranker.rerank("问题", hits) == hits
