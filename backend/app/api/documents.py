"""文档路由层：仅做 HTTP 适配、依赖注入和服务调用。"""
from typing import Optional

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.models.schemas import (
    DocumentReindexRequest,
    DocumentResponse,
    PaginatedDocumentsResponse,
)
from app.services import documents as document_service
from app.services.documents import (
    ALLOWED_COVER_EXTS,
    CoverTooLargeError,
    CoverTypeError,
    DocumentBusyError,
    DocumentNotFoundError,
    DocumentTitleError,
    EmbeddingDimensionMismatchError,
    EmbeddingProfileInvalidError,
)
from app.services.llm import is_e2e_mock_request

router = APIRouter()
settings = get_settings()

_ALLOWED_FILE_TYPES = {"txt", "md", "pdf", "docx"}


@router.post("/upload", response_model=DocumentResponse)
async def upload_document(  # noqa: PLR0917  # 依赖注入参数无法合并
    request: Request,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    cover: Optional[UploadFile] = File(None),
    title: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db),
) -> DocumentResponse:
    """上传小说正文（必填）与封面（可选，#48）。

    校验顺序（#48）：先正文 type/size → 读正文 → 再封面 ext/size → 读封面。
    封面非法返回 400，不落库、不写文件。

    #53：``title`` 为小说名（管理端表单必填）；API 层缺省时回退文件名去扩展名。

    #63：上传与索引分离——落库（pending/0）后立即返回，解析/分块/embedding/
    向量写入整体移入后台任务。

    #80：``X-E2E-Test`` 头在路由层解析为 ``e2e_mock`` 透传后台任务，
    使 E2E 下图谱抽取走 MockLLMProvider（确定性三元组）。
    """
    if file.size and file.size > settings.max_file_size:
        raise HTTPException(status_code=400, detail="File too large")

    file_ext = file.filename.split(".")[-1].lower()
    if file_ext not in _ALLOWED_FILE_TYPES:
        raise HTTPException(status_code=400, detail=f"Unsupported file type: {file_ext}")

    content = await file.read()

    # 封面校验：扩展名白名单 → size → 读内容后按实际长度复核（#48）。
    cover_content: Optional[bytes] = None
    cover_ext: Optional[str] = None
    if cover is not None:
        cover_ext = cover.filename.rsplit(".", 1)[-1].lower() if "." in cover.filename else ""
        if cover_ext not in ALLOWED_COVER_EXTS:
            raise HTTPException(
                status_code=400, detail=f"Unsupported cover type: {cover_ext}"
            )
        if cover.size and cover.size > settings.cover_max_size:
            raise HTTPException(status_code=400, detail="Cover too large")
        cover_content = await cover.read()
        if len(cover_content) > settings.cover_max_size:
            raise HTTPException(status_code=400, detail="Cover too large")

    try:
        document = await document_service.upload_document(
            filename=file.filename,
            file_ext=file_ext,
            content=content,
            db=db,
            cover_content=cover_content,
            cover_ext=cover_ext,
            title=title,
        )
    except CoverTypeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except CoverTooLargeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # #63：索引处理移入后台任务；响应只等落库（秒级返回）。
    # #80：E2E mock 标志由请求头解析（后台任务无 request 上下文）。
    background_tasks.add_task(
        document_service.process_document_index,
        document.id,
        e2e_mock=is_e2e_mock_request(request),
    )
    return document


@router.get("", response_model=PaginatedDocumentsResponse)
async def list_documents(
    page: int = 1,
    page_size: int = 10,
    all_statuses: bool = False,
    db: AsyncSession = Depends(get_db),
) -> PaginatedDocumentsResponse:
    """#63：前台书架默认仅返回 ``ready`` 小说；``all_statuses=true`` 时返回全量视图。

    全量视图含 pending/processing/failed 状态的小说（管理端使用）。
    """
    return await document_service.list_documents(
        db=db,
        page=page,
        page_size=page_size,
        all_statuses=all_statuses,
    )


@router.get("/{document_id}", response_model=DocumentResponse)
async def get_document(
    document_id: int,
    db: AsyncSession = Depends(get_db),
) -> DocumentResponse:
    """单文档详情：管理端编辑页按 id 拉取预填数据。不存在返回 404。"""
    try:
        return await document_service.get_document(db=db, document_id=document_id)
    except DocumentNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.patch("/{document_id}", response_model=DocumentResponse)
async def update_document(
    document_id: int,
    title: Optional[str] = Form(None),
    cover: Optional[UploadFile] = File(None),
    db: AsyncSession = Depends(get_db),
) -> DocumentResponse:
    """编辑小说（#53）：仅改小说名与换封面，正文不可换。

    校验顺序：先封面 ext/size → 读封面 → 服务层编辑（title 缺省表示不修改）。
    非法输入返回 400；文档不存在返回 404。
    """
    cover_content: Optional[bytes] = None
    cover_ext: Optional[str] = None
    if cover is not None:
        cover_ext = cover.filename.rsplit(".", 1)[-1].lower() if "." in cover.filename else ""
        if cover_ext not in ALLOWED_COVER_EXTS:
            raise HTTPException(
                status_code=400, detail=f"Unsupported cover type: {cover_ext}"
            )
        if cover.size and cover.size > settings.cover_max_size:
            raise HTTPException(status_code=400, detail="Cover too large")
        cover_content = await cover.read()
        if len(cover_content) > settings.cover_max_size:
            raise HTTPException(status_code=400, detail="Cover too large")

    try:
        return await document_service.update_document(
            db=db,
            document_id=document_id,
            title=title,
            cover_content=cover_content,
            cover_ext=cover_ext,
        )
    except DocumentNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DocumentTitleError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except CoverTypeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except CoverTooLargeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/{document_id}")
async def delete_document(
    document_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """删除小说及其全部索引数据；不存在返回 404。"""
    try:
        await document_service.delete_document(db=db, document_id=document_id)
    except DocumentNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"message": "Document deleted"}


@router.post("/{document_id}/reindex", response_model=DocumentResponse)
async def reindex_document(
    document_id: int,
    request: Request,
    background_tasks: BackgroundTasks,
    payload: Optional[DocumentReindexRequest] = None,
    db: AsyncSession = Depends(get_db),
) -> DocumentResponse:
    """重建索引：可重新选择词嵌入模型，重置 pending 并重新入队后台处理。

    与首次上传共用同一处理链路，进度照常写回小说表；``ready``/``failed``/
    ``pending`` 均可重建，仅 ``processing``（正在索引）返回 409。

    选中词嵌入配置时先校验维度：所选模型输出维度必须与现有向量列一致，
    否则返回 400（维度不同会触发向量表删表重建，清空全部小说向量）。

    #80：E2E mock 标志与上传端点一致，由请求头解析透传；mock 下不真实
    调用服务商端点，沿用全局 provider 生成向量。
    """
    e2e_mock = is_e2e_mock_request(request)
    embedding_profile_id = (
        payload.embedding_profile_id if payload is not None else None
    )

    try:
        if embedding_profile_id:
            await document_service.validate_rebuild_embedding(
                db, embedding_profile_id, e2e_mock=e2e_mock
            )
        document = await document_service.requeue_document_index(
            db=db,
            document_id=document_id,
            embedding_profile_id=embedding_profile_id,
        )
    except DocumentNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DocumentBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (EmbeddingProfileInvalidError, EmbeddingDimensionMismatchError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # 与首次上传共用同一后台处理链路；所选配置透传给后台任务。
    background_tasks.add_task(
        document_service.process_document_index,
        document.id,
        e2e_mock=e2e_mock,
        embedding_profile_id=embedding_profile_id,
    )
    return document
