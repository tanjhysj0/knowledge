"""应用配置：环境变量驱动的运行时设置。"""

from functools import lru_cache

from pydantic import ConfigDict
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """应用运行时配置，从环境变量与 ``.env`` 文件加载。"""

    # Embedding（默认 bge-m3 中英多语言 / dim=1024）
    # "local" = sentence-transformers；"http" = 远端 Infinity 服务
    embedding_provider: str = "local"
    embedding_model: str = "BAAI/bge-m3"
    embedding_dim: int = 1024
    # "http" 模式下的远端服务地址（Infinity，OpenAI 兼容 /embeddings）。
    embedding_api_url: str = "http://localhost:7997"

    # PostgreSQL
    postgres_host: str = "localhost"
    postgres_port: int = 55432
    postgres_user: str = "docqa"
    postgres_password: str = "docqa"
    postgres_db: str = "docqa"

    # Application
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    app_env: str = "development"

    # CORS
    cors_origins: list[str] = ["http://localhost:5173", "http://localhost:3000"]

    # File Storage
    upload_dir: str = "./uploads"
    max_file_size: int = 10 * 1024 * 1024  # 10MB

    # 封面图片存储（#47）：与小说正文共享 upload 根，但单独子目录。
    # 默认 5MB，单本封面预期不超过 2-3 MB。
    cover_dir: str = "./uploads/covers"
    cover_max_size: int = 5 * 1024 * 1024  # 5MB

    # 模型配置（model_profiles）的 API Key 加密密钥。
    # Web 端无法使用系统钥匙串，故把密钥加密后存库（见 services/secret_store.py）。
    # 任意非空字符串均可（内部会规范化为 Fernet 密钥）；生产环境务必通过
    # 环境变量 MODEL_SECRET_KEY 显式设置，未设置时使用下方开发默认值并告警。
    model_secret_key: str = "docqa-dev-model-secret-key"

    # Document Processing
    chunk_size: int = 500
    chunk_overlap: int = 50

    # Hybrid retrieval（#66/#81）：六路检索策略开关（默认全开；entity/event
    # 索引不可用时检索器自动降级为空结果，graph 图数据为空同样静默空结果，
    # 均不阻断整体问答）。
    retrieval_dense_enabled: bool = True
    retrieval_bm25_enabled: bool = True
    retrieval_entity_enabled: bool = True
    retrieval_event_enabled: bool = True
    retrieval_chapter_enabled: bool = True
    retrieval_graph_enabled: bool = True
    # 各路检索 top_k；融合后取 top-N 进入证据包。
    retrieval_top_k: int = 5
    retrieval_fused_top_n: int = 5
    # 证据循环补充检索轮次上限（PRD 默认 2）。
    evidence_max_iterations: int = 2
    # 证据循环补检的每轮命中增量（每次补充检索合并进证据包的最大条数）。
    evidence_refine_top_n: int = 5

    @property
    def database_url(self) -> str:
        """返回异步数据库连接 URL（asyncpg 驱动）。"""
        return f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"

    @property
    def sync_database_url(self) -> str:
        """返回同步数据库连接 URL（psycopg2 驱动，供迁移/工具使用）。"""
        return f"postgresql://{self.postgres_user}:{self.postgres_password}@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"

    model_config = ConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
    )


@lru_cache
def get_settings() -> Settings:
    """返回全局缓存的 Settings 单例。"""
    return Settings()