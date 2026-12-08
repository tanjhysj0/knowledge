"""重排模型配置：独立保存端点、模型、密钥引用与唯一默认项。"""
import uuid
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Index, String, text

from app.core.database import Base


class RerankProfile(Base):
    """一个远程文本重排端点及其唯一模型。"""

    __tablename__ = "rerank_profiles"

    __table_args__ = (
        Index(
            "uq_rerank_profiles_single_default",
            "is_default",
            unique=True,
            postgresql_where=text("is_default"),
        ),
    )

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String(255), nullable=False)
    base_url = Column(String(512), nullable=False, default="")
    model = Column(String(255), nullable=False, default="")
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
