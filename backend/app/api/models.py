"""模型配置子路由：``/api/model-profiles`` CRUD + 远程模型列表拉取。

数据结构对齐 ../Euler（base_url / models / secret_kind / secret_ref，api_key
加密存库不回显），并按项目需求保留 ``is_default`` 与「设默认」端点。
全部写路径提交成功后调用 :func:`_sync_runtime`：把默认配置镜像进运行时
单例并重建 provider 实例，保证「修改后下一次对话生效」无需重启。
"""
import httpx
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.models.schemas import (
    ModelProfileCreate,
    ModelProfileListModelsRequest,
    ModelProfileListModelsResponse,
    ModelProfileResponse,
    ModelProfileUpdate,
)
from app.services import model_profile as profile_service
from app.services.llm import reset_providers
from app.services.model_profile import (
    ModelListUnavailableError,
    ModelProfileDefaultConflictError,
    ModelProfileInvalidInputError,
    ModelProfileNotFoundError,
    ModelProfileSecretError,
)

router = APIRouter()


async def _sync_runtime(db: AsyncSession) -> None:
    """写路径收尾：默认配置 → 运行时单例，并重建 provider 实例。"""
    await profile_service.sync_runtime_from_db(db)
    reset_providers()


@router.get(
    "/api/model-profiles",
    response_model=list[ModelProfileResponse],
    tags=["models"],
)
async def list_profiles(
    db: AsyncSession = Depends(get_db),
) -> list[ModelProfileResponse]:
    """模型配置列表（不含 API Key）。"""
    return await profile_service.list_profiles(db)


@router.post(
    "/api/model-profiles/models",
    response_model=ModelProfileListModelsResponse,
    tags=["models"],
)
async def list_remote_models(
    payload: ModelProfileListModelsRequest,
    db: AsyncSession = Depends(get_db),
) -> ModelProfileListModelsResponse:
    """代理拉取兼容 OpenAI 的 ``{base_url}/models`` 模型列表。"""
    try:
        models = await profile_service.list_remote_models(db, payload)
    except ModelProfileInvalidInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ModelProfileSecretError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ModelListUnavailableError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502, detail=f"拉取模型列表失败：{exc}"
        ) from exc
    return ModelProfileListModelsResponse(models=models)


@router.post(
    "/api/model-profiles",
    response_model=ModelProfileResponse,
    status_code=201,
    tags=["models"],
)
async def create_profile(
    payload: ModelProfileCreate,
    db: AsyncSession = Depends(get_db),
) -> ModelProfileResponse:
    """新增模型配置。"""
    try:
        response = await profile_service.create_profile(db, payload)
    except ModelProfileInvalidInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ModelProfileSecretError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await _sync_runtime(db)
    return response


@router.put(
    "/api/model-profiles/{profile_id}",
    response_model=ModelProfileResponse,
    tags=["models"],
)
async def update_profile(
    profile_id: str,
    payload: ModelProfileUpdate,
    db: AsyncSession = Depends(get_db),
) -> ModelProfileResponse:
    """编辑模型配置：api_key 留空 = 保持原值。"""
    try:
        response = await profile_service.update_profile(db, profile_id, payload)
    except ModelProfileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ModelProfileInvalidInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ModelProfileSecretError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await _sync_runtime(db)
    return response


@router.delete(
    "/api/model-profiles/{profile_id}",
    status_code=204,
    tags=["models"],
)
async def delete_profile(
    profile_id: str,
    db: AsyncSession = Depends(get_db),
) -> None:
    """删除模型配置：默认且仍有其它记录 → 400；仅剩一条默认允许删除。"""
    try:
        await profile_service.delete_profile(db, profile_id)
    except ModelProfileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ModelProfileDefaultConflictError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await _sync_runtime(db)


@router.put(
    "/api/model-profiles/{profile_id}/default",
    response_model=ModelProfileResponse,
    tags=["models"],
)
async def set_default_profile(
    profile_id: str,
    db: AsyncSession = Depends(get_db),
) -> ModelProfileResponse:
    """设默认：原子地把其它记录 is_default 置 false。"""
    try:
        response = await profile_service.set_default_profile(db, profile_id)
    except ModelProfileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await _sync_runtime(db)
    return response
