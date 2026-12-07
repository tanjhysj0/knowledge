"""Unit tests for the E2E LLM mock driven by the ``X-E2E-Test`` header."""
import json
from unittest.mock import patch

import pytest

from app.services.llm import OpenAIProvider, get_llm_provider
from app.services.mock_llm import (
    E2E_MOCK_THINKING_HEADER,
    MOCK_CHUNK_SIZE,
    MOCK_EXTRACT_TRIPLES_RESPONSE,
    MOCK_LLM_ANSWER,
    MOCK_PLAN_RESPONSE,
    MOCK_THINKING_PREFIX,
    MockLLMProvider,
)
from app.services.rag import RAGService


def _make_request(headers):
    """Build a minimal Starlette ``Request`` from a mapping of header names to values.

    Header names are case-insensitive; pass lowercase keys for clarity.
    """
    from starlette.requests import Request

    raw_headers = [
        (name.lower().encode(), value.lower().encode())
        for name, value in headers.items()
    ]
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/chat",
        "raw_path": b"/api/v1/chat",
        "headers": raw_headers,
        "query_string": b"",
    }
    return Request(scope)


def _request_with_mock(test_header_value="true", thinking_header_value=None):
    """Build a request that triggers ``MockLLMProvider``.

    The thinking header is optional; when omitted the mock defaults to
    ``include_thinking=False`` for backward compat with tests that do not
    exercise the thinking-collapse UI.
    """
    headers = {"x-e2e-test": test_header_value}
    if thinking_header_value is not None:
        headers[E2E_MOCK_THINKING_HEADER] = thinking_header_value
    return _make_request(headers)


class TestMockLLMProvider:
    """``MockLLMProvider`` must return a deterministic, network-free payload."""

    @pytest.mark.asyncio
    async def test_chat_returns_constant_answer(self):
        provider = MockLLMProvider()
        result = await provider.chat([{"role": "user", "content": "Hi"}])
        assert result == MOCK_LLM_ANSWER

    @pytest.mark.asyncio
    async def test_chat_extract_triples_returns_fixed_triples(self):
        """#80：抽取 prompt 返回确定性三元组（E2E 图数据可断言）。"""
        provider = MockLLMProvider()
        result = await provider.chat(
            [{"role": "user", "content": "[EXTRACT_TRIPLES]\n片段：..."}]
        )
        assert json.loads(result) == MOCK_EXTRACT_TRIPLES_RESPONSE

    @pytest.mark.asyncio
    async def test_chat_with_thinking_prefixes_think_block(self):
        provider = MockLLMProvider(include_thinking=True)
        result = await provider.chat([{"role": "user", "content": "Hi"}])
        assert result.startswith(MOCK_THINKING_PREFIX)
        assert "<think>" in result
        assert "</think>" in result
        assert result.endswith(MOCK_LLM_ANSWER)

    @pytest.mark.asyncio
    async def test_stream_chat_yields_chunks_in_order(self):
        provider = MockLLMProvider()
        chunks = []
        async for chunk in provider.stream_chat([{"role": "user", "content": "Hi"}]):
            chunks.append(chunk)
        joined = "".join(chunks)
        assert joined == MOCK_LLM_ANSWER
        assert all(len(chunk) <= MOCK_CHUNK_SIZE for chunk in chunks)
        assert len(chunks) > 1, "stream_chat should yield more than one chunk"

    @pytest.mark.asyncio
    async def test_stream_chat_with_thinking_yields_think_block_first(self):
        provider = MockLLMProvider(include_thinking=True)
        chunks = []
        async for chunk in provider.stream_chat([{"role": "user", "content": "Hi"}]):
            chunks.append(chunk)
        # First chunk must carry the full think block (single yield) so the
        # downstream splitter can emit a single ``thinking`` event rather than
        # fragmenting it across the chunked answer stream.
        assert chunks[0] == MOCK_THINKING_PREFIX
        joined_after_thinking = "".join(chunks[1:])
        assert joined_after_thinking == MOCK_LLM_ANSWER


