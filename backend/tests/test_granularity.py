"""#89：多粒度索引单测——段落切分 + 粒度检索器 + RRF 粒度去重。

覆盖：
- split_paragraphs 纯函数各种边界
- ParagraphDenseRetriever / SummaryDenseRetriever 传递正确 granularity
- ParagraphBM25Retriever / SummaryBM25Retriever SQL 粒度过滤
- RRF _dedupe_key 不同粒度视为不同实体
"""
from unittest.mock import MagicMock, patch

import pytest

from app.services.retrieval.fusion import _dedupe_key
from app.services.retrieval.granularity import (
    ParagraphBM25Retriever,
    ParagraphDenseRetriever,
    SummaryBM25Retriever,
    SummaryDenseRetriever,
)
from app.services.retrieval.indexing import (
    _PARAGRAPH_MAX_LEN,
    _PARAGRAPH_MIN_LEN,
    split_paragraphs,
)
from app.services.retrieval import RetrievalHit


# ── split_paragraphs 纯函数 ──────────────────────────────────────────


class TestSplitParagraphs:
    def test_empty_or_whitespace_returns_empty(self):
        assert split_paragraphs("") == []
        assert split_paragraphs("   \n\n  ") == []

    def test_single_paragraph_below_max_returns_as_is(self):
        text = "管家推开书房的门，里面空无一人。"
        result = split_paragraphs(text)
        assert len(result) == 1
        assert result[0] == text

    def test_split_by_double_newline(self):
        # 每段需要 >= 80 字才不会被合并——构造足够长的段落。
        para = "管家在书房里发现了重要的线索这些线索指向了一个令人震惊的事实真相。"
        # 每段 28 字，需要 3 倍 = 84 字 >= 80
        para = para * 3
        text = f"{para}\n\n{para}\n\n{para}"
        result = split_paragraphs(text)
        assert len(result) == 3

    def test_merge_short_paragraphs(self):
        # 两个短段（<80字）合并成一段
        short1 = "短。"  # 2字 < 80
        short2 = "也短。"  # 2字 < 80
        text = f"{short1}\n\n{short2}"
        result = split_paragraphs(text)
        assert len(result) == 1
        assert short1 in result[0]
        assert short2 in result[0]

    def test_short_merged_into_next_when_first_is_short(self):
        # 短段在前，应合并到下一个足够长的段
        long_text = "长" * (_PARAGRAPH_MIN_LEN + 10)  # 90字
        short = "短。"
        text = f"{short}\n\n{long_text}"
        result = split_paragraphs(text)
        assert len(result) == 1
        assert result[0].startswith(short)

    def test_trailing_short_merged_to_prev(self):
        long_text = "长" * (_PARAGRAPH_MIN_LEN + 10)  # 90字
        short = "短。"
        text = f"{long_text}\n\n{short}"
        result = split_paragraphs(text)
        assert len(result) == 1
        assert result[0].endswith(short)

    def test_long_paragraph_split_by_sentence_end(self):
        # 构造一段超 400 字的文本，包含句号分隔
        sentence = "管家在书房里发现了重要的线索。" * 20  # ~240字，需要更长
        # 每句约12字，20句=240字 → 需要更长的内容
        long_sentence = "这是一段非常长的描述文字用来测试超长段落的自动切分功能。" * 30
        # 每句约23字，30句=690字 > 400
        result = split_paragraphs(long_sentence)
        # 应被切分为多个子段
        assert len(result) >= 2
        for para in result:
            assert len(para) <= _PARAGRAPH_MAX_LEN

    def test_preserves_single_newline_within_paragraph(self):
        text = "第一行内容\n第二行内容在同一段"
        result = split_paragraphs(text)
        assert len(result) == 1
        assert "第一行内容" in result[0]
        assert "第二行内容" in result[0]


# ── ParagraphDenseRetriever ──────────────────────────────────────────


async def _global_plan(document_ids):
    """测试用默认计划：沿用全局 provider（不访问数据库）。"""
    from app.services.retrieval import dense as dense_mod

    return [(dense_mod.get_embedding_provider(), document_ids)]


class TestParagraphDenseRetriever:
    def test_class_attributes(self):
        r = ParagraphDenseRetriever(vector_store=MagicMock())
        assert r.strategy == "dense_paragraph"
        assert r.switch == "retrieval_dense_paragraph_enabled"
        assert r.rrf_weight_setting == "retrieval_paragraph_weight"
        assert r._granularity == "paragraph"

    @pytest.mark.asyncio
    async def test_passes_paragraph_granularity_to_vector_store(self):
        store = MagicMock()
        store.search = MagicMock(return_value=[
            {"document_id": 1, "chunk_index": 0, "content": "p", "distance": 0.9},
        ])
        retriever = ParagraphDenseRetriever(
            vector_store=store, plan_resolver=_global_plan,
        )

        with patch("app.services.retrieval.dense.get_embedding_provider") as factory:
            factory.return_value = MagicMock(
                is_mock=False,
                embed_texts=MagicMock(return_value=[[0.1, 0.2]]),
            )
            hits = await retriever.retrieve("Q", [1])

        assert len(hits) == 1
        assert hits[0].granularity == "paragraph"
        store.search.assert_called_once_with(
            query_embedding=[0.1, 0.2], limit=5, document_ids=[1],
            granularity="paragraph",
        )


