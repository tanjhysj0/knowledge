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
    # #89 多粒度索引：段落级与章节摘要级检索器开关（默认关闭，需显式开启）。
    retrieval_dense_paragraph_enabled: bool = False
    retrieval_bm25_paragraph_enabled: bool = False
    retrieval_dense_summary_enabled: bool = False
    retrieval_bm25_summary_enabled: bool = False
    # #89 多粒度索引的融合权重：段落级补充细节，章节摘要提供高层语义。
    retrieval_paragraph_weight: float = 0.8
    retrieval_summary_weight: float = 0.5
    # 各路检索 top_k；融合后取 top-N 进入证据包。
    # DetectiveQA 实测（104 题/15 本小说）：每路只取 5 时证据几乎进不了候选，
    # 单路 hit@5=0.202、hit@20=0.442，故每路召回深度取 20；融合后同样保留
    # 20 条供重排筛选，最终进入 prompt 的条数由 retrieval_final_top_n 收口。
    # 池放大到 50 的 A/B 结论：R@10 仅 +0.8pp，但 MRR -1.0pp、首位命中 -1 题、
    # P50 从 661ms 涨到 912ms，远程重排对池大小不敏感，故维持 20。
    retrieval_top_k: int = 20
    retrieval_fused_top_n: int = 20
    # RRF 融合时 bm25 的权重。DetectiveQA 实测 bm25 在 top-10 有 87/104 题
    # 零命中，与 dense 等权融合反而拉低 R@10/MRR，故降权后只作补充召回。
    retrieval_bm25_weight: float = 0.5
    # 元数据路（entity/event/chapter/graph）的 RRF 权重。这些路的命中只表示
    # 「块里出现了该实体/章节/事件」，相关性弱于向量召回，且此前按数据库
    # 自然顺序参与融合，等权会稀释 dense 的排序质量，故统一降权。
    retrieval_metadata_weight: float = 0.3
    # 重排后是否按 MMR 去冗余（#87）。推理型问题需要互补证据，标准 top-k
    # 会返回冗余相似块；开启后按相关度与多样性折中重选，向量取不到时降级
    # 为原顺序。默认关闭，待 DetectiveQA A/B 验证后决定是否默认开启。
    retrieval_diversity_enabled: bool = False
    # MMR 的相关度/多样性权衡：1.0 等价纯相关度，越小越强调多样性。
    retrieval_diversity_lambda: float = 0.7
    # 重排后最终进入证据包（prompt 上下文）的条数。融合池留 20 条供重排筛选，
    # 收口到 10 条以控制上下文长度；重排不可用时退化为融合前 10 条。
    retrieval_final_top_n: int = 10
    # cross-encoder 重排模型（本地 sentence-transformers，CPU 推理）。
    retrieval_reranker_model: str = "BAAI/bge-reranker-v2-m3"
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