class TestMockPlanResponseAvailableStrategies:
    """#79：查询规划 mock 按 prompt 中的可用策略列表返回（不越界、可断言）。"""

    def test_extract_available_strategies_from_prompt_line(self):
        prompt = "[QUERY_PLAN]\n可用策略列表：dense, bm25\n用户问题：Q"
        assert MockLLMProvider._extract_available_strategies(prompt) == ["dense", "bm25"]

    def test_extract_missing_line_returns_none(self):
        """旧 prompt 格式（无可用策略行）→ ``None``（调用方回退全量六路）。"""
        assert MockLLMProvider._extract_available_strategies("[QUERY_PLAN] 无列表") is None

    def test_extract_tolerates_spaces_and_empties(self):
        prompt = "可用策略列表：dense,  bm25, ,entity\n用户问题：Q"
        assert MockLLMProvider._extract_available_strategies(prompt) == [
            "dense", "bm25", "entity",
        ]

    @pytest.mark.asyncio
    async def test_plan_response_uses_available_strategies(self):
        """prompt 可用策略为 v2 子集时，mock 计划 strategies 即该子集。"""
        provider = MockLLMProvider()
        prompt = (
            "[QUERY_PLAN]\n可用策略列表：dense, bm25\n"
            "用户问题：主角是谁？"
        )
        raw = await provider.chat([{"role": "user", "content": prompt}])
        payload = json.loads(raw)
        assert payload["strategies"] == ["dense", "bm25"]
        assert payload["sub_queries"] == ["主角是谁？"]

    @pytest.mark.asyncio
    async def test_plan_response_falls_back_to_full_set_without_line(self):
        """旧 prompt（无可用策略行）→ 全量六路（与当前装配全集一致）。"""
        provider = MockLLMProvider()
        raw = await provider.chat(
            [{"role": "user", "content": "[QUERY_PLAN]\n用户问题：Q"}]
        )
        payload = json.loads(raw)
        assert payload["strategies"] == MOCK_PLAN_RESPONSE["strategies"]


class TestGetLLMProviderHeaderSwitch:
    """``get_llm_provider`` must select ``MockLLMProvider`` only when the header is set."""

    def test_returns_real_provider_when_header_absent(self):
        request = _make_request({})
        with patch("app.services.llm.AsyncOpenAI"):
            provider = get_llm_provider(request)
        assert isinstance(provider, OpenAIProvider)

    def test_returns_mock_when_header_true(self):
        request = _request_with_mock(test_header_value="true")
        provider = get_llm_provider(request)
        assert isinstance(provider, MockLLMProvider)
        assert provider._include_thinking is False

    def test_header_value_is_case_insensitive(self):
        request = _request_with_mock(test_header_value="TRUE")
        provider = get_llm_provider(request)
        assert isinstance(provider, MockLLMProvider)

    def test_header_value_other_than_true_falls_back_to_real_provider(self):
        request = _request_with_mock(test_header_value="false")
        with patch("app.services.llm.AsyncOpenAI"):
            provider = get_llm_provider(request)
        assert isinstance(provider, OpenAIProvider)

    def test_request_none_still_returns_real_provider(self):
        with patch("app.services.llm.AsyncOpenAI"):
            provider = get_llm_provider(None)
        assert isinstance(provider, OpenAIProvider)

    def test_mock_thinking_header_true_enables_include_thinking(self):
        request = _request_with_mock(test_header_value="true", thinking_header_value="true")
        provider = get_llm_provider(request)
        assert isinstance(provider, MockLLMProvider)
        assert provider._include_thinking is True

    def test_mock_thinking_header_other_value_disables_include_thinking(self):
        request = _request_with_mock(test_header_value="true", thinking_header_value="false")
        provider = get_llm_provider(request)
        assert isinstance(provider, MockLLMProvider)
        assert provider._include_thinking is False

    def test_mock_thinking_header_case_insensitive(self):
        request = _request_with_mock(test_header_value="true", thinking_header_value="TRUE")
        provider = get_llm_provider(request)
        assert isinstance(provider, MockLLMProvider)
        assert provider._include_thinking is True


class TestRAGServiceHeaderPropagation:
    """``RAGService._llm`` must propagate the request so the factory can read the header."""

    def test_llm_returns_mock_when_request_carries_header(self):
        request = _request_with_mock(test_header_value="true")
        rag = RAGService(request=request)
        assert isinstance(rag._llm(), MockLLMProvider)

    def test_llm_returns_real_provider_when_request_missing_header(self):
        with patch("app.services.llm.AsyncOpenAI"):
            rag = RAGService(request=None)
            assert isinstance(rag._llm(), OpenAIProvider)

    def test_llm_propagates_thinking_header_to_mock(self):
        request = _request_with_mock(test_header_value="true", thinking_header_value="true")
        rag = RAGService(request=request)
        provider = rag._llm()
        assert isinstance(provider, MockLLMProvider)
        assert provider._include_thinking is True