class TestSummaryDenseRetriever:
    def test_class_attributes(self):
        r = SummaryDenseRetriever(vector_store=MagicMock())
        assert r.strategy == "dense_summary"
        assert r.switch == "retrieval_dense_summary_enabled"
        assert r.rrf_weight_setting == "retrieval_summary_weight"
        assert r._granularity == "summary"

    @pytest.mark.asyncio
    async def test_passes_summary_granularity_to_vector_store(self):
        store = MagicMock()
        store.search = MagicMock(return_value=[])
        retriever = SummaryDenseRetriever(
            vector_store=store, plan_resolver=_global_plan,
        )

        with patch("app.services.retrieval.dense.get_embedding_provider") as factory:
            factory.return_value = MagicMock(
                is_mock=False,
                embed_texts=MagicMock(return_value=[[0.1, 0.2]]),
            )
            await retriever.retrieve("Q", [1])

        store.search.assert_called_once_with(
            query_embedding=[0.1, 0.2], limit=5, document_ids=[1],
            granularity="summary",
        )


# ── ParagraphBM25Retriever ───────────────────────────────────────────

# 复用 test_retrieval_bm25 的 fake session 工具类。
from app.models.retrieval_index import Bm25Chunk  # noqa: E402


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


class _FakeSession:
    def __init__(self, rows):
        self._rows = rows
        self.statements = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, statement):
        self.statements.append(statement)
        return _FakeResult(self._rows)


def _chunk(doc_id, index, text, tokens, granularity="scene"):
    return Bm25Chunk(
        document_id=doc_id, chunk_index=index, content=text, tokens=tokens,
        granularity=granularity,
    )


class TestParagraphBM25Retriever:
    def test_class_attributes(self):
        r = ParagraphBM25Retriever()
        assert r.strategy == "bm25_paragraph"
        assert r.switch == "retrieval_bm25_paragraph_enabled"
        assert r.rrf_weight_setting == "retrieval_paragraph_weight"
        assert r._granularity == "paragraph"

    @pytest.mark.asyncio
    async def test_load_chunks_filters_by_paragraph_granularity(self):
        """_load_chunks 包含 WHERE granularity = ... 条件。"""
        session = _FakeSession([])
        retriever = ParagraphBM25Retriever(session_factory=lambda: session)

        hits = await retriever.retrieve("张三", [1])

        # SQLAlchemy 参数化：确认列引用存在（实际值通过 bind param 传递）
        stmt = str(session.statements[0])
        assert "bm25_chunks" in stmt
        assert "bm25_chunks.granularity" in stmt
        assert hits == []


class TestSummaryBM25Retriever:
    def test_class_attributes(self):
        r = SummaryBM25Retriever()
        assert r.strategy == "bm25_summary"
        assert r.switch == "retrieval_bm25_summary_enabled"
        assert r.rrf_weight_setting == "retrieval_summary_weight"
        assert r._granularity == "summary"

    @pytest.mark.asyncio
    async def test_load_chunks_filters_by_summary_granularity(self):
        """_load_chunks 包含 WHERE granularity = ... 条件。"""
        session = _FakeSession([])
        retriever = SummaryBM25Retriever(session_factory=lambda: session)

        await retriever.retrieve("张三", [1])

        stmt = str(session.statements[0])
        assert "bm25_chunks" in stmt
        assert "bm25_chunks.granularity" in stmt


# ── RRF _dedupe_key 粒度去重 ────────────────────────────────────────


class TestRRFDedupeKeyGranularity:
    def test_same_chunk_different_granularity_are_distinct(self):
        """不同粒度的同一 (doc_id, chunk_index) 应视为不同实体。"""
        hit_paragraph = RetrievalHit(
            document_id=1, chunk_index=0, content="p",
            score=0.8, strategy="dense_paragraph",
            granularity="paragraph",
        )
        hit_scene = RetrievalHit(
            document_id=1, chunk_index=0, content="s",
            score=0.9, strategy="dense",
            granularity="scene",
        )
        hit_summary = RetrievalHit(
            document_id=1, chunk_index=0, content="sum",
            score=0.7, strategy="dense_summary",
            granularity="summary",
        )

        keys = {
            _dedupe_key(hit_paragraph),
            _dedupe_key(hit_scene),
            _dedupe_key(hit_summary),
        }
        assert len(keys) == 3  # 三个不同粒度 → 三个不同 key

    def test_none_granularity_defaults_to_scene(self):
        """granularity=None 时退化为 scene。"""
        hit = RetrievalHit(
            document_id=1, chunk_index=0, content="x",
            score=0.8, strategy="dense",
            granularity=None,
        )
        assert _dedupe_key(hit) == (1, 0, "scene")

    def test_same_granularity_same_chunk_are_equal(self):
        """相同粒度的同一块 key 相同。"""
        hit_a = RetrievalHit(
            document_id=1, chunk_index=0, content="a",
            score=0.8, strategy="dense_paragraph",
            granularity="paragraph",
        )
        hit_b = RetrievalHit(
            document_id=1, chunk_index=0, content="b",
            score=0.9, strategy="bm25_paragraph",
            granularity="paragraph",
        )
        assert _dedupe_key(hit_a) == _dedupe_key(hit_b)