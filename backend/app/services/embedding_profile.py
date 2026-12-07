"""词嵌入配置应用服务：只管理配置，不修改索引或检索运行时。"""
import uuid
from datetime import datetime
from typing import Any

import httpx
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.embedding_profile import EmbeddingProfile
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

_MODEL_LIST_TIMEOUT = 15.0
# 保存前探测：用一条短文本真实调用一次，确保 Base URL / Key / 模型可用。
_PROBE_INPUT = "ping"
_PROBE_TIMEOUT = 15.0
# 只有官方文档明确支持类型筛选的端点才自动拉取；其他端点由前端手工录入。
# ``builtin`` 表示官方未提供 OpenAI 兼容的模型列表接口，但官方文档已明确列出
# 文本向量模型：直接返回内置候选（不发起外部请求），避免手工输入模型 ID。
_REMOTE_LIST_STRATEGIES = {
    # 阿里云百炼（DashScope）通用文本向量：仅列默认输出 1024 维的官方模型
    # （与现有 vector_chunks 列维度一致）；text-embedding-v1/v2 固定 1536 维，
    # 选了无法重建索引，故不列入。
    "https://dashscope.aliyuncs.com/compatible-mode/v1": {
        "builtin": [
            "qwen3.7-text-embedding",
            "qwen3.7-text-embedding-flash",
            "text-embedding-v4",
            "text-embedding-v3",
        ],
    },
    "https://api.siliconflow.cn/v1": {
        "path": "/models",
        "params": {"sub_type": "embedding"},
    },
    "https://openrouter.ai/api/v1": {"path": "/embeddings/models"},
    "https://api.moark.com/v1": {
        "path": "/models",
        "params": {"type": "embeddings"},
    },
    "https://ark.cn-beijing.volces.com/api/v3": {
        "path": "/models",
        "embedding_domain": True,
    },
    "https://ark.ap-southeast.bytepluses.com/api/v3": {
        "path": "/models",
        "embedding_domain": True,
    },
}


class EmbeddingModelListUnsupportedError(ModelListUnavailableError):
    """服务商没有可用于词嵌入管理的专用模型列表接口。"""


def _valid_env_name(name: str) -> bool:
    if not name:
        return False
    if not (name[0].isalpha() or name[0] == "_"):
        return False
    return all(char.isalnum() or char == "_" for char in name)


def _is_vector(value: object) -> bool:
    """向量必须是至少一维的数字数组（``bool`` 不算数字）。"""
    if not isinstance(value, list) or not value:
        return False
    return all(
        isinstance(item, (int, float)) and not isinstance(item, bool)
        for item in value
    )


