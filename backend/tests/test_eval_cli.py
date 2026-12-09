"""评测命令行参数单测。"""
import asyncio
import json

import pytest

from app.services.retrieval.remote_reranker import RemoteReranker
from eval import cli as eval_cli
from eval.cli import (
    _load_embedding_profile,
    _run_init_db,
    _run_retrieve,
    build_parser,
)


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


def test_retrieve_accepts_remote_rerank():
    args = build_parser().parse_args(
        [
            "retrieve",
            "--dataset",
            "tests/fixtures/eval/tiny_beir",
            "--rerank",
            "remote",
        ]
    )

    assert args.rerank == "remote"


class _RerankProfileSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False


def test_remote_rerank_loads_default_profile(monkeypatch):
    """远程评测必须使用数据库默认配置，不能退回无重排。"""

    async def build_default(db):
        assert isinstance(db, _RerankProfileSession)
        return RemoteReranker(
            base_url="https://dashscope.aliyuncs.com/compatible-api/v1",
            api_key="test-key",
            model="qwen3.7-text-rerank",
        )

    monkeypatch.setattr(
        "app.core.database.get_session_maker",
        lambda: lambda: _RerankProfileSession(),
    )
    monkeypatch.setattr(
        "app.services.rerank_profile.build_default_reranker", build_default
    )

    reranker = asyncio.run(eval_cli._load_reranker("remote"))

    assert reranker.model == "qwen3.7-text-rerank"
    assert reranker.base_url == "https://dashscope.aliyuncs.com/compatible-api/v1"


def test_remote_rerank_missing_default_profile_stops(monkeypatch):
    async def build_default(db):
        return None

    monkeypatch.setattr(
        "app.core.database.get_session_maker",
        lambda: lambda: _RerankProfileSession(),
    )
    monkeypatch.setattr(
        "app.services.rerank_profile.build_default_reranker", build_default
    )

    with pytest.raises(SystemExit, match="默认远程重排配置"):
        asyncio.run(eval_cli._load_reranker("remote"))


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


def test_retrieve_accepts_embedding_profile_default():
    args = build_parser().parse_args(
        [
            "retrieve",
            "--dataset",
            "tests/fixtures/eval/tiny_beir",
            "--embedding-profile",
            "default",
            "--embedding-config-db",
            "docqa",
        ]
    )

    assert args.embedding_profile == "default"
    assert args.embedding_config_db == "docqa"


def test_embedding_profile_default_missing_stops(monkeypatch):
    """库里没有默认词嵌入配置时必须停止，不能退回全局模型。"""

    class _EmptyResult:
        def scalars(self):
            return self

        def first(self):
            return None

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc_info):
            return False

        async def execute(self, *args, **kwargs):
            return _EmptyResult()

    class _Engine:
        async def dispose(self):
            return None

    monkeypatch.setattr(
        "sqlalchemy.ext.asyncio.create_async_engine", lambda url: _Engine()
    )
    monkeypatch.setattr(
        "sqlalchemy.ext.asyncio.AsyncSession", lambda engine: _Session()
    )
    args = build_parser().parse_args(
        [
            "retrieve",
            "--dataset",
            "tests/fixtures/eval/tiny_beir",
            "--embedding-profile",
            "default",
        ]
    )

    with pytest.raises(SystemExit, match="默认词嵌入配置"):
        asyncio.run(_load_embedding_profile(args))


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


def test_rag_command_accepts_embedding_profile():
    """rag 也要能指定词嵌入配置，否则评测文档的 profile 为空、检索会退化。"""
    args = build_parser().parse_args(
        [
            "rag",
            "--dataset",
            "tests/fixtures/eval/tiny_golden.json",
            "--embedding-profile",
            "default",
            "--embedding-config-db",
            "docqa",
        ]
    )

    assert args.embedding_profile == "default"
    assert args.embedding_config_db == "docqa"


def test_init_db_falls_back_to_settings_connection(monkeypatch):
    """未显式传连接参数时用 settings，避免回落到 localhost:5432。"""
    captured = {}

    class _Conn:
        async def fetchval(self, *args):
            return 1

        async def close(self):
            return None

    async def _fake_connect(**kwargs):
        captured.update(kwargs)
        return _Conn()

    monkeypatch.setattr("asyncpg.connect", _fake_connect)
    args = build_parser().parse_args(["init-db"])

    asyncio.run(_run_init_db(args))

    assert captured["port"] == 55432
    assert captured["database"] == "postgres"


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
