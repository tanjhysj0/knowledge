"""对话前置校验：小说必须已记录词嵌入模型，否则阻止对话并提示重建索引。"""
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.api.v1 import chat as chat_module
from app.models.schemas import ChatRequest
from app.services import chat as chat_service


class _Result:
    """最小结果集：支持 ``scalars().all()``。"""

    def __init__(self, values):
        self._values = values

    def scalars(self):
        return self

    def all(self):
        return self._values


def _db(missing_ids):
    db = MagicMock()
    db.execute = AsyncMock(return_value=_Result(missing_ids))
    db.add = MagicMock()
    db.flush = AsyncMock()
    db.commit = AsyncMock()
    db.rollback = AsyncMock()
    return db


class TestEnsureDocumentsEmbeddingReady:
    @pytest.mark.asyncio
    async def test_raises_when_document_has_no_embedding_model(self):
        with pytest.raises(chat_service.DocumentEmbeddingNotReadyError) as exc_info:
            await chat_service._ensure_documents_embedding_ready(_db([3]), [3])

        assert "重建索引" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_passes_when_all_documents_record_model(self):
        await chat_service._ensure_documents_embedding_ready(_db([]), [1, 2])

    @pytest.mark.asyncio
    async def test_skips_database_query_without_documents(self):
        db = _db([])

        await chat_service._ensure_documents_embedding_ready(db, [])

        db.execute.assert_not_awaited()


class TestStreamAnswerGuard:
    @pytest.mark.asyncio
    async def test_stream_emits_error_and_skips_retrieval(self):
        guard_error = chat_service.DocumentEmbeddingNotReadyError(
            "该小说尚未记录词嵌入模型，请先在小说管理中重建索引后再对话"
        )

        with patch.object(
            chat_service, "_ensure_conversation", new=AsyncMock()
        ), patch.object(
            chat_service,
            "_filter_ready_document_ids",
            new=AsyncMock(return_value=[1]),
        ), patch.object(
            chat_service,
            "_ensure_documents_embedding_ready",
            new=AsyncMock(side_effect=guard_error),
        ), patch(
            "app.services.rag.RAGService.aretrieve", new=AsyncMock()
        ) as retrieve:
            events = [
                event
                async for event in chat_service.stream_answer("你好", [1], 1, _db([]))
            ]

        assert [event["event"] for event in events] == ["error"]
        payload = json.loads(events[0]["data"])
        assert "重建索引" in payload["error"]
        retrieve.assert_not_awaited()


class TestChatRouteGuard:
    @pytest.mark.asyncio
    async def test_v1_chat_returns_409_when_embedding_missing(self):
        payload = ChatRequest(message="你好", document_ids=[1], conversation_id=1)

        with patch.object(
            chat_module, "is_llm_configured", return_value=(True, "")
        ), patch.object(
            chat_module.chat_service,
            "ask",
            new=AsyncMock(
                side_effect=chat_service.DocumentEmbeddingNotReadyError(
                    "该小说尚未记录词嵌入模型，请先在小说管理中重建索引后再对话"
                )
            ),
        ):
            with pytest.raises(HTTPException) as exc_info:
                await chat_module.chat(
                    request=MagicMock(), payload=payload, db=MagicMock()
                )

        assert exc_info.value.status_code == 409
        assert "重建索引" in exc_info.value.detail
