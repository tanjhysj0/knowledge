"""重排模型配置管理、官方模型候选与默认运行时构造测试。"""
from __future__ import annotations

import importlib

import pytest

from app.models.schemas import ModelProfileCreate, ModelProfileListModelsRequest


def _service():
    try:
        return importlib.import_module("app.services.rerank_profile")
    except ModuleNotFoundError as exc:
        pytest.fail(f"重排配置服务尚未实现: {exc}")


class _FakeRow:
    def __init__(self, data: dict):
        for key, value in data.items():
            object.__setattr__(self, key, value)


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return list(self._rows)


def _where_filters(statement):
    where = getattr(statement, "whereclause", None)
    left = getattr(where, "left", None)
    right = getattr(where, "right", None)
    name = getattr(left, "key", None) or getattr(left, "name", None)
    if not name:
        return {}
    value = getattr(right, "value", right)
    if right.__class__.__name__ in ("true", "True_"):
        value = True
    elif right.__class__.__name__ in ("false", "False_"):
        value = False
    return {name: value}


class _FakeDb:
    """仅模拟数据库边界，默认项与密钥逻辑执行真实服务代码。"""

    def __init__(self):
        self.rows: dict[str, _FakeRow] = {}
        self._pending = None

    def _sorted(self):
        return sorted(
            self.rows.values(), key=lambda row: (not row.is_default, row.created_at)
        )

    async def execute(self, statement, *args, **kwargs):
        if statement.__class__.__name__ == "Update":
            filters = _where_filters(statement)
            values = {}
            for key, value in (getattr(statement, "_values", {}) or {}).items():
                name = getattr(key, "key", None) or getattr(key, "name", None)
                if name:
                    values[name] = getattr(value, "value", value)
            for row in self.rows.values():
                if all(getattr(row, key, None) == value for key, value in filters.items()):
                    for key, value in values.items():
                        setattr(row, key, value)
            return _FakeResult([])
        return _FakeResult(self._sorted())

    async def get(self, model, ident):
        return self.rows.get(ident)

    def add(self, row):
        self._pending = row

    async def commit(self):
        row = self._pending
        if row is not None:
            self.rows[row.id] = _FakeRow(
                {
                    "id": row.id,
                    "name": row.name,
                    "base_url": row.base_url,
                    "model": row.model,
                    "secret_kind": row.secret_kind,
                    "secret_ref": row.secret_ref,
                    "is_default": bool(row.is_default),
                    "created_at": row.created_at,
                    "updated_at": row.updated_at,
                }
            )
            self._pending = None

    async def refresh(self, row):
        return row

    async def delete(self, row):
        self.rows.pop(row.id, None)

    async def rollback(self):
        return None


@pytest.fixture()
def db(monkeypatch):
    fake = _FakeDb()
    secrets: dict[str, str] = {}

    async def set_secret(_db, ref, value):
        secrets[ref] = value

    async def delete_secret(_db, ref):
        secrets.pop(ref, None)

    async def resolve_secret(_db, kind, ref):
        if kind == "environment" or ref not in secrets:
            raise ValueError("密钥不存在")
        return secrets[ref]

    svc = _service()
    monkeypatch.setattr(svc.secret_store, "set_secret", set_secret)
    monkeypatch.setattr(svc.secret_store, "delete_secret", delete_secret)
    monkeypatch.setattr(svc.secret_store, "resolve_secret", resolve_secret)
    probes: list[tuple] = []

    async def record_probe(base_url, api_key, model):
        probes.append((base_url, api_key, model))

    monkeypatch.setattr(svc, "_probe_rerank_model", record_probe)
    return fake, secrets, probes


def _payload(**kwargs):
    data = {
        "name": "硅基流动重排",
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "BAAI/bge-reranker-v2-m3",
        "api_key": "sk-rerank",
    }
    data.update(kwargs)
    return ModelProfileCreate(**data)


@pytest.mark.asyncio
async def test_first_rerank_profile_is_default_and_secret_is_not_returned(db):
    fake, secrets, probes = db
    svc = _service()

    created = await svc.create_profile(fake, _payload())

    assert created.is_default is True
    assert created.secret_ref == f"rerank/{created.id}"
    assert not hasattr(created, "api_key")
    assert secrets[created.secret_ref] == "sk-rerank"
    assert probes == [(created.base_url, "sk-rerank", created.model)]


