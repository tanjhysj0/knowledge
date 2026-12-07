"""检索侧词嵌入模型解析：按小说记录的配置分组生成 query 向量。

覆盖：
- 未限定小说时沿用全局 provider；
- 多本小说按各自 ``embedding_profile_id`` 分组，同配置合并一组；
- 配置已删除 / 构造失败 / 数据库不可用时回退全局 provider。
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.retrieval import embedding_plan
from app.services.retrieval.embedding_plan import resolve_query_embedding_plan


class _FakeResult:
    """模拟 SQLAlchemy 结果集：只消费 ``all()``。"""

    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _FakeSession:
    """最小异步会话：支持 ``async with`` 与 ``execute``。"""

    def __init__(self, rows):
        self._rows = rows

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    async def execute(self, statement):
        return _FakeResult(self._rows)


def _maker(rows):
    return lambda: _FakeSession(rows)


class TestResolveQueryEmbeddingPlan:
    @pytest.mark.asyncio
    async def test_without_document_ids_uses_global_provider(self):
        global_provider = MagicMock()
        with patch.object(
            embedding_plan, "get_embedding_provider", return_value=global_provider
        ):
            plan = await resolve_query_embedding_plan(None)

        assert plan == [(global_provider, None)]

    @pytest.mark.asyncio
    async def test_groups_documents_by_their_embedding_profile(self):
        rows = [
            SimpleNamespace(id=1, embedding_profile_id="p-a"),
            SimpleNamespace(id=2, embedding_profile_id="p-a"),
            SimpleNamespace(id=3, embedding_profile_id=None),
        ]
        profile = SimpleNamespace(id="p-a", model="model-a")
        provider_a = MagicMock()
        global_provider = MagicMock()

        with patch.object(
            embedding_plan, "get_session_maker", return_value=_maker(rows)
        ), patch.object(
            embedding_plan.embedding_profile_service,
            "get_profile_row",
            new=AsyncMock(return_value=profile),
        ), patch.object(
            embedding_plan.embedding_profile_service,
            "build_index_provider",
            new=AsyncMock(return_value=provider_a),
        ) as build, patch.object(
            embedding_plan, "_vector_dim", return_value=1024
        ), patch.object(
            embedding_plan, "get_embedding_provider", return_value=global_provider
        ):
            plan = await resolve_query_embedding_plan([1, 2, 3])

        groups = {tuple(ids) if ids else None: provider for provider, ids in plan}
        # 同一配置的两本小说合并为一组，共用同一个 provider 实例。
        assert groups[(1, 2)] is provider_a
        assert groups[(3,)] is global_provider
        build.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_missing_profile_falls_back_to_global_provider(self):
        rows = [SimpleNamespace(id=1, embedding_profile_id="gone")]
        global_provider = MagicMock()
        with patch.object(
            embedding_plan, "get_session_maker", return_value=_maker(rows)
        ), patch.object(
            embedding_plan.embedding_profile_service,
            "get_profile_row",
            new=AsyncMock(return_value=None),
        ), patch.object(
            embedding_plan, "get_embedding_provider", return_value=global_provider
        ):
            plan = await resolve_query_embedding_plan([1])

        assert plan == [(global_provider, [1])]

    @pytest.mark.asyncio
    async def test_provider_build_failure_falls_back_to_global_provider(self):
        rows = [SimpleNamespace(id=1, embedding_profile_id="p-a")]
        profile = SimpleNamespace(id="p-a", model="model-a")
        global_provider = MagicMock()

        with patch.object(
            embedding_plan, "get_session_maker", return_value=_maker(rows)
        ), patch.object(
            embedding_plan.embedding_profile_service,
            "get_profile_row",
            new=AsyncMock(return_value=profile),
        ), patch.object(
            embedding_plan.embedding_profile_service,
            "build_index_provider",
            new=AsyncMock(side_effect=RuntimeError("secret missing")),
        ), patch.object(
            embedding_plan, "_vector_dim", return_value=1024
        ), patch.object(
            embedding_plan, "get_embedding_provider", return_value=global_provider
        ):
            plan = await resolve_query_embedding_plan([1])

        assert plan == [(global_provider, [1])]

    @pytest.mark.asyncio
    async def test_database_failure_falls_back_to_global_provider(self):
        global_provider = MagicMock()

        def _boom():
            raise RuntimeError("db down")

        with patch.object(
            embedding_plan, "get_session_maker", side_effect=_boom
        ), patch.object(
            embedding_plan, "get_embedding_provider", return_value=global_provider
        ):
            plan = await resolve_query_embedding_plan([1])

        assert plan == [(global_provider, [1])]