async def _probe_embedding_model(
    base_url: str, api_key: str, model: str
) -> list[float]:
    """真实调用一次 ``POST {base_url}/embeddings``，不可用即拒绝保存。

    返回探测得到的向量；调用方据此判断维度是否兼容现有索引。
    """
    url = f"{base_url.rstrip('/')}/embeddings"
    headers = {"Authorization": f"Bearer {api_key}"}
    async with httpx.AsyncClient(timeout=_PROBE_TIMEOUT) as client:
        try:
            response = await client.post(
                url,
                headers=headers,
                json={"model": model, "input": _PROBE_INPUT},
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ModelProfileInvalidInputError(
                f"模型 {model} 校验失败：{exc}"
            ) from exc
    data = payload.get("data") if isinstance(payload, dict) else None
    first = data[0] if isinstance(data, list) and data else None
    embedding = first.get("embedding") if isinstance(first, dict) else None
    if not _is_vector(embedding):
        raise ModelProfileInvalidInputError(
            f"模型 {model} 校验失败：接口未返回有效向量，请确认该模型支持词嵌入"
        )
    return [float(item) for item in embedding]


def to_response(row: EmbeddingProfile) -> ModelProfileResponse:
    """ORM 行 → 响应（不含 API Key）。"""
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


async def list_profile_rows(db: AsyncSession) -> list[EmbeddingProfile]:
    """全量词嵌入配置：默认排最前，其余按创建时间升序。"""
    result = await db.execute(
        select(EmbeddingProfile).order_by(
            EmbeddingProfile.is_default.desc(), EmbeddingProfile.created_at.asc()
        )
    )
    return list(result.scalars().all())


async def list_profiles(db: AsyncSession) -> list[ModelProfileResponse]:
    """列表返回词嵌入配置（不含 API Key）。"""
    return [to_response(row) for row in await list_profile_rows(db)]


async def _get_row(db: AsyncSession, profile_id: str) -> EmbeddingProfile | None:
    return await db.get(EmbeddingProfile, profile_id)


async def get_profile_row(
    db: AsyncSession, profile_id: str
) -> EmbeddingProfile | None:
    """按 id 读取词嵌入配置（重建索引时校验配置是否存在）。"""
    return await _get_row(db, profile_id)


async def _resolve_profile_key(db: AsyncSession, row: EmbeddingProfile) -> str:
    """解析配置对应的明文 API Key；缺失或解密失败统一转配置错误。"""
    try:
        return await secret_store.resolve_secret(db, row.secret_kind, row.secret_ref)
    except (ValueError, RuntimeError) as exc:
        raise ModelProfileSecretError(f"读取词嵌入配置密钥失败: {exc}") from exc


async def probe_profile_dimension(db: AsyncSession, profile_id: str) -> int:
    """真实探测一次所选配置，返回其输出向量维度。

    重建索引前用它校验维度是否与现有向量列一致：维度不同直接拒绝，
    避免触发向量表删表重建（会清空全部小说的向量）。
    """
    row = await _get_row(db, profile_id)
    if row is None:
        raise ModelProfileNotFoundError(f"词嵌入配置 {profile_id} 不存在")
    api_key = await _resolve_profile_key(db, row)
    vector = await _probe_embedding_model(row.base_url, api_key, row.model or "")
    return len(vector)


async def build_index_provider(
    db: AsyncSession, row: EmbeddingProfile, *, dim: int
) -> Any:
    """按配置构造一次性的远端 embedding provider（索引重建专用）。

    不复用 :func:`app.services.embedding.get_embedding_provider` 的全局单例：
    重建可选择与全局配置不同的模型，且不应改动运行中的检索链路。
    """
    from app.services.embedding.remote import RemoteEmbeddingProvider

    api_key = await _resolve_profile_key(db, row)
    return RemoteEmbeddingProvider(
        model_name=row.model,
        dim=dim,
        api_url=row.base_url,
        api_key=api_key,
    )


async def create_profile(  # noqa: C901, PLR0912  # 校验/探测/密钥/DB 事务耦合，拆分易改变异常路径
    db: AsyncSession, payload: ModelProfileCreate, *, validate: bool = True
) -> ModelProfileResponse:
    """创建词嵌入配置，保存前可选真实探测模型可用性。"""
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

    # 保存前先真实探测，避免把不可用的 Base URL / Key / 模型落库。
    if validate:
        probe_key = api_key
        if secret_kind == "environment":
            probe_key = secret_store.get_environment_secret(secret_ref) or ""
            if not probe_key:
                raise ModelProfileInvalidInputError(f"环境变量 {secret_ref} 未设置")
        await _probe_embedding_model(base_url, probe_key, model)

    rows = await list_profile_rows(db)
    is_default = bool(payload.is_default) or not rows

    now = datetime.utcnow()
    row = EmbeddingProfile(
        id=str(uuid.uuid4()),
        name=name,
        base_url=base_url,
        model=model,
        secret_kind=secret_kind,
        # keychain 引用由服务端生成，避免覆盖共享密钥表中的其他配置。
        secret_ref=secret_ref if secret_kind == "environment" else "",
        is_default=is_default,
        created_at=now,
        updated_at=now,
    )
    if secret_kind == "keychain":
        if not row.secret_ref:
            row.secret_ref = f"embedding/{row.id}"
        try:
            await secret_store.set_secret(db, row.secret_ref, api_key)
        except Exception as exc:  # noqa: BLE001
            raise ModelProfileSecretError(f"写入密钥失败: {exc}") from exc
    # secret_store 内部会提交密钥；默认项降级放在其后，与配置插入同事务提交。
    if is_default and rows:
        await _lock_rows(db)
        await _demote_defaults(db)
    db.add(row)
    try:
        await db.commit()
    except Exception as exc:  # noqa: BLE001
        # 先回滚失败的配置事务，再清理已提交的新密钥，避免遗留零默认项。
        await db.rollback()
        if secret_kind == "keychain":
            await secret_store.delete_secret(db, row.secret_ref)
        raise ModelProfileInvalidInputError(f"保存词嵌入配置失败: {exc}") from exc
    await db.refresh(row)
    return to_response(row)


async def _resolve_update_probe_key(
    db: AsyncSession,
    row: EmbeddingProfile,
    secret_ref: str,
    api_key: str,
) -> str:
    """按更新后的配置解析探测密钥，保留原有异常分类。"""
    if api_key:
        return api_key
    if row.secret_kind == "environment":
        probe_key = secret_store.get_environment_secret(secret_ref) or ""
        if not probe_key:
            raise ModelProfileSecretError(f"环境变量 {secret_ref} 未设置")
        return probe_key
    try:
        return await secret_store.resolve_secret(db, row.secret_kind, secret_ref)
    except (ValueError, RuntimeError) as exc:
        raise ModelProfileSecretError(f"读取词嵌入配置密钥失败: {exc}") from exc


async def update_profile(  # noqa: C901, PLR0912  # 多字段校验与探测/密钥写入耦合，拆分易改变异常路径
    db: AsyncSession,
    profile_id: str,
    payload: ModelProfileUpdate,
    *,
    validate: bool = True,
) -> ModelProfileResponse:
    """更新词嵌入配置，连接参数变化时可选重新探测。"""
    row = await _get_row(db, profile_id)
    if row is None:
        raise ModelProfileNotFoundError(f"词嵌入配置 {profile_id} 不存在")

    # 先算出目标值，探测通过后才写库；探测失败不能留下半成品配置。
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

    # 仅连接参数变化时探测：只改名称等展示字段不触发网络请求。
    connection_changed = (
        payload.base_url is not None or payload.model is not None or bool(api_key)
    )
    if validate and connection_changed:
        probe_key = await _resolve_update_probe_key(db, row, secret_ref, api_key)
        await _probe_embedding_model(base_url, probe_key, model)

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
    """删除词嵌入配置，默认配置存在其它记录时拒绝。"""
    row = await _get_row(db, profile_id)
    if row is None:
        raise ModelProfileNotFoundError(f"词嵌入配置 {profile_id} 不存在")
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
    """设指定词嵌入配置为默认（先降级既有默认）。"""
    row = await _get_row(db, profile_id)
    if row is None:
        raise ModelProfileNotFoundError(f"词嵌入配置 {profile_id} 不存在")
    await _lock_rows(db)
    await _demote_defaults(db)
    await db.execute(
        update(EmbeddingProfile)
        .where(EmbeddingProfile.id == profile_id)
        .values(is_default=True)
    )
    await db.commit()
    refreshed = await _get_row(db, profile_id)
    return to_response(refreshed)  # type: ignore[arg-type]


async def _lock_rows(db: AsyncSession) -> None:
    await db.execute(select(EmbeddingProfile.id).with_for_update())


async def _demote_defaults(db: AsyncSession) -> None:
    await db.execute(
        update(EmbeddingProfile)
        .where(EmbeddingProfile.is_default.is_(True))
        .values(is_default=False)
    )


async def _resolve_remote_list_api_key(
    db: AsyncSession, payload: ModelProfileListModelsRequest
) -> str:
    """解析模型列表请求密钥，优先级与原请求契约保持一致。"""
    api_key = (payload.api_key or "").strip()
    if api_key:
        return api_key
    if payload.profile_id:
        row = await _get_row(db, payload.profile_id)
        if row is None:
            raise ModelProfileInvalidInputError("词嵌入配置不存在，无法读取密钥")
        try:
            return await secret_store.resolve_secret(
                db, row.secret_kind, row.secret_ref
            )
        except (ValueError, RuntimeError) as exc:
            raise ModelProfileSecretError(f"读取词嵌入配置密钥失败: {exc}") from exc
    if payload.secret_kind == "environment" and payload.secret_ref:
        value = secret_store.get_environment_secret(payload.secret_ref)
        if not value:
            raise ModelProfileInvalidInputError(
                f"环境变量 {payload.secret_ref} 未设置"
            )
        return value
    raise ModelProfileInvalidInputError("API Key 不能为空")


async def list_remote_models(  # noqa: C901, PLR0912  # 多服务商策略分支与密钥解析耦合，拆分易改变异常路径
    db: AsyncSession, payload: ModelProfileListModelsRequest
) -> list[str]:
    """按服务商策略拉取可用的向量模型列表。"""
    base_url = (payload.base_url or "").strip().rstrip("/")
    if not base_url:
        raise ModelProfileInvalidInputError("Base URL 不能为空")
    strategy = _REMOTE_LIST_STRATEGIES.get(base_url)
    if strategy is None:
        raise EmbeddingModelListUnsupportedError(
            "该服务商不支持单独获取向量模型列表，请手工输入模型 ID"
        )

    # 内置候选：官方文档已给出文本向量模型清单，直接返回，不依赖密钥与网络。
    builtin = strategy.get("builtin")
    if builtin is not None:
        return list(builtin)

    api_key = await _resolve_remote_list_api_key(db, payload)

    url = f"{base_url}{strategy['path']}"
    params = strategy.get("params")
    try:
        async with httpx.AsyncClient(timeout=_MODEL_LIST_TIMEOUT) as client:
            response = await client.get(
                url,
                headers={"Authorization": f"Bearer {api_key}"},
                params=params,
            )
            response.raise_for_status()
            data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise ModelListUnavailableError(
            f"无法获取向量模型列表，请检查 Base URL 与 API Key: {exc}"
        ) from exc

    raw = data.get("data", []) if isinstance(data, dict) else []
    if not isinstance(raw, list):
        raw = []
    seen: set[str] = set()
    models: list[str] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        if strategy.get("embedding_domain") and item.get("domain") != "Embedding":
            continue
        model_id = item.get("id")
        if not isinstance(model_id, str):
            continue
        model_id = model_id.strip()
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        models.append(model_id)
    models.sort()
    return models
