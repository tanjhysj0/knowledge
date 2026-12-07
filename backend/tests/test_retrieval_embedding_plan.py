"""检索侧词嵌入模型解析：按小说记录的配置分组生成 query 向量。

覆盖：
- 未限定小说时沿用全局 provider；
- 多本小说按各自 ``embedding_profile_id`` 分组，同配置合并一组；
- 文档有 ``profile_id`` 但配置已删除 / 构造失败时，**不降级全局模型**
  （向量空间不匹配会污染召回），跳过该组由 BM25 兜底；
- 文档无 ``profile_id`` 时沿用全局 provider（与建索引一致）。
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.retrieval import embedding_plan
from app.services.retrieval.embedding_plan import (
    EmbeddingProfileResolutionError,
    resolve_query_embedding_plan,
)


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
    async def test_missing_profile_skips_group_without_fallback(self):
        """配置已删除：不降级全局模型，跳过该组避免向量空间不匹配。"""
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
        ) as get_global:
            plan = await resolve_query_embedding_plan([1])

        assert plan == []
        get_global.assert_not_called()

    @pytest.mark.asyncio
    async def test_provider_build_failure_skips_group_without_fallback(self):
        """配置存在但构造失败（密钥/端点异常）：同样不降级全局。"""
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
        ) as get_global:
            plan = await resolve_query_embedding_plan([1])

        assert plan == []
        get_global.assert_not_called()

    @pytest.mark.asyncio
    async def test_mixed_valid_and_missing_profiles(self):
        """部分配置有效、部分失效：有效组正常检索，失效组被跳过。"""
        rows = [
            SimpleNamespace(id=1, embedding_profile_id="p-good"),
            SimpleNamespace(id=2, embedding_profile_id="p-gone"),
            SimpleNamespace(id=3, embedding_profile_id=None),
        ]
        profile = SimpleNamespace(id="p-good", model="model-a")
        provider_good = MagicMock()
        global_provider = MagicMock()

        def fake_get_row(db, pid):
            return profile if pid == "p-good" else None

        with patch.object(
            embedding_plan, "get_session_maker", return_value=_maker(rows)
        ), patch.object(
            embedding_plan.embedding_profile_service,
            "get_profile_row",
            new=AsyncMock(side_effect=fake_get_row),
        ), patch.object(
            embedding_plan.embedding_profile_service,
            "build_index_provider",
            new=AsyncMock(return_value=provider_good),
        ), patch.object(
            embedding_plan, "_vector_dim", return_value=1024
        ), patch.object(
            embedding_plan, "get_embedding_provider", return_value=global_provider
        ):
            plan = await resolve_query_embedding_plan([1, 2, 3])

        groups = {tuple(ids): provider for provider, ids in plan}
        assert groups[(1,)] is provider_good
        assert groups[(3,)] is global_provider
        # 失效的 p-gone 组（文档 2）不出现在计划里。
        assert all(2 not in (ids or []) for _, ids in plan)

    @pytest.mark.asyncio
    async def test_database_failure_propagates_without_global_fallback(self):
        """数据库不可用：向上抛出（绝不静默降级全局模型），由调用方决定降级或暴露。"""
        global_provider = MagicMock()

        def _boom():
            raise RuntimeError("db down")

        with patch.object(
            embedding_plan, "get_session_maker", side_effect=_boom
        ), patch.object(
            embedding_plan, "get_embedding_provider", return_value=global_provider
        ) as get_global:
            with pytest.raises(RuntimeError, match="db down"):
                await resolve_query_embedding_plan([1])

        get_global.assert_not_called()

    @pytest.mark.asyncio
    async def test_strict_missing_profile_raises_instead_of_skipping(self):
        """strict 模式（评测）：配置已删除必须抛异常停止测试，不能静默跳过。"""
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
            with pytest.raises(EmbeddingProfileResolutionError, match="gone"):
                await resolve_query_embedding_plan([1], strict=True)

    @pytest.mark.asyncio
    async def test_strict_provider_build_failure_raises(self):
        """strict 模式：配置存在但构造失败（密钥/端点）同样抛异常停止测试。"""
        rows = [SimpleNamespace(id=1, embedding_profile_id="p-a")]
        profile = SimpleNamespace(id="p-a", model="model-a")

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
        ):
            with pytest.raises(EmbeddingProfileResolutionError, match="p-a"):
                await resolve_query_embedding_plan([1], strict=True)

    @pytest.mark.asyncio
    async def test_non_strict_missing_profile_still_skips(self):
        """非 strict（线上）保持原行为：配置失效跳过该组，由 BM25 兜底。"""
        rows = [SimpleNamespace(id=1, embedding_profile_id="gone")]
        with patch.object(
            embedding_plan, "get_session_maker", return_value=_maker(rows)
        ), patch.object(
            embedding_plan.embedding_profile_service,
            "get_profile_row",
            new=AsyncMock(return_value=None),
        ):
            plan = await resolve_query_embedding_plan([1], strict=False)
        assert plan == []
