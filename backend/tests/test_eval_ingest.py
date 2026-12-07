"""评测入库的路径、manifest 安全校验与失败清理测试。"""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import eval.ingest as ingest_module
from app.models.document import DOCUMENT_SOURCE_EVAL
from eval.datasets import CorpusDoc, EvalDataset, EvalQuery
from eval.ingest import (
    _document_rows,
    dataset_slug,
    document_file_path,
    ingest_dataset,
    manifest_path,
    read_manifest,
)


class TestDatasetSlug:
    def test_normalizes_ascii_name(self):
        assert dataset_slug("BEIR / DuRetrieval-v1") == "beir-duretrieval-v1"

    def test_keeps_chinese_characters(self):
        assert dataset_slug("中文 小说 评测") == "中文-小说-评测"

    def test_empty_name_falls_back(self):
        assert dataset_slug("!!!") == "dataset"


class TestDocumentFilePath:
    def test_builds_eval_prefix(self):
        assert document_file_path("ds", "doc1") == "eval://ds/doc1"

    def test_hashes_overlong_external_id(self):
        external_id = "x" * 600

        path = document_file_path("ds", external_id)

        assert len(path) <= 512
        assert path.startswith("eval://ds/")
        assert path.endswith(hashlib.sha1(external_id.encode()).hexdigest())


class TestManifest:
    def test_manifest_path_is_stable(self):
        assert manifest_path(Path("/tmp/work"), "My Dataset") == Path(
            "/tmp/work/my-dataset.manifest.json"
        )

    def test_read_missing_manifest_returns_none(self, tmp_path):
        assert read_manifest(tmp_path / "missing.json") is None


class TestDocumentRows:
    def test_marks_eval_source_and_records_profile(self):
        """评测文档行必须标记 source=eval，并记录建索引所用的模型配置。"""
        dataset = _dataset()
        rows, mapping = _document_rows(
            dataset,
            "tiny-eval",
            embedding_profile_id="profile-1",
            embedding_model="text-embedding-v4",
        )
        assert len(rows) == 1
        row = rows[0]
        assert row["source"] == DOCUMENT_SOURCE_EVAL
        assert row["embedding_profile_id"] == "profile-1"
        assert row["embedding_model"] == "text-embedding-v4"
        assert mapping  # file_path → external_id 映射非空

    def test_no_profile_falls_back_to_empty(self):
        """未注入配置时，profile 字段留空（检索走全局 provider，与建索引一致）。"""
        dataset = _dataset()
        rows, _ = _document_rows(dataset, "tiny-eval")
        assert rows[0]["source"] == DOCUMENT_SOURCE_EVAL
        assert rows[0]["embedding_profile_id"] == ""
        assert rows[0]["embedding_model"] == ""


def _dataset() -> EvalDataset:
    return EvalDataset(
        name="Tiny Eval",
        corpus=[CorpusDoc(id="d1", text="内容")],
        queries=[EvalQuery(id="q1", text="问题", relevant={"d1": 1})],
    )


def _settings() -> SimpleNamespace:
    return SimpleNamespace(
        postgres_db="knowledge_eval",
        embedding_provider="http",
        embedding_model="BAAI/bge-m3",
    )


def _write_manifest(path: Path, **overrides) -> None:
    payload = {
        "dataset_name": "Tiny Eval",
        "dataset_format": "beir",
        "document_ids": [6],
        "external_to_document": {"d1": 6},
        "document_to_external": {"6": "d1"},
        "corpus_count": 1,
        "embedding_provider": "http",
        "embedding_model": "BAAI/bge-m3",
        "db_name": "knowledge_eval",
    }
    payload.update(overrides)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _stub_init_db(monkeypatch) -> None:
    async def init_db():
        return None

    monkeypatch.setattr("app.core.database.init_db", init_db)


