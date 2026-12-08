"""数据库引擎、会话工厂与启动期建表 / 迁移。"""

import uuid

from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.core.config import get_settings

settings = get_settings()


class Base(DeclarativeBase):
    """所有 ORM 模型的声明基类。"""


_engine = None
_async_session_maker = None


def get_engine() -> AsyncEngine:
    """返回懒加载的全局异步数据库引擎。"""
    global _engine
    if _engine is None:
        _engine = create_async_engine(
            settings.database_url,
            echo=settings.app_env == "development",
            # 基础设施（Docker 端口转发等）可能静默切断空闲/负载中的 TCP 连接，
            # 且 PG 侧无感知；pool_pre_ping 在 checkout 前轻量探活，坏连接
            # 自动丢弃重连，避免随机 500「connection is closed」。
            pool_pre_ping=True,
            # 定期重建连接作为双保险，防止长生命周期进程持有过期连接。
            pool_recycle=3600,
        )
    return _engine


def get_session_maker() -> async_sessionmaker[AsyncSession]:
    """返回懒加载的全局异步会话工厂。"""
    global _async_session_maker
    if _async_session_maker is None:
        _async_session_maker = async_sessionmaker(
            get_engine(),
            class_=AsyncSession,
            expire_on_commit=False,
        )
    return _async_session_maker


async def get_db() -> AsyncSession:
    """FastAPI 依赖：产出一个异步会话并在请求结束时关闭。"""
    session_maker = get_session_maker()
    async with session_maker() as session:
        yield session


async def init_db() -> None:
    """启动期建表：create_all + 内联列迁移 + 旧表数据迁移。"""
    try:
        engine = get_engine()
        # #66：混合检索辅助索引表随 create_all 建表（import 即注册到 metadata）。
        # 文档/会话/消息模型也需显式导入：评测 CLI 等不经过 API 路由的入口
        # 直接调用 init_db 时，否则 Base.metadata 缺少 documents 等表。
        from app.models.document import ChatMessage, Conversation, Document  # noqa: F401

        # 词嵌入配置独立建表，仅供后台管理，不影响现有向量运行时。
        from app.models.embedding_profile import EmbeddingProfile  # noqa: F401

        # #80：GraphRAG 图谱表（实体表 + 三元组关系表）随 create_all 建表。
        from app.models.graph import GraphEntity, GraphRelation  # noqa: F401

        # 模型配置表（model_profiles）与密钥表（model_profile_secrets）。
        from app.models.model_profile import ModelProfile  # noqa: F401
        from app.models.model_secret import ModelProfileSecret  # noqa: F401

        # 重排配置独立建表，默认项由线上问答每次检索时读取。
        from app.models.rerank_profile import RerankProfile  # noqa: F401
        from app.models.retrieval_index import (  # noqa: F401
            Bm25Chunk,
            ChapterAnchor,
            DocumentText,
            EntityAnchor,
            EventAnchor,
            VectorChunk,
        )

        async with engine.begin() as conn:
            # #71：dense 向量存储迁至 pgvector——扩展必须先于 create_all：
            # create_all 建 vector_chunks 时 embedding 列依赖 vector 类型。
            await conn.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector")
            await conn.run_sync(Base.metadata.create_all)
            # HNSW/COSINE 索引（模型索引定义无法表达 vector_cosine_ops
            # 算子类，故内联）。
            await conn.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_vector_chunks_embedding "
                "ON vector_chunks USING hnsw (embedding vector_cosine_ops)"
            )
            # 模型配置改为单选：新增 model 列，回填旧 models 列表首项后删除旧列。
            # create_all 只建表不补列，故先无条件补列；旧库才有 models 列时再回填并删除。
            for table in ("model_profiles", "embedding_profiles"):
                await conn.exec_driver_sql(
                    f"ALTER TABLE {table} "
                    f"ADD COLUMN IF NOT EXISTS model VARCHAR(255) NOT NULL DEFAULT ''"
                )
                await conn.exec_driver_sql(
                    f"""
                    DO $$
                    BEGIN
                        IF EXISTS (
                            SELECT 1 FROM information_schema.columns
                            WHERE table_name = '{table}' AND column_name = 'models'
                        ) THEN
                            UPDATE {table}
                            SET model = COALESCE(NULLIF(model, ''), models->>0, '');
                            ALTER TABLE {table} DROP COLUMN models;
                        END IF;
                    END $$;
                    """
                )
            # #70：旧 settings 单行表已迁移入 llm_models（#68），启动时删除
            # 遗留物理表（幂等；存量数据库清理，新库无此表也不报错）。
            await conn.exec_driver_sql("DROP TABLE IF EXISTS settings")
            # 轻量内联迁移（#34）：生产环境为 PostgreSQL，
            # ``ADD COLUMN IF NOT EXISTS`` 允许表已存在时安全补齐。
            await conn.exec_driver_sql(
                "ALTER TABLE chat_messages "
                "ADD COLUMN IF NOT EXISTS conversation_id INTEGER"
            )
            await conn.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_chat_messages_conversation_id "
                "ON chat_messages (conversation_id)"
            )
            # #47：documents 表补齐封面路径列（nullable，存量记录保持空）。
            await conn.exec_driver_sql(
                "ALTER TABLE documents "
                "ADD COLUMN IF NOT EXISTS cover_image_path VARCHAR(512)"
            )
            # #53：documents 表补齐小说名列（nullable，存量记录回退文件名）。
            await conn.exec_driver_sql(
                "ALTER TABLE documents "
                "ADD COLUMN IF NOT EXISTS title VARCHAR(255)"
            )
            # #62：documents 表补齐处理状态与进度两列（NOT NULL + DEFAULT，
            # 存量行自动回填为 ready/100，与同步上传落库值一致）。
            await conn.exec_driver_sql(
                "ALTER TABLE documents "
                "ADD COLUMN IF NOT EXISTS status VARCHAR(20) "
                "NOT NULL DEFAULT 'ready'"
            )
            await conn.exec_driver_sql(
                "ALTER TABLE documents "
                "ADD COLUMN IF NOT EXISTS progress INTEGER "
                "NOT NULL DEFAULT 100"
            )
            # #63：documents 表补齐可空错误信息列（处理失败时写入原因）。
            await conn.exec_driver_sql(
                "ALTER TABLE documents "
                "ADD COLUMN IF NOT EXISTS error_message TEXT"
            )
            # 重建索引：记录每条小说当前使用的词嵌入模型与配置来源。
            await conn.exec_driver_sql(
                "ALTER TABLE documents "
                "ADD COLUMN IF NOT EXISTS embedding_model VARCHAR(255)"
            )
            await conn.exec_driver_sql(
                "ALTER TABLE documents "
                "ADD COLUMN IF NOT EXISTS embedding_profile_id VARCHAR(36)"
            )
            # 文档来源标记：区分前台用户文档（user）与离线评测语料（eval）。
            # 评测语料不展示、不参与前台检索；存量行回填为 user。
            await conn.exec_driver_sql(
                "ALTER TABLE documents "
                "ADD COLUMN IF NOT EXISTS source VARCHAR(20) "
                "NOT NULL DEFAULT 'user'"
            )
            await conn.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_documents_source "
                "ON documents (source)"
            )
            # #52：conversations 表补齐客户端隔离与小说绑定两列；
            # 存量会话 client_id 补齐为 'default'、document_id 保持 NULL。
            await conn.exec_driver_sql(
                "ALTER TABLE conversations "
                "ADD COLUMN IF NOT EXISTS client_id VARCHAR(64) "
                "NOT NULL DEFAULT 'default'"
            )
            await conn.exec_driver_sql(
                "ALTER TABLE conversations "
                "ADD COLUMN IF NOT EXISTS document_id INTEGER"
            )
            await conn.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_conversations_client_id "
                "ON conversations (client_id)"
            )
            await conn.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_conversations_document_id "
                "ON conversations (document_id)"
            )
            # #52：绑定会话幂等的数据库级兜底——同一客户端下
            # (client_id, document_id) 唯一（并发下防重复绑定）。
            await conn.exec_driver_sql(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_conversations_client_document "
                "ON conversations (client_id, document_id) "
                "WHERE document_id IS NOT NULL"
            )
            # 一次性迁移：旧 llm_models（明文 api_key + 单模型 + provider_type）
            # → 新 model_profiles（对齐 ../Euler）+ model_profile_secrets
            # （api_key 加密存库）。仅在新表为空时执行，成功后删旧表；失败保留旧表
            # 不阻断启动（运行时从新表读，空则未配置）。
            await _migrate_llm_models(conn)
    except Exception as e:
        print(f"Database initialization skipped: {e}")


