"""词嵌入配置：与 LLM 配置隔离保存，不接管检索运行时。"""
import uuid
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Index, String, text

from app.core.database import Base


class EmbeddingProfile(Base):
    """一个 OpenAI 兼容词嵌入端点及其唯一模型。"""

    __tablename__ = "embedding_profiles"

    __table_args__ = (
        Index(
            "uq_embedding_profiles_single_default",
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
