"""模型配置（Model Profile）ORM 模型。

数据结构对齐 ../Euler 的 ``model_profiles``：一条配置指向一个 OpenAI 兼容
端点（``base_url``）、一组可选模型（``models``）和一个密钥引用
（``secret_kind`` / ``secret_ref``）。**API Key 不落在本表**，而是由
``services/secret_store.py`` 加密后存到 ``model_profile_secrets``。

按项目需求（保留「设默认」能力）在 Euler 结构上额外增加 ``is_default`` 列，
由 partial unique index 保证「有且只有一个默认」，与旧 ``llm_models`` 一致。
"""
import uuid
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Index, String, text
from sqlalchemy.dialects.postgresql import JSONB

from app.core.database import Base


class ModelProfile(Base):
    """模型配置：一条 = 一个端点 + 一组模型 + 一个密钥引用。"""

    __tablename__ = "model_profiles"

    __table_args__ = (
        # 仅 is_default=true 的行参与唯一约束，数据库层杜绝并发写出第二条默认。
        Index(
            "uq_model_profiles_single_default",
            "is_default",
            unique=True,
            postgresql_where=text("is_default"),
        ),
    )

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String(255), nullable=False)
    base_url = Column(String(512), nullable=False, default="")
    # 该端点下可选的模型名列表，至少一个元素。
    models = Column(JSONB, nullable=False, default=list)
    # 密钥来源：keychain（加密存库）/ environment（环境变量名）。
    secret_kind = Column(String(20), nullable=False, default="keychain")
    secret_ref = Column(String(255), nullable=False, default="")
    is_default = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )
