"""模型配置 API Key 的加密存储（模拟 Euler 的系统钥匙串）。

Euler 桌面端把密钥存进操作系统钥匙串；Web 后端无法依赖系统钥匙串，因此
用 Fernet 对称加密后落库到 ``model_profile_secrets`` 表。``model_profiles``
只持有 ``secret_ref`` 引用，密钥永不进入列表/详情响应。

- ``secret_kind == "keychain"``：读写 ``model_profile_secrets`` 表（加密）。
- ``secret_kind == "environment"``：``secret_ref`` 是环境变量名，直接读进程环境。
"""
import base64
import hashlib
import logging
import os

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.model_secret import ModelProfileSecret

logger = logging.getLogger(__name__)

# 开发期默认密钥：与 config.py 的默认值保持一致，用于检测是否在用默认值。
DEFAULT_MODEL_SECRET_KEY = "docqa-dev-model-secret-key"

_fernet: Fernet | None = None
_warned_default_key = False


def _normalize_fernet_key(raw: str) -> bytes:
    """把任意非空字符串规范化为合法 Fernet 密钥（32 字节 url-safe base64）。

    传入已是合法 Fernet key 时直接使用；否则用 SHA-256 派生 32 字节再编码，
    这样用户随便填一个口令也能工作。
    """
    try:
        Fernet(raw.encode("utf-8"))
        return raw.encode("utf-8")
    except (ValueError, TypeError):
        digest = hashlib.sha256(raw.encode("utf-8")).digest()
        return base64.urlsafe_b64encode(digest)


def _get_fernet() -> Fernet:
    global _fernet, _warned_default_key
    if _fernet is None:
        settings = get_settings()
        if settings.model_secret_key == DEFAULT_MODEL_SECRET_KEY and not _warned_default_key:
            logger.warning(
                "MODEL_SECRET_KEY 使用开发默认值，模型 API Key 加密强度不足，"
                "生产环境请通过环境变量显式设置 MODEL_SECRET_KEY"
            )
            _warned_default_key = True
        _fernet = Fernet(_normalize_fernet_key(settings.model_secret_key))
    return _fernet


def encrypt_secret(value: str) -> str:
    """加密明文 API Key，返回可存库的字符串。"""
    return _get_fernet().encrypt(value.encode("utf-8")).decode("utf-8")


def decrypt_secret(value_enc: str) -> str:
    """解密密文；密钥不匹配时抛 InvalidToken，由上层转成可读错误。"""
    return _get_fernet().decrypt(value_enc.encode("utf-8")).decode("utf-8")


# ----------------- keychain 类：加密存库 -----------------


async def set_secret(db: AsyncSession, ref: str, value: str) -> None:
    """写入（覆盖）``ref`` 对应的加密密钥。"""
    row = await db.get(ModelProfileSecret, ref)
    if row is None:
        row = ModelProfileSecret(secret_ref=ref, value_enc=encrypt_secret(value))
        db.add(row)
    else:
        row.value_enc = encrypt_secret(value)
    await db.commit()


async def get_secret(db: AsyncSession, ref: str) -> str | None:
    """读取 ``ref`` 对应的明文密钥；不存在返回 None。"""
    row = await db.get(ModelProfileSecret, ref)
    if row is None:
        return None
    try:
        return decrypt_secret(row.value_enc)
    except InvalidToken:
        raise RuntimeError(
            "模型 API Key 解密失败：MODEL_SECRET_KEY 可能已变更，"
            "请在模型管理页重新填写 API Key"
        )


async def delete_secret(db: AsyncSession, ref: str) -> None:
    """删除 ``ref`` 对应的密钥；不存在则静默。"""
    row = await db.get(ModelProfileSecret, ref)
    if row is not None:
        await db.delete(row)
        await db.commit()


# ----------------- environment 类：读进程环境 -----------------


def get_environment_secret(ref: str) -> str | None:
    """读取环境变量型密钥；未设置返回 None。"""
    return os.environ.get(ref) or None


# ----------------- 统一解析 -----------------


async def resolve_secret(
    db: AsyncSession, secret_kind: str, secret_ref: str
) -> str:
    """按 ``secret_kind`` 解析出明文 API Key；缺失或解密失败时抛 ValueError。

    供运行时 LLM 调用与远程模型列表拉取使用，调用方捕获后转成 5xx/提示。
    """
    if secret_kind == "environment":
        value = get_environment_secret(secret_ref)
        if not value:
            raise ValueError(f"环境变量 {secret_ref} 未设置")
        return value
    # 默认 keychain
    value = await get_secret(db, secret_ref)
    if not value:
        raise ValueError(f"模型配置密钥 {secret_ref} 不存在")
    return value
