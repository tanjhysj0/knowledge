"""#66：混合检索的辅助索引表模型。

表随 ``Base.metadata.create_all`` 建表：

- ``bm25_chunks``：每 chunk 的 jieba 分词结果（JSON），检索时应用层算 BM25。
- ``chapter_anchors``：从原文"第X章"标题解析出的章节边界。
- ``entity_anchors``：jieba 词性标注抽取的人物/地点/专名（nr/ns/nz）。
- ``event_anchors``：LLM 抽取的剧情事件（LLM 不可用时该表为空，检索器降级）。
- ``document_texts``（#71）：小说解析后的全文，随上传索引写入，可从库中
  完整还原解析后文本。
- ``vector_chunks``（#71）：dense 向量分块（取代 Milvus），``embedding``
  为 pgvector ``vector(dim)`` 列，检索在 PG 内做 COSINE 相似度搜索。

全部按 ``document_id`` 建索引；删除小说时由调用方级联清理。
"""
from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import Column, DateTime, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.types import JSON

from app.core.config import get_settings
from app.core.database import Base

settings = get_settings()


class Bm25Chunk(Base):
    """BM25 分块：每 chunk 的 jieba 分词结果，检索时应用层算 BM25。

    #89：增加 ``granularity`` 列区分粒度：paragraph（~200字段落）、
    scene（~500字场景）、summary（~800字章节摘要）。
    """

    __tablename__ = "bm25_chunks"

    id = Column(Integer, primary_key=True, index=True)
    document_id = Column(Integer, nullable=False, index=True)
    chunk_index = Column(Integer, nullable=False)
    content = Column(Text, nullable=False)
    # jieba.lcut 后的词序列；JSONB 让 SQLite 单测环境也能建表（JSON 类型兜底）。
    tokens = Column(JSONB().with_variant(JSON, "sqlite"), nullable=False)
    # 粒度：paragraph / scene / summary（#89 多粒度索引）。
    granularity = Column(String(16), nullable=False, default="scene", server_default="scene")
    created_at = Column(DateTime, default=datetime.utcnow)


class ChapterAnchor(Base):
    """章节锚点：从原文“第X章”标题解析出的章节边界。"""

    __tablename__ = "chapter_anchors"

    id = Column(Integer, primary_key=True, index=True)
    document_id = Column(Integer, nullable=False, index=True)
    chapter_no = Column(Integer, nullable=False)
    title = Column(String(255), nullable=False)
    # 章节覆盖的 chunk 区间（半开区间 [chunk_start, chunk_end)）。
    chunk_start = Column(Integer, nullable=False)
    chunk_end = Column(Integer, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class EntityAnchor(Base):
    """实体锚点：jieba 词性标注抽取的人物 / 地点 / 专名。"""

    __tablename__ = "entity_anchors"

    id = Column(Integer, primary_key=True, index=True)
    document_id = Column(Integer, nullable=False, index=True)
    name = Column(String(255), nullable=False, index=True)
    # jieba.posseg 词性：nr（人名）/ns（地名）/nz（其他专名）。
    kind = Column(String(16), nullable=False)
    chunk_index = Column(Integer, nullable=False)
    content = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class EventAnchor(Base):
    """事件锚点：LLM 抽取的剧情事件（LLM 不可用时该表为空）。"""

    __tablename__ = "event_anchors"

    id = Column(Integer, primary_key=True, index=True)
    document_id = Column(Integer, nullable=False, index=True)
    name = Column(String(255), nullable=False, index=True)
    description = Column(Text, nullable=False)
    chunk_index = Column(Integer, nullable=False)
    content = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class DocumentText(Base):
    """#71：小说解析后的全文，随上传索引写入 PG（每本小说一行）。"""

    __tablename__ = "document_texts"

    id = Column(Integer, primary_key=True, index=True)
    document_id = Column(Integer, nullable=False, unique=True, index=True)
    full_text = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class VectorChunk(Base):
    """#71：dense 向量分块（取代 Milvus collection），PG 内做 COSINE 检索。

    ``embedding`` 为 pgvector 向量列；HNSW/COSINE 索引由 :func:`init_db`
    创建（模型索引定义无法表达 vector_cosine_ops 算子类）。

    #89：增加 ``granularity`` 列区分粒度：paragraph（~200字段落）、
    scene（~500字场景）、summary（~800字章节摘要）。
    """

    __tablename__ = "vector_chunks"

    id = Column(Integer, primary_key=True, index=True)
    document_id = Column(Integer, nullable=False, index=True)
    chunk_index = Column(Integer, nullable=False)
    content = Column(Text, nullable=False)
    embedding = Column(Vector(settings.embedding_dim), nullable=False)
    # 粒度：paragraph / scene / summary（#89 多粒度索引）。
    granularity = Column(String(16), nullable=False, default="scene", server_default="scene")
    created_at = Column(DateTime, default=datetime.utcnow)


class ChapterSummary(Base):
    """#89：章节摘要——LLM 生成的章节级别结构化摘要。

    幂等策略：(document_id, chapter_no) 唯一约束，已存在则跳过。
    chunk_index 对应 vector_chunks 中 granularity='summary' 的条目。
    """

    __tablename__ = "chapter_summaries"

    id = Column(Integer, primary_key=True, index=True)
    document_id = Column(Integer, nullable=False, index=True)
    chapter_no = Column(Integer, nullable=False)
    title = Column(String(255), nullable=False)
    summary = Column(Text, nullable=False)
    # 对应 vector_chunks 中 granularity='summary' 的 chunk_index。
    chunk_index = Column(Integer, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
