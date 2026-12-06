"""评测命令行参数单测。"""
import asyncio
import json

from eval.cli import _run_retrieve, build_parser


def test_retrieve_accepts_timeout_and_warmup():
    args = build_parser().parse_args(
        [
            "retrieve",
            "--dataset",
            "tests/fixtures/eval/tiny_beir",
            "--query-timeout-sec",
            "2.5",
            "--warmup",
            "1",
        ]
    )

    assert args.query_timeout_sec == 2.5
    assert args.warmup == 1


def test_rag_command_requires_golden_dataset_and_real_llm_source():
    args = build_parser().parse_args(
        [
            "rag",
            "--dataset",
            "tests/fixtures/eval/tiny_golden.json",
            "--llm-config-db",
            "docqa",
            "--warmup",
            "1",
        ]
    )

    assert args.command == "rag"
    assert args.format == "golden"
    assert args.llm_config_db == "docqa"
    assert args.query_timeout_sec == 120.0


def test_retrieve_can_limit_to_queries_with_qrels_before_limit():
    args = build_parser().parse_args(
        [
            "retrieve",
            "--dataset",
            "tests/fixtures/eval/tiny_beir",
            "--with-qrels-only",
        ]
    )

    assert args.with_qrels_only is True


def test_qrels_filter_runs_before_limit(tmp_path, capsys):
    (tmp_path / "corpus.jsonl").write_text(
        '{"_id":"d1","text":"a"}\n{"_id":"d2","text":"b"}\n',
        encoding="utf-8",
    )
    (tmp_path / "queries.jsonl").write_text(
        '{"_id":"train","text":"train"}\n{"_id":"test","text":"test"}\n',
        encoding="utf-8",
    )
    qrels = tmp_path / "qrels"
    qrels.mkdir()
    (qrels / "test.tsv").write_text(
        "query-id\tcorpus-id\tscore\ntest\td2\t1\n", encoding="utf-8"
    )
    args = build_parser().parse_args(
        [
            "retrieve",
            "--dataset",
            str(tmp_path),
            "--with-qrels-only",
            "--limit-queries",
            "1",
            "--dry-run",
        ]
    )

    asyncio.run(_run_retrieve(args))

    output = capsys.readouterr().out
    assert "queries:         1" in output
    assert "有 qrels 的 query: 1" in output


def test_qrels_filter_excludes_zero_relevance_golden_queries(tmp_path, capsys):
    dataset = tmp_path / "zero.json"
    dataset.write_text(
        json.dumps(
            {
                "corpus": [{"id": "d1", "text": "a"}],
                "queries": [
                    {"id": "q0", "text": "zero", "relevant": {"d1": 0}},
                    {"id": "q1", "text": "positive", "relevant": {"d1": 1}},
                ],
            }
        ),
        encoding="utf-8",
    )
    args = build_parser().parse_args(
        [
            "retrieve",
            "--format",
            "golden",
            "--dataset",
            str(dataset),
            "--with-qrels-only",
            "--dry-run",
        ]
    )

    asyncio.run(_run_retrieve(args))

    output = capsys.readouterr().out
    assert "queries:         1" in output
    assert "有 qrels 的 query: 1" in output
