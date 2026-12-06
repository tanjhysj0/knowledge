"""#48：上传路由层双文件（正文 + 可选封面）适配测试。

#63：上传成功后索引处理经 ``BackgroundTasks`` 入队，响应只等落库。
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.api import documents as documents_api
from app.services import documents as document_service
from app.services.documents import (
    DocumentBusyError,
    DocumentNotFoundError,
    EmbeddingDimensionMismatchError,
    EmbeddingProfileInvalidError,
)


def _fake_background_tasks():
    """#63：假 BackgroundTasks，记录 add_task 调用。"""
    return SimpleNamespace(add_task=MagicMock())


def _uploaded_document(document_id=42):
    """#63：路由取 ``document.id`` 入队，返回值须携带 id。"""
    return SimpleNamespace(id=document_id)


class _FakeUploadFile:
    """Stand-in for starlette ``UploadFile``。"""

    def __init__(self, filename, content=b"", size=None):
        self.filename = filename
        self._content = content
        self.size = size if size is not None else len(content)

    async def read(self):
        return self._content


class TestUploadRouteCoverForwarding:
    """路由层：multipart 解析后向 service 转发双文件字段。"""

    @pytest.mark.asyncio
    async def test_forwards_cover_content_and_ext_to_service(self):
        file = _FakeUploadFile(filename="novel.txt", content=b"novel body")
        cover = _FakeUploadFile(filename="book.png", content=b"\x89PNG fake")

        with patch.object(
            document_service,
            "upload_document",
            new=AsyncMock(return_value=_uploaded_document()),
        ) as mock_upload:
            await documents_api.upload_document(
                request=None, file=file, cover=cover, db=object(),
                background_tasks=_fake_background_tasks(),
            )

        kwargs = mock_upload.await_args.kwargs
        assert kwargs["cover_content"] == b"\x89PNG fake"
        assert kwargs["cover_ext"] == "png"
        assert kwargs["content"] == b"novel body"

    @pytest.mark.asyncio
    async def test_omits_cover_fields_when_no_cover_uploaded(self):
        file = _FakeUploadFile(filename="novel.txt", content=b"novel body")

        with patch.object(
            document_service,
            "upload_document",
            new=AsyncMock(return_value=_uploaded_document()),
        ) as mock_upload:
            await documents_api.upload_document(
                request=None, file=file, cover=None, db=object(),
                background_tasks=_fake_background_tasks(),
            )

        kwargs = mock_upload.await_args.kwargs
        assert kwargs["cover_content"] is None
        assert kwargs["cover_ext"] is None

    @pytest.mark.asyncio
    async def test_rejects_invalid_cover_type_with_400(self):
        file = _FakeUploadFile(filename="novel.txt", content=b"novel body")
        cover = _FakeUploadFile(filename="book.gif", content=b"GIF89a")

        with patch.object(
            document_service, "upload_document", new=AsyncMock()
        ) as mock_upload:
            with pytest.raises(HTTPException) as exc:
                await documents_api.upload_document(
                    request=None, file=file, cover=cover, db=object(),
                    background_tasks=_fake_background_tasks(),
                )

        assert exc.value.status_code == 400
        assert "gif" in str(exc.value.detail)
        mock_upload.assert_not_called()

    @pytest.mark.asyncio
    async def test_rejects_oversized_cover_with_400(self, monkeypatch):
        monkeypatch.setattr(documents_api.settings, "cover_max_size", 10)
        file = _FakeUploadFile(filename="novel.txt", content=b"novel body")
        cover = _FakeUploadFile(filename="book.png", content=b"x" * 11)

        with patch.object(
            document_service, "upload_document", new=AsyncMock()
        ) as mock_upload:
            with pytest.raises(HTTPException) as exc:
                await documents_api.upload_document(
                    request=None, file=file, cover=cover, db=object(),
                    background_tasks=_fake_background_tasks(),
                )

        assert exc.value.status_code == 400
        mock_upload.assert_not_called()


