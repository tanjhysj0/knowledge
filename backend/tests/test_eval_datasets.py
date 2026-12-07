"""评测数据集加载单测（BEIR / golden / HuggingFace 归一化）。"""
import json
from pathlib import Path

import pytest

from eval.datasets import (
    CorpusDoc,
    EvalDataset,
    EvalQuery,
    dataset_stats,
    load_beir_dataset,
    load_eval_dataset,
    load_golden_dataset,
    write_beir_dataset,
)
from eval.hf import (
    _classify_split,
    normalize_corpus_rows,
    normalize_qrels_rows,
    normalize_query_rows,
)


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )


def _write_beir(
    root: Path,
    corpus: list[dict],
    queries: list[dict],
    qrels: list[tuple[str, str, int]],
    qrels_path: str = "qrels/test.tsv",
) -> None:
    _write_jsonl(root / "corpus.jsonl", corpus)
    _write_jsonl(root / "queries.jsonl", queries)
    target = root / qrels_path
    target.parent.mkdir(parents=True, exist_ok=True)
    lines = ["query-id\tcorpus-id\tscore"]
    lines.extend(f"{qid}\t{docid}\t{score}" for qid, docid, score in qrels)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")


class TestLoadBeir:
    def test_reads_corpus_queries_and_qrels(self, tmp_path):
        _write_beir(
            tmp_path,
            corpus=[
                {"_id": "d1", "text": "张三结义", "title": "桃园"},
                {"_id": "d2", "text": "曹操南下"},
            ],
            queries=[{"_id": "q1", "text": "谁结义？"}],
            qrels=[("q1", "d1", 1)],
        )

        dataset = load_beir_dataset(tmp_path)

        assert dataset.corpus_count == 2
        assert dataset.query_count == 1
        assert dataset.corpus[0] == CorpusDoc(id="d1", text="张三结义", title="桃园")
        assert dataset.queries[0].relevant == {"d1": 1}

    def test_prefers_test_qrels_over_train(self, tmp_path):
        _write_beir(
            tmp_path,
            corpus=[{"_id": "d1", "text": "a"}],
            queries=[{"_id": "q1", "text": "q"}],
            qrels=[("q1", "d1", 2)],
            qrels_path="qrels/train.tsv",
        )
        _write_beir(
            tmp_path,
            corpus=[{"_id": "d1", "text": "a"}],
            queries=[{"_id": "q1", "text": "q"}],
            qrels=[("q1", "d1", 1)],
            qrels_path="qrels/test.tsv",
        )

        dataset = load_beir_dataset(tmp_path)

        assert dataset.queries[0].relevant == {"d1": 1}

    def test_parses_four_column_qrels(self, tmp_path):
        _write_jsonl(tmp_path / "corpus.jsonl", [{"_id": "d1", "text": "a"}])
        _write_jsonl(tmp_path / "queries.jsonl", [{"_id": "q1", "text": "q"}])
        qrels = tmp_path / "qrels" / "test.tsv"
        qrels.parent.mkdir(parents=True)
        qrels.write_text("q1 0 d1 3\n", encoding="utf-8")

        dataset = load_beir_dataset(tmp_path)

        assert dataset.queries[0].relevant == {"d1": 3}

    def test_missing_qrels_raises(self, tmp_path):
        _write_jsonl(tmp_path / "corpus.jsonl", [{"_id": "d1", "text": "a"}])
        _write_jsonl(tmp_path / "queries.jsonl", [{"_id": "q1", "text": "q"}])

        with pytest.raises(ValueError, match="qrels"):
            load_beir_dataset(tmp_path)

    def test_duplicate_query_id_raises(self, tmp_path):
        _write_beir(
            tmp_path,
            corpus=[{"_id": "d1", "text": "a"}],
            queries=[{"_id": "q1", "text": "q"}, {"_id": "q1", "text": "q2"}],
            qrels=[("q1", "d1", 1)],
        )

        with pytest.raises(ValueError, match="queries"):
            load_beir_dataset(tmp_path)

    def test_qrels_for_unknown_document_raises(self, tmp_path):
        _write_beir(
            tmp_path,
            corpus=[{"_id": "d1", "text": "a"}],
            queries=[{"_id": "q1", "text": "q"}],
            qrels=[("q1", "d-missing", 1)],
        )

        with pytest.raises(ValueError, match="d-missing"):
            load_beir_dataset(tmp_path)