@pytest.mark.asyncio
async def test_setting_another_default_demotes_previous_rerank_profile(db):
    fake, _, _ = db
    svc = _service()
    first = await svc.create_profile(fake, _payload(name="第一"))
    second = await svc.create_profile(
        fake, _payload(name="第二", model="Qwen/Qwen3-Reranker-0.6B")
    )

    await svc.set_default_profile(fake, second.id)

    rows = await svc.list_profile_rows(fake)
    assert [row.id for row in rows] == [second.id, first.id]
    assert sum(row.is_default for row in rows) == 1


@pytest.mark.asyncio
async def test_create_can_skip_probe_for_e2e_mock_mode(db):
    fake, _, probes = db
    svc = _service()

    await svc.create_profile(fake, _payload(), validate=False)

    assert probes == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("base_url", "models"),
    [
        ("https://open.bigmodel.cn/api/paas/v4", ["rerank"]),
        (
            "https://dashscope.aliyuncs.com/compatible-api/v1",
            ["qwen3.7-text-rerank", "qwen3-rerank"],
        ),
        (
            "https://api.siliconflow.cn/v1",
            [
                "BAAI/bge-reranker-v2-m3",
                "Pro/BAAI/bge-reranker-v2-m3",
                "netease-youdao/bce-reranker-base_v1",
                "Qwen/Qwen3-Reranker-0.6B",
                "Qwen/Qwen3-Reranker-4B",
                "Qwen/Qwen3-Reranker-8B",
            ],
        ),
        ("https://openrouter.ai/api/v1", ["cohere/rerank-v3.5"]),
        ("https://api.ppio.com/openai/v1", ["baai/bge-reranker-v2-m3"]),
        (
            "https://ai.gitee.com/v1",
            [
                "bce-reranker-base_v1",
                "bge-reranker-v2-m3",
                "Qwen3-Reranker-0.6B",
                "Qwen3-Reranker-4B",
                "Qwen3-Reranker-8B",
            ],
        ),
        (
            "https://api.cohere.com/v2",
            [
                "rerank-v5.0-pro",
                "rerank-v5.0-fast",
                "rerank-v4.0-pro",
                "rerank-v4.0-fast",
                "rerank-v3.5",
                "rerank-english-v3.0",
                "rerank-multilingual-v3.0",
            ],
        ),
        ("https://api.jina.ai/v1", ["jina-reranker-v3.5"]),
        ("https://api.voyageai.com/v1", ["rerank-2.5", "rerank-2.5-lite"]),
    ],
)
async def test_official_providers_return_only_builtin_rerank_models(
    db, monkeypatch, base_url, models
):
    fake, _, _ = db
    svc = _service()

    def fail_client(*args, **kwargs):
        raise AssertionError("内置重排候选不应发起模型列表请求")

    monkeypatch.setattr(svc.httpx, "AsyncClient", fail_client)
    result = await svc.list_remote_models(
        fake, ModelProfileListModelsRequest(base_url=base_url)
    )

    assert result == models


@pytest.mark.asyncio
async def test_custom_provider_requires_manual_rerank_model(db):
    fake, _, _ = db
    svc = _service()

    with pytest.raises(svc.RerankModelListUnsupportedError):
        await svc.list_remote_models(
            fake,
            ModelProfileListModelsRequest(
                base_url="https://rerank.example.com/v1", api_key="sk-test"
            ),
        )


@pytest.mark.asyncio
async def test_default_profile_builds_remote_reranker(db):
    fake, _, _ = db
    svc = _service()
    created = await svc.create_profile(fake, _payload())

    reranker = await svc.build_default_reranker(fake)

    assert reranker is not None
    assert reranker.base_url == created.base_url
    assert reranker.model == created.model
    assert reranker.api_key == "sk-rerank"


@pytest.mark.asyncio
async def test_no_default_profile_keeps_llm_rerank_fallback(db):
    fake, _, _ = db
    svc = _service()

    assert await svc.build_default_reranker(fake) is None
