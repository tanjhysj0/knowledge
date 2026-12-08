"""重排配置应用服务：管理独立配置，并为线上问答构造默认远程重排器。"""
import uuid
from datetime import datetime

import httpx
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.rerank_profile import RerankProfile
from app.models.schemas import (
    ModelProfileCreate,
    ModelProfileListModelsRequest,
    ModelProfileResponse,
    ModelProfileUpdate,
)
from app.services import secret_store
from app.services.model_profile import (
    ModelListUnavailableError,
    ModelProfileDefaultConflictError,
    ModelProfileInvalidInputError,
    ModelProfileNotFoundError,
    ModelProfileSecretError,
    normalize_model,
)
from app.services.retrieval.remote_reranker import RemoteReranker

# 官方文档明确支持文本重排的模型候选；未列入的服务商不在前端展示。
_RERANK_MODELS = {
    "https://open.bigmodel.cn/api/paas/v4": ["rerank"],
    "https://dashscope.aliyuncs.com/compatible-api/v1": [
        "qwen3.7-text-rerank",
        "qwen3-rerank",
    ],
    "https://api.siliconflow.cn/v1": [
        "BAAI/bge-reranker-v2-m3",
        "Pro/BAAI/bge-reranker-v2-m3",
        "netease-youdao/bce-reranker-base_v1",
        "Qwen/Qwen3-Reranker-0.6B",
        "Qwen/Qwen3-Reranker-4B",
        "Qwen/Qwen3-Reranker-8B",
    ],
    "https://openrouter.ai/api/v1": ["cohere/rerank-v3.5"],
    "https://api.ppio.com/openai/v1": ["baai/bge-reranker-v2-m3"],
    "https://ai.gitee.com/v1": [
        "bce-reranker-base_v1",
        "bge-reranker-v2-m3",
        "Qwen3-Reranker-0.6B",
        "Qwen3-Reranker-4B",
        "Qwen3-Reranker-8B",
    ],
    "https://api.cohere.com/v2": [
        "rerank-v5.0-pro",
        "rerank-v5.0-fast",
        "rerank-v4.0-pro",
        "rerank-v4.0-fast",
        "rerank-v3.5",
        "rerank-english-v3.0",
        "rerank-multilingual-v3.0",
    ],
    "https://api.jina.ai/v1": ["jina-reranker-v3.5"],
    "https://api.voyageai.com/v1": ["rerank-2.5", "rerank-2.5-lite"],
}
_PROBE_QUERY = "ping"
_PROBE_DOCUMENTS = ["ping", "pong"]


class RerankModelListUnsupportedError(ModelListUnavailableError):
    """自定义端点没有内置重排候选，需要手工录入模型 ID。"""


def _valid_env_name(name: str) -> bool:
    if not name:
        return False
    if not (name[0].isalpha() or name[0] == "_"):
        return False
    return all(char.isalnum() or char == "_" for char in name)


async def _probe_rerank_model(base_url: str, api_key: str, model: str) -> None:
    """保存前真实重排两条短文档，确保端点、密钥和模型组合可用。"""
    reranker = RemoteReranker(base_url=base_url, api_key=api_key, model=model)
    try:
        await reranker.rank(_PROBE_QUERY, _PROBE_DOCUMENTS)
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        raise ModelProfileInvalidInputError(f"模型 {model} 校验失败：{exc}") from exc