class TestUploadRouteBackgroundIndexing:
    """#63：上传成功后经 BackgroundTasks 入队索引任务。"""

    @pytest.mark.asyncio
    async def test_enqueues_index_task_with_document_id(self):
        file = _FakeUploadFile(filename="novel.txt", content=b"novel body")
        background_tasks = _fake_background_tasks()

        with patch.object(
            document_service,
            "upload_document",
            new=AsyncMock(return_value=_uploaded_document(42)),
        ):
            result = await documents_api.upload_document(
                request=None, file=file, cover=None, db=object(),
                background_tasks=background_tasks,
            )

        # #80：无 E2E 头时 e2e_mock 为 False。
        background_tasks.add_task.assert_called_once_with(
            document_service.process_document_index, 42, e2e_mock=False
        )
        assert result.id == 42

    @pytest.mark.asyncio
    async def test_e2e_header_forwards_mock_flag(self):
        """#80：携带 ``X-E2E-Test: true`` 时后台任务收到 ``e2e_mock=True``。"""
        from tests.test_mock_provider import _make_request

        file = _FakeUploadFile(filename="novel.txt", content=b"novel body")
        background_tasks = _fake_background_tasks()

        with patch.object(
            document_service,
            "upload_document",
            new=AsyncMock(return_value=_uploaded_document(42)),
        ):
            await documents_api.upload_document(
                request=_make_request({"x-e2e-test": "true"}),
                file=file,
                cover=None,
                db=object(),
                background_tasks=background_tasks,
            )

        background_tasks.add_task.assert_called_once_with(
            document_service.process_document_index, 42, e2e_mock=True
        )

    @pytest.mark.asyncio
    async def test_does_not_enqueue_when_cover_invalid(self):
        file = _FakeUploadFile(filename="novel.txt", content=b"novel body")
        cover = _FakeUploadFile(filename="book.gif", content=b"GIF89a")
        background_tasks = _fake_background_tasks()

        with patch.object(
            document_service, "upload_document", new=AsyncMock()
        ):
            with pytest.raises(HTTPException):
                await documents_api.upload_document(
                    request=None, file=file, cover=cover, db=object(),
                    background_tasks=background_tasks,
                )

        background_tasks.add_task.assert_not_called()


class TestListRouteStatusFilter:
    """#63：``all_statuses`` 查询参数透传 service。"""

    @pytest.mark.asyncio
    async def test_defaults_to_ready_only(self):
        with patch.object(
            document_service, "list_documents", new=AsyncMock(return_value="ok")
        ) as mock_list:
            await documents_api.list_documents(db=object())

        kwargs = mock_list.await_args.kwargs
        assert kwargs["all_statuses"] is False

    @pytest.mark.asyncio
    async def test_all_statuses_true_forwarded(self):
        with patch.object(
            document_service, "list_documents", new=AsyncMock(return_value="ok")
        ) as mock_list:
            await documents_api.list_documents(db=object(), all_statuses=True)

        kwargs = mock_list.await_args.kwargs
        assert kwargs["all_statuses"] is True


