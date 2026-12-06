"""模型配置应用服务（对齐 ../Euler 的 modelprofile 包）。

一条模型配置 = 一个 OpenAI 兼容端点（``base_url``）+ 一组可选模型
（``models``）+ 一个密钥引用（``secret_kind`` / ``secret_ref``）。
API Key 由 :mod:`app.services.secret_store` 加密存库，永不进入响应。

与 Euler 的差异（按项目需求保留）：
- 额外支持 ``is_default`` 与「设默认」；默认行镜像进运行时单例
  （:mod:`app.services.runtime_config`），聊天始终用全局默认。
- 删除最后一条默认配置允许（回到未配置状态），Euler 则拒绝删除最后一条。
"""
import uuid
from datetime import datetime

import httpx
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.model_profile import ModelProfile
from app.models.schemas import (
    ModelProfileCreate,
    ModelProfileResponse,
    ModelProfileUpdate,
    ModelProfileListModelsRequest,
)
from app.services import secret_store
from app.services.runtime_config import (
    RuntimeModelConfig,
    reset_runtime_model,
    set_runtime_model,
)

# 拉取远程模型列表的超时（秒）与响应体上限（字节），对齐 Euler。
_MODEL_LIST_TIMEOUT = 15.0
_MODEL_LIST_MAX_BYTES = 1 << 20
# 运行时统一使用 OpenAI 兼容协议（Euler 所有内置 provider 均兼容该协议）。
_RUNTIME_PROVIDER_TYPE = "openai"


# ----------------- 异常 -----------------


class ModelProfileError(Exception):
    """模型配置服务异常基类。"""


class ModelProfileNotFoundError(ModelProfileError):
    """请求的模型配置不存在。"""


class ModelProfileDefaultConflictError(ModelProfileError):
    """默认配置删除冲突：列表中仍有其它记录。"""


class ModelProfileInvalidInputError(ModelProfileError):
    """模型配置参数不合法。"""


class ModelProfileSecretError(ModelProfileError):
    """密钥读写失败。"""


class ModelListUnavailableError(ModelProfileError):
    """远程模型列表获取失败。"""


# ----------------- 工具 -----------------


def normalize_models(models: list[str]) -> list[str]:
    """去空白、去重，保留用户选择的顺序（对齐 Euler normalizeModels）。"""
    result: list[str] = []
    for model in models or []:
        model = (model or "").strip()
        if not model or model in result:
            continue
        result.append(model)
    return result


def _valid_env_name(name: str) -> bool:
    """环境变量名合法性（对齐 Euler environmentNamePattern）。"""
    if not name:
        return False
    first = name[0]
    if not (first.isalpha() or first == "_"):
        return False
    return all(ch.isalnum() or ch == "_" for ch in name)


def _pick_model(models: list[str], requested: str) -> str:
    """选定模型不在列表时回退到第一个（对齐 Euler pickModel）。"""
    if requested in models:
        return requested
    return models[0] if models else requested


