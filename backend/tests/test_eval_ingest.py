"""评测入库的路径、manifest 安全校验与失败清理测试。"""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import eval.ingest as ingest_module
from eval.datasets import CorpusDoc, EvalDataset, EvalQuery
from eval.ingest import (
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
async def test_manifest_environment_mismatch_blocks_delete_and_reuse(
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
        dataset, slug, external_to_document=None, document_to_external=None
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
