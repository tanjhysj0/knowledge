"""P0：#86 元数据检索路必须按真实相关度排序，且以低权重参与融合。

覆盖三件事：

1. 元数据路返回顺序反映 query 相关度，而不是数据库自然顺序；
2. EventRetriever 的 document_id 过滤下推到 SQL；
3. 融合权重按检索器自描述的 ``rrf_weight_setting`` 配置，元数据路默认 0.3。
"""
from unittest.mock import MagicMock

import pytest

from app.core.config import get_settings
from app.models.retrieval_index import Bm25Chunk, ChapterAnchor, EntityAnchor, EventAnchor
from app.services.retrieval.assembly import build_retrievers
from app.services.retrieval.metadata import (
    ChapterRetriever,
    EntityRetriever,
    EventRetriever,
)
from app.services.retrieval.pipeline import HybridRetrievalPipeline


class _FakeScalars:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return _FakeScalars(self._rows)


class _SeqSession:
    """按调用顺序返回不同行集的假会话（章节路先查锚点、再查 chunk）。"""

    def __init__(self, batches):
        self._batches = list(batches)
        self.statements = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, statement):
        self.statements.append(statement)
        rows = self._batches.pop(0) if self._batches else []
        return _FakeResult(rows)


def _seq_factory(batches):
    return lambda: _SeqSession(batches)


class TestMetadataRelevanceOrdering:
    @pytest.mark.asyncio
    async def test_entity_orders_by_content_overlap(self):
        """数据库先返回弱相关，检索器必须按内容重叠把强相关排到前面。"""
        weak = EntityAnchor(
            document_id=1, name="alpha", kind="nz", chunk_index=1, content="alpha"
        )
        strong = EntityAnchor(
            document_id=1, name="alpha", kind="nz", chunk_index=2,
            content="alpha beta gamma",
        )
        retriever = EntityRetriever(session_factory=_seq_factory([[weak, strong]]))

        hits = await retriever.retrieve("alpha beta gamma", [1])

        assert [h.chunk_index for h in hits] == [2, 1]

    @pytest.mark.asyncio
    async def test_event_orders_by_name_overlap(self):
        """事件名与查询词重叠越多越靠前，而不是按插入顺序。"""
        weak = EventAnchor(
            document_id=1, name="alpha", description="", chunk_index=1, content="alpha"
        )
        strong = EventAnchor(
            document_id=1, name="alpha beta", description="", chunk_index=2,
            content="alpha beta",
        )
        retriever = EventRetriever(session_factory=_seq_factory([[weak, strong]]))

        hits = await retriever.retrieve("alpha beta gamma", [1])

        assert [h.chunk_index for h in hits] == [2, 1]

    @pytest.mark.asyncio
    async def test_chapter_orders_by_content_overlap(self):
        """章节内 chunk 按与查询的内容重叠排序，不再按 chunk_index 升序。"""
        anchor = ChapterAnchor(
            document_id=1, chapter_no=1, title="第一章", chunk_start=0, chunk_end=3
        )
        chunks = [
            Bm25Chunk(document_id=1, chunk_index=0, content="无关内容"),
            Bm25Chunk(document_id=1, chunk_index=1, content="alpha beta gamma"),
            Bm25Chunk(document_id=1, chunk_index=2, content="alpha"),
        ]
        retriever = ChapterRetriever(
            session_factory=_seq_factory([[anchor], chunks])
        )

        hits = await retriever.retrieve("第1章 alpha beta gamma", [1])

        assert [h.chunk_index for h in hits] == [1, 2, 0]


class TestEventRetrieverPushdown:
    @pytest.mark.asyncio
    async def test_document_filter_pushed_into_sql(self):
        """document_id 必须下推到 SQL，而非取回全表后在 Python 过滤。"""
        session = _SeqSession([[]])
        retriever = EventRetriever(session_factory=lambda: session)

        await retriever.retrieve("alpha", [7])

        assert session.statements, "应至少执行一次查询"
        sql = str(session.statements[0]).upper()
        assert "WHERE" in sql

    @pytest.mark.asyncio
    async def test_no_document_filter_when_absent(self):
        """未限定文档时不应带 WHERE 条件。"""
        session = _SeqSession([[]])
        retriever = EventRetriever(session_factory=lambda: session)

        await retriever.retrieve("alpha", None)

        assert "WHERE" not in str(session.statements[0]).upper()


class TestMetadataWeights:
    def test_assembly_applies_metadata_weight(self):
        """装配层按自描述的设置项写入元数据路权重。"""
        settings = get_settings()
        retrievers = build_retrievers(only=["entity", "chapter", "dense"])

        for name in ("entity", "chapter"):
            assert retrievers[name].rrf_weight == settings.retrieval_metadata_weight
        # dense 不降权，保持 1.0 缺省。
        assert getattr(retrievers["dense"], "rrf_weight", 1.0) == 1.0

    def test_pipeline_builds_weights_from_retrievers(self):
        """管线按检索器声明的权重构建融合字典，bm25 仍取既有配置。"""
        settings = get_settings()
        dense = MagicMock()
        dense.rrf_weight = None
        entity = MagicMock()
        entity.rrf_weight = 0.3
        bm25 = MagicMock()
        bm25.rrf_weight = None

        pipeline = HybridRetrievalPipeline(
            retrievers={"dense": dense, "entity": entity, "bm25": bm25},
            top_k=5,
            fused_top_n=5,
        )

        assert pipeline._rrf_weights["entity"] == 0.3
        assert pipeline._rrf_weights["bm25"] == settings.retrieval_bm25_weight
        assert "dense" not in pipeline._rrf_weights