class TestLoadGolden:
    def test_reads_relevant_ids(self, tmp_path):
        path = tmp_path / "golden.json"
        path.write_text(
            json.dumps(
                {
                    "name": "novel",
                    "corpus": [{"id": "n1", "text": "林黛玉进贾府"}],
                    "queries": [
                        {
                            "id": "g1",
                            "text": "谁进贾府？",
                            "relevant_ids": ["n1"],
                            "reference_answer": "林黛玉进贾府。",
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        dataset = load_golden_dataset(path)

        assert dataset.name == "novel"
        assert dataset.queries[0].relevant == {"n1": 1}
        assert dataset.queries[0].reference_answer == "林黛玉进贾府。"

    def test_rejects_unknown_relevant_id(self, tmp_path):
        path = tmp_path / "golden.json"
        path.write_text(
            json.dumps(
                {
                    "corpus": [{"id": "n1", "text": "a"}],
                    "queries": [
                        {"id": "g1", "text": "q", "relevant_ids": ["missing"]}
                    ],
                }
            ),
            encoding="utf-8",
        )

        with pytest.raises(ValueError, match="missing"):
            load_golden_dataset(path)

    def test_reads_per_query_scope_ids(self, tmp_path):
        path = tmp_path / "golden.json"
        path.write_text(
            json.dumps(
                {
                    "corpus": [
                        {"id": "b1-p1", "text": "a"},
                        {"id": "b2-p1", "text": "b"},
                    ],
                    "queries": [
                        {
                            "id": "q1",
                            "text": "谁进贾府？",
                            "relevant_ids": ["b2-p1"],
                            "scope_ids": ["b2-p1"],
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        dataset = load_golden_dataset(path)

        assert dataset.queries[0].scope == ["b2-p1"]
        assert dataset.queries[0].relevant == {"b2-p1": 1}

    def test_rejects_unknown_scope_id(self, tmp_path):
        path = tmp_path / "golden.json"
        path.write_text(
            json.dumps(
                {
                    "corpus": [{"id": "n1", "text": "a"}],
                    "queries": [
                        {
                            "id": "q1",
                            "text": "q",
                            "relevant_ids": ["n1"],
                            "scope_ids": ["missing"],
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        with pytest.raises(ValueError, match="missing"):
            load_golden_dataset(path)


class TestWriteAndDispatch:
    def test_write_beir_roundtrip(self, tmp_path):
        dataset = EvalDataset(
            name="roundtrip",
            corpus=[CorpusDoc(id="d1", text="a", title="t")],
            queries=[EvalQuery(id="q1", text="q", relevant={"d1": 2})],
        )
        out = tmp_path / "out"

        write_beir_dataset(dataset, out)
        loaded = load_beir_dataset(out)

        assert loaded.corpus_count == 1
        assert loaded.query_count == 1
        assert loaded.queries[0].relevant == {"d1": 2}

    def test_load_eval_dataset_dispatches_by_format(self, tmp_path):
        _write_beir(
            tmp_path,
            corpus=[{"_id": "d1", "text": "a"}],
            queries=[{"_id": "q1", "text": "q"}],
            qrels=[("q1", "d1", 1)],
        )

        dataset = load_eval_dataset("beir", tmp_path)

        assert dataset.name == tmp_path.name

    def test_dataset_stats(self, tmp_path):
        _write_beir(
            tmp_path,
            corpus=[{"_id": "d1", "text": "a"}, {"_id": "d2", "text": "b"}],
            queries=[
                {"_id": "q1", "text": "q1"},
                {"_id": "q2", "text": "q2"},
            ],
            qrels=[("q1", "d1", 1), ("q1", "d2", 1)],
        )

        stats = dataset_stats(load_beir_dataset(tmp_path))

        assert stats["corpus_count"] == 2
        assert stats["query_count"] == 2
        assert stats["queries_with_qrels"] == 1
        assert stats["qrels_count"] == 2
        assert stats["avg_relevant_per_query"] == pytest.approx(2.0)

    def test_zero_relevance_is_excluded_from_stats_and_metric_input(self):
        dataset = EvalDataset(
            name="zero-qrels",
            corpus=[CorpusDoc(id="d1", text="a"), CorpusDoc(id="d2", text="b")],
            queries=[
                EvalQuery(id="q0", text="zero", relevant={"d1": 0}),
                EvalQuery(
                    id="q1", text="positive", relevant={"d1": 1, "d2": 0}
                ),
            ],
        )

        stats = dataset_stats(dataset)

        assert stats["queries_with_qrels"] == 1
        assert stats["qrels_count"] == 1
        assert dataset.qrels() == {"q1": {"d1": 1}}


class TestHuggingFaceNormalization:
    def test_normalize_corpus_rows(self):
        rows = [
            {"_id": "d1", "text": "hello", "title": "t"},
            {"id": "d2", "text": "world"},
        ]

        assert normalize_corpus_rows(rows) == [
            CorpusDoc(id="d1", text="hello", title="t"),
            CorpusDoc(id="d2", text="world", title=""),
        ]

    def test_normalize_query_rows(self):
        rows = [{"_id": "q1", "text": "hi"}, {"id": "q2", "query": "hey"}]

        assert normalize_query_rows(rows) == [("q1", "hi"), ("q2", "hey")]

    def test_normalize_qrels_flat_rows(self):
        rows = [
            {"query-id": "q1", "corpus-id": "d1", "score": 1},
            {"query_id": "q1", "corpus_id": "d2", "score": 2},
        ]

        assert normalize_qrels_rows(rows) == {"q1": {"d1": 1, "d2": 2}}

    def test_normalize_qrels_list_of_dicts(self):
        rows = [
            {
                "query_id": "q1",
                "relevant_docs": [
                    {"corpus_id": "d1", "score": 2},
                    {"_id": "d2"},
                ],
            }
        ]

        assert normalize_qrels_rows(rows) == {"q1": {"d1": 2, "d2": 1}}

    def test_normalize_qrels_parallel_lists(self):
        rows = [
            {"query_id": "q1", "corpus_ids": ["d1", "d2"], "scores": [2, 1]}
        ]

        assert normalize_qrels_rows(rows) == {"q1": {"d1": 2, "d2": 1}}


class TestClassifySplit:
    """BEIR 的 queries 分片也带 title，必须按分片名优先分类。"""

    def test_queries_split_with_title_is_queries(self):
        columns = {"_id", "text", "title"}

        assert _classify_split(columns, "queries") == "queries"

    def test_corpus_split_is_corpus(self):
        columns = {"_id", "text", "title"}

        assert _classify_split(columns, "corpus") == "corpus"

    def test_qrels_columns_win(self):
        columns = {"query-id", "corpus-id", "score"}

        assert _classify_split(columns, "test") == "qrels"

    def test_unknown_columns_return_none(self):
        assert _classify_split({"foo"}, "misc") is None