class TestReindexRoute:
    """重建索引——可选词嵌入配置、维度校验与处理中拒绝。"""

    @pytest.mark.asyncio
    async def test_reindex_enqueues_index_task_and_returns_document(self):
        background_tasks = _fake_background_tasks()

        with patch.object(
            document_service,
            "requeue_document_index",
            new=AsyncMock(return_value=_uploaded_document(42)),
        ):
            result = await documents_api.reindex_document(
                request=None,
                document_id=42,
                db=object(),
                background_tasks=background_tasks,
            )

        # #80：无 E2E 头时 e2e_mock 为 False；未选配置时沿用当前模型。
        background_tasks.add_task.assert_called_once_with(
            document_service.process_document_index,
            42,
            e2e_mock=False,
            embedding_profile_id=None,
        )
        assert result.id == 42

    @pytest.mark.asyncio
    async def test_reindex_forwards_selected_embedding_profile(self):
        background_tasks = _fake_background_tasks()
        payload = SimpleNamespace(embedding_profile_id="profile-1")

        with patch.object(
            document_service,
            "validate_rebuild_embedding",
            new=AsyncMock(),
        ) as mock_validate, patch.object(
            document_service,
            "requeue_document_index",
            new=AsyncMock(return_value=_uploaded_document(42)),
        ) as mock_requeue:
            await documents_api.reindex_document(
                request=None,
                document_id=42,
                db=object(),
                background_tasks=background_tasks,
                payload=payload,
            )

        # 先校验（存在性 + 维度），通过后才重置并入队。
        mock_validate.assert_awaited_once()
        assert mock_validate.await_args.args[1] == "profile-1"
        assert mock_requeue.await_args.kwargs["embedding_profile_id"] == "profile-1"
        background_tasks.add_task.assert_called_once_with(
            document_service.process_document_index,
            42,
            e2e_mock=False,
            embedding_profile_id="profile-1",
        )

    @pytest.mark.asyncio
    async def test_reindex_dimension_mismatch_returns_400(self):
        background_tasks = _fake_background_tasks()

        with patch.object(
            document_service,
            "validate_rebuild_embedding",
            new=AsyncMock(
                side_effect=EmbeddingDimensionMismatchError(
                    "所选模型输出 1536 维向量，与现有索引 1024 维不一致"
                )
            ),
        ), patch.object(
            document_service,
            "requeue_document_index",
            new=AsyncMock(),
        ) as mock_requeue:
            with pytest.raises(HTTPException) as exc:
                await documents_api.reindex_document(
                    request=None,
                    document_id=42,
                    db=object(),
                    background_tasks=background_tasks,
                    payload=SimpleNamespace(embedding_profile_id="profile-1"),
                )

        assert exc.value.status_code == 400
        assert "1536" in exc.value.detail
        # 校验失败不得重置状态，也不得入队后台任务。
        mock_requeue.assert_not_awaited()
        background_tasks.add_task.assert_not_called()

    @pytest.mark.asyncio
    async def test_reindex_missing_document_returns_404(self):
        with patch.object(
            document_service,
            "requeue_document_index",
            new=AsyncMock(side_effect=DocumentNotFoundError("Document not found")),
        ):
            with pytest.raises(HTTPException) as exc:
                await documents_api.reindex_document(
                    request=None,
                    document_id=99,
                    db=object(),
                    background_tasks=_fake_background_tasks(),
                )

        assert exc.value.status_code == 404

    @pytest.mark.asyncio
    async def test_reindex_processing_document_returns_409(self):
        background_tasks = _fake_background_tasks()

        with patch.object(
            document_service,
            "requeue_document_index",
            new=AsyncMock(
                side_effect=DocumentBusyError("文档正在索引中，请稍后重建")
            ),
        ):
            with pytest.raises(HTTPException) as exc:
                await documents_api.reindex_document(
                    request=None,
                    document_id=42,
                    db=object(),
                    background_tasks=background_tasks,
                )

        assert exc.value.status_code == 409
        # 被拒绝时不得入队索引任务。
        background_tasks.add_task.assert_not_called()

    @pytest.mark.asyncio
    async def test_reindex_invalid_embedding_profile_returns_400(self):
        background_tasks = _fake_background_tasks()

        with patch.object(
            document_service,
            "validate_rebuild_embedding",
            new=AsyncMock(
                side_effect=EmbeddingProfileInvalidError("词嵌入配置 missing 不存在")
            ),
        ):
            with pytest.raises(HTTPException) as exc:
                await documents_api.reindex_document(
                    request=None,
                    document_id=42,
                    db=object(),
                    background_tasks=background_tasks,
                    payload=SimpleNamespace(embedding_profile_id="missing"),
                )

        assert exc.value.status_code == 400
        background_tasks.add_task.assert_not_called()