async def _migrate_llm_models(conn: AsyncConnection) -> None:
    """把旧 llm_models 数据迁入 model_profiles + model_profile_secrets。"""
    from app.services.secret_store import encrypt_secret  # 局部导入避免循环

    exists = (
        await conn.exec_driver_sql("SELECT to_regclass('llm_models')")
    ).scalar()
    if not exists:
        return
    count = (
        await conn.exec_driver_sql("SELECT count(*) FROM model_profiles")
    ).scalar()
    if count:
        # 新表已有数据，不重复迁移（幂等）。
        await conn.exec_driver_sql("DROP TABLE IF EXISTS llm_models")
        return

    rows = (
        await conn.exec_driver_sql(
            "SELECT provider_type, base_url, model_name, api_key, is_default "
            "FROM llm_models ORDER BY id"
        )
    ).fetchall()
    for provider_type, base_url, model_name, api_key, is_default in rows:
        pid = str(uuid.uuid4())
        ref = f"profile/{pid}"
        name = model_name or base_url or provider_type
        await conn.exec_driver_sql(
            f"INSERT INTO model_profiles "
            f"(id, name, base_url, model, secret_kind, secret_ref, "
            f"is_default, created_at, updated_at) VALUES ("
            f"'{pid}', '{_sql_escape(name)}', '{_sql_escape(base_url or '')}', "
            f"'{_sql_escape(model_name or '')}', "
            f"'keychain', '{ref}', "
            f"{'true' if is_default else 'false'}, now(), now())"
        )
        if api_key:
            enc = encrypt_secret(api_key)
            await conn.exec_driver_sql(
                f"INSERT INTO model_profile_secrets "
                f"(secret_ref, value_enc, updated_at) VALUES "
                f"('{ref}', '{_sql_escape(enc)}', now()) "
                f"ON CONFLICT (secret_ref) DO UPDATE SET value_enc = EXCLUDED.value_enc"
            )
    await conn.exec_driver_sql("DROP TABLE IF EXISTS llm_models")


def _sql_escape(value: str) -> str:
    """极简 SQL 字符串转义（仅用于迁移内部受控数据，不对外暴露）。"""
    return (value or "").replace("'", "''")
