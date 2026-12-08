"""重排模型配置子路由：独立 CRUD 与官方重排模型候选。"""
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
from app.services import rerank_profile as profile_service
from app.services.llm import is_e2e_mock_request
from app.services.model_profile import (
    ModelProfileDefaultConflictError,
    ModelProfileInvalidInputError,
    ModelProfileNotFoundError,
    ModelProfileSecretError,
)
from app.services.rerank_profile import RerankModelListUnsupportedError

router = APIRouter()

_E2E_REAL_PROBE_HEADER = "x-e2e-rerank-probe"


def _should_validate(request: Request) -> bool:
    """E2E 默认跳过真实探测，显式请求头可强制启用。"""
    if not is_e2e_mock_request(request):
        return True
    return request.headers.get(_E2E_REAL_PROBE_HEADER, "").lower() == "real"


@router.get(
    "/api/rerank-profiles",
    response_model=list[ModelProfileResponse],
    tags=["rerank-models"],
)
async def list_profiles(
    db: AsyncSession = Depends(get_db),
) -> list[ModelProfileResponse]:
    """列出全部重排配置。"""
    return await profile_service.list_profiles(db)


@router.post(
    "/api/rerank-profiles/models",
    response_model=ModelProfileListModelsResponse,
    tags=["rerank-models"],
)
async def list_remote_models(
    payload: ModelProfileListModelsRequest,
    db: AsyncSession = Depends(get_db),
) -> ModelProfileListModelsResponse:
    """返回服务商官方支持的文本重排模型候选。"""
    try:
        models = await profile_service.list_remote_models(db, payload)
    except (RerankModelListUnsupportedError, ModelProfileInvalidInputError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ModelProfileListModelsResponse(models=models)


@router.post(
    "/api/rerank-profiles",
    response_model=ModelProfileResponse,
    status_code=201,
    tags=["rerank-models"],
)
async def create_profile(
    payload: ModelProfileCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> ModelProfileResponse:
    """新建重排配置，保存前真实探测两条短文档。"""
    try:
        return await profile_service.create_profile(
            db, payload, validate=_should_validate(request)
        )
    except ModelProfileInvalidInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ModelProfileSecretError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put(
    "/api/rerank-profiles/{profile_id}",
    response_model=ModelProfileResponse,
    tags=["rerank-models"],
)
async def update_profile(
    profile_id: str,
    payload: ModelProfileUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> ModelProfileResponse:
    """更新指定重排配置。"""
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
    "/api/rerank-profiles/{profile_id}",
    status_code=204,
    tags=["rerank-models"],
)
async def delete_profile(
    profile_id: str,
    db: AsyncSession = Depends(get_db),
) -> None:
    """删除指定重排配置。"""
    try:
        await profile_service.delete_profile(db, profile_id)
    except ModelProfileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ModelProfileDefaultConflictError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put(
    "/api/rerank-profiles/{profile_id}/default",
    response_model=ModelProfileResponse,
    tags=["rerank-models"],
)
async def set_default_profile(
    profile_id: str,
    db: AsyncSession = Depends(get_db),
) -> ModelProfileResponse:
    """将指定重排配置设为默认。"""
    try:
        return await profile_service.set_default_profile(db, profile_id)
    except ModelProfileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