def to_response(row: ModelProfile) -> ModelProfileResponse:
    """ORM 行 -> 响应（不含 API Key）。"""
    return ModelProfileResponse(
        id=row.id,
        name=row.name,
        base_url=row.base_url,
        models=list(row.models or []),
        secret_kind=row.secret_kind,
        secret_ref=row.secret_ref,
        is_default=bool(row.is_default),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


# ----------------- 读 -----------------


async def list_profile_rows(db: AsyncSession) -> list[ModelProfile]:
    """全量配置：默认排最前，其余按创建时间升序。"""
    result = await db.execute(
        select(ModelProfile).order_by(
            ModelProfile.is_default.desc(), ModelProfile.created_at.asc()
        )
    )
    return list(result.scalars().all())


async def list_profiles(db: AsyncSession) -> list[ModelProfileResponse]:
    """``GET /api/model-profiles``：列表，不返回 API Key。"""
    return [to_response(row) for row in await list_profile_rows(db)]


async def get_default_row(
    db: AsyncSession, rows: list[ModelProfile] | None = None
) -> ModelProfile | None:
    """取当前默认配置行：无显式默认时回退第一条，无记录返回 None。"""
    if rows is None:
        rows = await list_profile_rows(db)
    if not rows:
        return None
    return next((row for row in rows if row.is_default), rows[0])


async def _get_row(db: AsyncSession, profile_id: str) -> ModelProfile | None:
    return await db.get(ModelProfile, profile_id)


# ----------------- 写 -----------------


async def create_profile(
    db: AsyncSession, payload: ModelProfileCreate
) -> ModelProfileResponse:
    """``POST /api/model-profiles``。

    - ``name`` / ``base_url`` / ``models`` 至少一个，缺一不可。
    - ``secret_kind`` 为 keychain 时 ``api_key`` 必填；environment 时
      ``api_key`` 必须为空且 ``secret_ref`` 是合法环境变量名。
    - 列表为空时强制设为默认；``is_default=True`` 时先降级既有默认再插入。
    """
    name = (payload.name or "").strip()
    base_url = (payload.base_url or "").strip()
    models = normalize_models(payload.models)
    if not name or not base_url or not models:
        raise ModelProfileInvalidInputError(
            "名称、Base URL 与至少一个模型均为必填"
        )
    secret_kind = (payload.secret_kind or "keychain").strip()
    secret_ref = (payload.secret_ref or "").strip()
    api_key = (payload.api_key or "").strip()

    if secret_kind == "keychain":
        if not api_key:
            raise ModelProfileInvalidInputError("keychain 配置必须填写 API Key")
    elif secret_kind == "environment":
        if api_key:
            raise ModelProfileInvalidInputError(
                "environment 配置不应填写 API Key（从环境变量读取）"
            )
        if not _valid_env_name(secret_ref):
            raise ModelProfileInvalidInputError("环境变量名不合法")
    else:
        raise ModelProfileInvalidInputError(f"不支持的 secret_kind: {secret_kind}")

    rows = await list_profile_rows(db)
    is_default = bool(payload.is_default) or not rows
    if is_default and rows:
        await _lock_rows(db)
        await _demote_defaults(db)

    now = datetime.utcnow()
    row = ModelProfile(
        id=str(uuid.uuid4()),
        name=name,
        base_url=base_url,
        models=models,
        secret_kind=secret_kind,
        secret_ref=secret_ref,
        is_default=is_default,
        created_at=now,
        updated_at=now,
    )
    if secret_kind == "keychain":
        if not row.secret_ref:
            row.secret_ref = f"profile/{row.id}"
        try:
            await secret_store.set_secret(db, row.secret_ref, api_key)
        except Exception as exc:  # noqa: BLE001
            raise ModelProfileSecretError(f"写入密钥失败: {exc}") from exc
    db.add(row)
    try:
        await db.commit()
    except Exception as exc:  # noqa: BLE001
        # 行写入失败时清理已落库的密钥，避免悬空引用。
        if secret_kind == "keychain":
            await secret_store.delete_secret(db, row.secret_ref)
        raise ModelProfileError(f"保存模型配置失败: {exc}") from exc
    await db.refresh(row)
    return to_response(row)


async def update_profile(
    db: AsyncSession, profile_id: str, payload: ModelProfileUpdate
) -> ModelProfileResponse:
    """``PUT /api/model-profiles/{id}``。

    ``name`` / ``base_url`` / ``models`` 提供时校验非空；``api_key``
    留空（缺省或空串）表示保留原密钥。不通过本端点切换默认。
    """
    row = await _get_row(db, profile_id)
    if row is None:
        raise ModelProfileNotFoundError(f"模型配置 {profile_id} 不存在")

    if payload.name is not None:
        name = payload.name.strip()
        if not name:
            raise ModelProfileInvalidInputError("名称不能为空")
        row.name = name
    if payload.base_url is not None:
        base_url = payload.base_url.strip()
        if not base_url:
            raise ModelProfileInvalidInputError("Base URL 不能为空")
        row.base_url = base_url
    if payload.models is not None:
        models = normalize_models(payload.models)
        if not models:
            raise ModelProfileInvalidInputError("至少保留一个模型")
        row.models = models
    if payload.secret_ref is not None:
        row.secret_ref = payload.secret_ref.strip()

    api_key = (payload.api_key or "").strip()
    if api_key:
        if row.secret_kind == "environment":
            raise ModelProfileInvalidInputError(
                "environment 配置不应填写 API Key"
            )
        try:
            await secret_store.set_secret(db, row.secret_ref, api_key)
        except Exception as exc:  # noqa: BLE001
            raise ModelProfileSecretError(f"写入密钥失败: {exc}") from exc

    row.updated_at = datetime.utcnow()
    await db.commit()
    await db.refresh(row)
    return to_response(row)


async def delete_profile(db: AsyncSession, profile_id: str) -> None:
    """``DELETE /api/model-profiles/{id}``。

    被删记录是默认且列表仍有其它记录 → 拒绝；仅剩一条默认时允许删除
    （回到未配置状态）。删除 keychain 配置时一并清理密钥。
    """
    row = await _get_row(db, profile_id)
    if row is None:
        raise ModelProfileNotFoundError(f"模型配置 {profile_id} 不存在")
    rows = await list_profile_rows(db)
    others = [r for r in rows if r.id != profile_id]
    if row.is_default and others:
        raise ModelProfileDefaultConflictError(
            "默认配置不可删除：请先将其它配置设为默认"
        )
    if row.secret_kind == "keychain":
        try:
            await secret_store.delete_secret(db, row.secret_ref)
        except Exception:  # noqa: BLE001
            # 密钥清理失败不阻断配置删除。
            pass
    await db.delete(row)
    await db.commit()


async def set_default_profile(
    db: AsyncSession, profile_id: str
) -> ModelProfileResponse:
    """``PUT /api/model-profiles/{id}/default``：设默认（两步降级再提升）。"""
    row = await _get_row(db, profile_id)
    if row is None:
        raise ModelProfileNotFoundError(f"模型配置 {profile_id} 不存在")
    await _lock_rows(db)
    await _demote_defaults(db)
    await db.execute(
        update(ModelProfile)
        .where(ModelProfile.id == profile_id)
        .values(is_default=True)
    )
    await db.commit()
    refreshed = await _get_row(db, profile_id)
    return to_response(refreshed)  # type: ignore[arg-type]


async def _lock_rows(db: AsyncSession) -> None:
    """对全表行加 ``FOR UPDATE`` 锁，串行化默认标志并发写。"""
    await db.execute(select(ModelProfile.id).with_for_update())


async def _demote_defaults(db: AsyncSession) -> None:
    """把现有默认记录降级为普通记录。"""
    await db.execute(
        update(ModelProfile)
        .where(ModelProfile.is_default.is_(True))
        .values(is_default=False)
    )


# ----------------- 远程模型列表 -----------------


async def list_remote_models(
    db: AsyncSession, payload: ModelProfileListModelsRequest
) -> list[str]:
    """``POST /api/model-profiles/models``：代理拉取兼容 OpenAI 的模型列表。

    优先用请求内联 ``api_key``；为空时按 ``profile_id`` 回退到已存密钥，
    再回退到 ``secret_ref`` 指向的环境变量（对齐 Euler modelListKey）。
    """
    base_url = (payload.base_url or "").strip().rstrip("/")
    if not base_url:
        raise ModelProfileInvalidInputError("Base URL 不能为空")

    api_key = (payload.api_key or "").strip()
    if not api_key:
        if payload.profile_id:
            row = await _get_row(db, payload.profile_id)
            if row is None:
                raise ModelProfileInvalidInputError("模型配置不存在，无法读取密钥")
            api_key = await secret_store.resolve_secret(
                db, row.secret_kind, row.secret_ref
            )
        elif payload.secret_kind == "environment" and payload.secret_ref:
            value = secret_store.get_environment_secret(payload.secret_ref)
            if not value:
                raise ModelProfileInvalidInputError(
                    f"环境变量 {payload.secret_ref} 未设置"
                )
            api_key = value
        else:
            raise ModelProfileInvalidInputError("API Key 不能为空")
    return await _fetch_model_ids(base_url, api_key)


async def _fetch_model_ids(base_url: str, api_key: str) -> list[str]:
    """请求 ``GET {base_url}/models`` 并解析 ``data[].id``，去重排序。"""
    try:
        async with httpx.AsyncClient(timeout=_MODEL_LIST_TIMEOUT) as client:
            response = await client.get(
                f"{base_url}/models",
                headers={"Authorization": f"Bearer {api_key}"},
            )
            response.raise_for_status()
            data = response.json()
    except httpx.HTTPError as exc:
        raise ModelListUnavailableError(
            f"无法获取模型列表，请检查 Base URL 与 API Key: {exc}"
        ) from exc
    raw = data.get("data", []) if isinstance(data, dict) else []
    seen: set[str] = set()
    models: list[str] = []
    for item in raw:
        model_id = item.get("id") if isinstance(item, dict) else None
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        models.append(model_id)
    models.sort()
    return models


# ----------------- 运行时同步 -----------------


async def sync_runtime_from_db(db: AsyncSession) -> None:
    """把默认模型配置镜像进运行时单例（启动加载与写路径后调用）。

    ``provider_type`` 恒为 ``openai``（Euler 全协议兼容），``model_name``
    取默认配置的第一个模型，``api_key`` 从密钥存储解密。无配置或密钥缺失
    时重置为未配置空态。
    """
    rows = await list_profile_rows(db)
    default = next((row for row in rows if row.is_default), rows[0] if rows else None)
    if default is None:
        reset_runtime_model()
        return
    api_key = ""
    try:
        api_key = await secret_store.resolve_secret(
            db, default.secret_kind, default.secret_ref
        )
    except Exception:  # noqa: BLE001
        api_key = ""
    model_name = _pick_model(list(default.models or []), "")
    set_runtime_model(
        RuntimeModelConfig(
            provider_type=_RUNTIME_PROVIDER_TYPE,
            base_url=default.base_url,
            model_name=model_name,
            api_key=api_key,
        )
    )