@pytest.mark.asyncio
@pytest.mark.parametrize("reset", [True, False])
@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("db_name", "another_eval", "数据库"),
        ("embedding_provider", "local", "embedding_provider"),
        ("embedding_model", "other-model", "embedding_model"),
    ],
)
async def test_manifest_environment_mismatch_blocks_delete_and_reuse(  # noqa: PLR0917  参数化测试入参多
    tmp_path, monkeypatch, reset, field, value, message
):
    """数据库或 embedding 环境变化时，不得删除或复用旧 manifest。"""
    dataset = _dataset()
    manifest_file = manifest_path(tmp_path, dataset.name)
    _write_manifest(manifest_file, **{field: value})
    monkeypatch.setattr("app.core.config.get_settings", _settings)
    _stub_init_db(monkeypatch)
    deleted = []

    async def delete_documents(document_ids):
        deleted.append(list(document_ids))
        return len(document_ids)

    monkeypatch.setattr(ingest_module, "delete_eval_documents", delete_documents)

    with pytest.raises(ValueError, match=message):
        await ingest_dataset(dataset, tmp_path, reset=reset)

    assert deleted == []


@pytest.mark.asyncio
async def test_failed_reset_cleans_partial_rows_and_stale_manifest(
    tmp_path, monkeypatch
):
    """重置后导入失败时，清理新旧 ID，并不保留指向已删除数据的 manifest。"""
    dataset = _dataset()
    manifest_file = manifest_path(tmp_path, dataset.name)
    _write_manifest(manifest_file)
    monkeypatch.setattr("app.core.config.get_settings", _settings)
    _stub_init_db(monkeypatch)
    deleted = []

    async def delete_documents(document_ids):
        deleted.append(list(document_ids))
        return len(document_ids)

    async def insert_documents(
        dataset,
        slug,
        external_to_document=None,
        document_to_external=None,
        **kwargs,
    ):
        if external_to_document is not None:
            external_to_document["d1"] = 7
        if document_to_external is not None:
            document_to_external[7] = "d1"
        raise RuntimeError("导入中断")

    monkeypatch.setattr(ingest_module, "delete_eval_documents", delete_documents)
    monkeypatch.setattr(ingest_module, "_insert_documents", insert_documents)

    with pytest.raises(RuntimeError, match="导入中断"):
        await ingest_dataset(dataset, tmp_path, reset=True)

    assert deleted == [[6], [7]]
    assert not manifest_file.exists()


@pytest.mark.asyncio
async def test_manifest_profile_mismatch_blocks_reuse(tmp_path, monkeypatch):
    """旧 manifest 属于某条词嵌入配置时，未指定配置的复用它必须被拒绝。"""
    dataset = _dataset()
    manifest_file = manifest_path(tmp_path, dataset.name)
    _write_manifest(manifest_file, embedding_profile_id="old-profile")
    monkeypatch.setattr("app.core.config.get_settings", _settings)
    _stub_init_db(monkeypatch)

    with pytest.raises(ValueError, match="embedding_profile_id"):
        await ingest_dataset(dataset, tmp_path, reset=False)


class _FakeProfileProvider:
    """词嵌入配置构造出的远端 provider 替身。"""

    model_name = "text-embedding-v4"
    dim = 1024


@pytest.mark.asyncio
async def test_injected_profile_provider_is_recorded_in_manifest(
    tmp_path, monkeypatch
):
    """注入词嵌入配置后，向量构建与 manifest 溯源都要用它。"""
    dataset = _dataset()
    monkeypatch.setattr("app.core.config.get_settings", _settings)
    _stub_init_db(monkeypatch)
    captured = {}

    async def insert_documents(
        dataset, slug, external_to_document, document_to_external, **kwargs
    ):
        external_to_document["d1"] = 7
        document_to_external[7] = "d1"
        captured["insert_kwargs"] = kwargs

    async def insert_indexes(
        dataset, external_to_document, batch_size, provider=None
    ):
        captured["provider"] = provider

    monkeypatch.setattr(ingest_module, "_insert_documents", insert_documents)
    monkeypatch.setattr(ingest_module, "_insert_indexes", insert_indexes)
    provider = _FakeProfileProvider()

    result = await ingest_dataset(
        dataset, tmp_path, provider=provider, embedding_profile_id="profile-1"
    )

    assert captured["provider"] is provider
    assert result.embedding_profile_id == "profile-1"
    # 建索引所用的配置必须写进 documents 行，供检索路径按 profile 解析模型。
    assert captured["insert_kwargs"]["embedding_profile_id"] == "profile-1"
    assert captured["insert_kwargs"]["embedding_model"] == "text-embedding-v4"
    manifest = read_manifest(manifest_path(tmp_path, dataset.name))
    assert manifest["embedding_provider"] == "http"
    assert manifest["embedding_model"] == "text-embedding-v4"
    assert manifest["embedding_profile_id"] == "profile-1"
