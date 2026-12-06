"""模型配置密钥存储表。

以 ``secret_ref`` 为主键保存加密后的 API Key（Fernet 密文），模拟 Euler
桌面端的系统钥匙串：``model_profiles`` 行只持有引用，真正的密钥在本表，
列表/详情响应永不回显。
"""
from datetime import datetime

from sqlalchemy import Column, DateTime, String

from app.core.database import Base


class ModelProfileSecret(Base):
    """``secret_ref`` -> 加密后的 API Key。"""

    __tablename__ = "model_profile_secrets"

    secret_ref = Column(String(255), primary_key=True)
    value_enc = Column(String, nullable=False)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )
