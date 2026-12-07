"""词嵌入配置子路由：独立 CRUD 与向量模型列表拉取。"""
import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.models.schemas import (
    ModelProfileCreate,
    ModelProfileListModelsRequest,
    ModelProfileListModelsResponse,
    ModelProfileResponse,
    ModelProfileUpdate,
)
from app.services import embedding_profile as profile_service
from app.services.embedding_profile import EmbeddingModelListUnsupportedError
from app.services.llm import is_e2e_mock_request
from app.services.model_profile import (
    ModelListUnavailableError,
    ModelProfileDefaultConflictError,
    ModelProfileInvalidInputError,
    ModelProfileNotFoundError,
    ModelProfileSecretError,
)

router = APIRouter()

# E2E 默认跳过真实探测（服务商地址都是假域名），该头可显式要求走真实探测。
_E2E_REAL_PROBE_HEADER = "x-e2e-embedding-probe"


def _should_validate(request: Request) -> bool:
    """是否在保存前真实探测端点可用性。"""
    if not is_e2e_mock_request(request):
        return True
    return request.headers.get(_E2E_REAL_PROBE_HEADER, "").lower() == "real"


@router.get(
    "/api/embedding-profiles",
    response_model=list[ModelProfileResponse],
    tags=["embedding-models"],
)
async def list_profiles(
    db: AsyncSession = Depends(get_db),
) -> list[ModelProfileResponse]:
    """列出全部词嵌入配置。"""
    return await profile_service.list_profiles(db)


@router.post(
    "/api/embedding-profiles/models",
    response_model=ModelProfileListModelsResponse,
    tags=["embedding-models"],
)
async def list_remote_models(
    payload: ModelProfileListModelsRequest,
    db: AsyncSession = Depends(get_db),
) -> ModelProfileListModelsResponse:
    """拉取远端 provider 的可用模型列表。"""
    try:
        models = await profile_service.list_remote_models(db, payload)
    except EmbeddingModelListUnsupportedError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ModelProfileInvalidInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ModelProfileSecretError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ModelListUnavailableError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502, detail=f"拉取向量模型列表失败：{exc}"
        ) from exc
    return ModelProfileListModelsResponse(models=models)


@router.post(
    "/api/embedding-profiles",
    response_model=ModelProfileResponse,
    status_code=201,
    tags=["embedding-models"],
)
async def create_profile(
    payload: ModelProfileCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> ModelProfileResponse:
    """新建词嵌入配置。"""
    try:
        return await profile_service.create_profile(
            db, payload, validate=_should_validate(request)
        )
    except ModelProfileInvalidInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ModelProfileSecretError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put(
    "/api/embedding-profiles/{profile_id}",
    response_model=ModelProfileResponse,
    tags=["embedding-models"],
)
async def update_profile(
    profile_id: str,
    payload: ModelProfileUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> ModelProfileResponse:
    """更新指定词嵌入配置。"""
    try:
        return await profile_service.update_profile(
            db, profile_id, payload, validate=_should_validate(request)
        )
    except ModelProfileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ModelProfileInvalidInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ModelProfileSecretError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete(
    "/api/embedding-profiles/{profile_id}",
    status_code=204,
    tags=["embedding-models"],
)
async def delete_profile(
    profile_id: str,
    db: AsyncSession = Depends(get_db),
) -> None:
    """删除指定词嵌入配置。"""
    try:
        await profile_service.delete_profile(db, profile_id)
    except ModelProfileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ModelProfileDefaultConflictError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put(
    "/api/embedding-profiles/{profile_id}/default",
    response_model=ModelProfileResponse,
    tags=["embedding-models"],
)
async def set_default_profile(
    profile_id: str,
    db: AsyncSession = Depends(get_db),
) -> ModelProfileResponse:
    """将指定词嵌入配置设为默认。"""
    try:
        return await profile_service.set_default_profile(db, profile_id)
    except ModelProfileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