def to_response(row: RerankProfile) -> ModelProfileResponse:
    """ORM 行转换为不含 API Key 的响应。"""
    return ModelProfileResponse(
        id=row.id,
        name=row.name,
        base_url=row.base_url,
        model=row.model or "",
        secret_kind=row.secret_kind,
        secret_ref=row.secret_ref,
        is_default=bool(row.is_default),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def list_profile_rows(db: AsyncSession) -> list[RerankProfile]:
    """默认配置排最前，其余按创建时间升序。"""
    result = await db.execute(
        select(RerankProfile).order_by(
            RerankProfile.is_default.desc(), RerankProfile.created_at.asc()
        )
    )
    return list(result.scalars().all())


async def list_profiles(db: AsyncSession) -> list[ModelProfileResponse]:
    """列出全部重排配置。"""
    return [to_response(row) for row in await list_profile_rows(db)]


async def _get_row(db: AsyncSession, profile_id: str) -> RerankProfile | None:
    return await db.get(RerankProfile, profile_id)


async def _resolve_profile_key(db: AsyncSession, row: RerankProfile) -> str:
    try:
        return await secret_store.resolve_secret(db, row.secret_kind, row.secret_ref)
    except (ValueError, RuntimeError) as exc:
        raise ModelProfileSecretError(f"读取重排配置密钥失败: {exc}") from exc


async def create_profile(  # noqa: C901, PLR0912  # 校验、探测、密钥与事务保持同一异常路径
    db: AsyncSession, payload: ModelProfileCreate, *, validate: bool = True
) -> ModelProfileResponse:
    """创建重排配置；首条记录自动成为默认项。"""
    name = (payload.name or "").strip()
    base_url = (payload.base_url or "").strip()
    model = normalize_model(payload.model)
    if not name or not base_url or not model:
        raise ModelProfileInvalidInputError("名称、Base URL 与模型均为必填")

    secret_kind = (payload.secret_kind or "keychain").strip()
    secret_ref = (payload.secret_ref or "").strip()
    api_key = (payload.api_key or "").strip()
    if secret_kind == "keychain":
        if not api_key:
            raise ModelProfileInvalidInputError("keychain 配置必须填写 API Key")
    elif secret_kind == "environment":
        if api_key:
            raise ModelProfileInvalidInputError("environment 配置不应填写 API Key")
        if not _valid_env_name(secret_ref):
            raise ModelProfileInvalidInputError("环境变量名不合法")
    else:
        raise ModelProfileInvalidInputError(f"不支持的 secret_kind: {secret_kind}")

    if validate:
        probe_key = api_key
        if secret_kind == "environment":
            probe_key = secret_store.get_environment_secret(secret_ref) or ""
            if not probe_key:
                raise ModelProfileInvalidInputError(f"环境变量 {secret_ref} 未设置")
        await _probe_rerank_model(base_url, probe_key, model)

    rows = await list_profile_rows(db)
    is_default = bool(payload.is_default) or not rows
    now = datetime.utcnow()
    row = RerankProfile(
        id=str(uuid.uuid4()),
        name=name,
        base_url=base_url,
        model=model,
        secret_kind=secret_kind,
        secret_ref=secret_ref if secret_kind == "environment" else "",
        is_default=is_default,
        created_at=now,
        updated_at=now,
    )
    if secret_kind == "keychain":
        row.secret_ref = f"rerank/{row.id}"
        try:
            await secret_store.set_secret(db, row.secret_ref, api_key)
        except Exception as exc:  # noqa: BLE001
            raise ModelProfileSecretError(f"写入密钥失败: {exc}") from exc
    if is_default and rows:
        await _lock_rows(db)
        await _demote_defaults(db)
    db.add(row)
    try:
        await db.commit()
    except Exception as exc:  # noqa: BLE001
        await db.rollback()
        if secret_kind == "keychain":
            await secret_store.delete_secret(db, row.secret_ref)
        raise ModelProfileInvalidInputError(f"保存重排配置失败: {exc}") from exc
    await db.refresh(row)
    return to_response(row)


async def _resolve_update_probe_key(
    db: AsyncSession,
    row: RerankProfile,
    secret_ref: str,
    api_key: str,
) -> str:
    """按更新后的配置解析探测密钥。"""
    if api_key:
        return api_key
    if row.secret_kind == "environment":
        probe_key = secret_store.get_environment_secret(secret_ref) or ""
        if not probe_key:
            raise ModelProfileSecretError(f"环境变量 {secret_ref} 未设置")
        return probe_key
    return await _resolve_profile_key(db, row)


async def update_profile(  # noqa: C901, PLR0912  # 多字段校验与连接探测保持同一事务边界
    db: AsyncSession,
    profile_id: str,
    payload: ModelProfileUpdate,
    *,
    validate: bool = True,
) -> ModelProfileResponse:
    """更新重排配置，仅连接参数变化时重新探测。"""
    row = await _get_row(db, profile_id)
    if row is None:
        raise ModelProfileNotFoundError(f"重排配置 {profile_id} 不存在")

    name = row.name
    if payload.name is not None:
        name = payload.name.strip()
        if not name:
            raise ModelProfileInvalidInputError("名称不能为空")
    base_url = row.base_url
    if payload.base_url is not None:
        base_url = payload.base_url.strip()
        if not base_url:
            raise ModelProfileInvalidInputError("Base URL 不能为空")
    model = row.model or ""
    if payload.model is not None:
        model = normalize_model(payload.model)
        if not model:
            raise ModelProfileInvalidInputError("模型不能为空")
    secret_ref = row.secret_ref
    if payload.secret_ref is not None and row.secret_kind == "environment":
        secret_ref = payload.secret_ref.strip()
        if not _valid_env_name(secret_ref):
            raise ModelProfileInvalidInputError("环境变量名不合法")

    api_key = (payload.api_key or "").strip()
    if api_key and row.secret_kind == "environment":
        raise ModelProfileInvalidInputError("environment 配置不应填写 API Key")
    connection_changed = (
        payload.base_url is not None or payload.model is not None or bool(api_key)
    )
    if validate and connection_changed:
        probe_key = await _resolve_update_probe_key(db, row, secret_ref, api_key)
        await _probe_rerank_model(base_url, probe_key, model)

    row.name = name
    row.base_url = base_url
    row.model = model
    row.secret_ref = secret_ref
    if api_key:
        try:
            await secret_store.set_secret(db, row.secret_ref, api_key)
        except Exception as exc:  # noqa: BLE001
            raise ModelProfileSecretError(f"写入密钥失败: {exc}") from exc
    row.updated_at = datetime.utcnow()
    await db.commit()
    await db.refresh(row)
    return to_response(row)


async def delete_profile(db: AsyncSession, profile_id: str) -> None:
    """删除重排配置；仍有其它记录时拒绝删除默认项。"""
    row = await _get_row(db, profile_id)
    if row is None:
        raise ModelProfileNotFoundError(f"重排配置 {profile_id} 不存在")
    rows = await list_profile_rows(db)
    if row.is_default and any(item.id != profile_id for item in rows):
        raise ModelProfileDefaultConflictError(
            "默认配置不可删除：请先将其它配置设为默认"
        )
    if row.secret_kind == "keychain":
        try:
            await secret_store.delete_secret(db, row.secret_ref)
        except Exception:  # noqa: BLE001
            pass
    await db.delete(row)
    await db.commit()


async def set_default_profile(
    db: AsyncSession, profile_id: str
) -> ModelProfileResponse:
    """切换唯一默认重排配置。"""
    row = await _get_row(db, profile_id)
    if row is None:
        raise ModelProfileNotFoundError(f"重排配置 {profile_id} 不存在")
    await _lock_rows(db)
    await _demote_defaults(db)
    await db.execute(
        update(RerankProfile)
        .where(RerankProfile.id == profile_id)
        .values(is_default=True)
    )
    await db.commit()
    refreshed = await _get_row(db, profile_id)
    return to_response(refreshed)  # type: ignore[arg-type]


async def _lock_rows(db: AsyncSession) -> None:
    await db.execute(select(RerankProfile.id).with_for_update())


async def _demote_defaults(db: AsyncSession) -> None:
    await db.execute(
        update(RerankProfile)
        .where(RerankProfile.is_default.is_(True))
        .values(is_default=False)
    )


async def list_remote_models(
    _db: AsyncSession, payload: ModelProfileListModelsRequest
) -> list[str]:
    """返回官方内置重排候选，不拉取包含聊天或向量模型的通用列表。"""
    base_url = (payload.base_url or "").strip().rstrip("/")
    if not base_url:
        raise ModelProfileInvalidInputError("Base URL 不能为空")
    models = _RERANK_MODELS.get(base_url)
    if models is None:
        raise RerankModelListUnsupportedError(
            "该服务商不支持单独获取重排模型列表，请手工输入模型 ID"
        )
    return list(models)


async def build_default_reranker(db: AsyncSession) -> RemoteReranker | None:
    """读取唯一默认配置并构造远程重排器；无配置时返回 ``None``。"""
    rows = await list_profile_rows(db)
    row = next((item for item in rows if item.is_default), None)
    if row is None:
        return None
    api_key = await _resolve_profile_key(db, row)
    return RemoteReranker(
        base_url=row.base_url,
        api_key=api_key,
        model=row.model or "",
    )
