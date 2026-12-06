"""词嵌入配置管理与专用模型列表测试。"""
from __future__ import annotations

import importlib

import httpx
import pytest

from app.models.schemas import ModelProfileCreate, ModelProfileListModelsRequest


def _service():
    """延迟加载新服务，让缺失功能表现为明确的测试失败。"""
    try:
        return importlib.import_module("app.services.embedding_profile")
    except ModuleNotFoundError as exc:
        pytest.fail(f"词嵌入配置服务尚未实现: {exc}")


class _FakeRow:
    def __init__(self, data: dict):
        object.__setattr__(self, "_data", dict(data))
        for key, value in data.items():
            object.__setattr__(self, key, value)

    def __setattr__(self, key, value):
        object.__setattr__(self, key, value)
        if key != "_data":
            self._data[key] = value


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return list(self._rows)


def _literal_value(node):
    if node is None:
        return None
    value = getattr(node, "value", None)
    if value is not None and not hasattr(value, "__clause_element__"):
        return value
    name = node.__class__.__name__
    if name in ("true", "True_"):
        return True
    if name in ("false", "False_"):
        return False
    return node


def _where_filters(statement):
    where = getattr(statement, "whereclause", None)
    if where is None:
        return {}
    left = getattr(where, "left", None)
    right = getattr(where, "right", None)
    if left is None:
        return {}
    name = getattr(left, "key", None) or getattr(left, "name", None)
    return {name: _literal_value(right)} if name else {}


class _FakeDb:
    """只模拟数据库边界，配置校验和状态变更仍执行真实服务代码。"""

    def __init__(self):
        self.rows: dict[str, _FakeRow] = {}
        self._pending = None
        self.rollbacks = 0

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
                if not name and isinstance(key, str):
                    name = key
                if name:
                    values[name] = _literal_value(value)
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
        self.rollbacks += 1


@pytest.fixture()
def db(monkeypatch):
    fake = _FakeDb()
    secrets: dict[str, str] = {}

    async def set_secret(_db, ref, value):
        secrets[ref] = value

    async def delete_secret(_db, ref):
        secrets.pop(ref, None)

    async def resolve_secret(_db, kind, ref):
        if kind == "environment":
            raise ValueError("环境变量未设置")
        if ref not in secrets:
            raise ValueError("密钥不存在")
        return secrets[ref]

    svc = _service()
    monkeypatch.setattr(svc.secret_store, "set_secret", set_secret)
    monkeypatch.setattr(svc.secret_store, "delete_secret", delete_secret)
    monkeypatch.setattr(svc.secret_store, "resolve_secret", resolve_secret)
    # 默认桩掉真实探测：存储类用例不依赖网络，探测用例显式换回真实实现。
    fake.real_probe = svc._probe_embedding_model
    probes: list[tuple] = []
    fake.probes = probes

    async def record_probe(base_url, api_key, model):
        probes.append((base_url, api_key, model))

    monkeypatch.setattr(svc, "_probe_embedding_model", record_probe)
    return fake, secrets


def _payload(**kwargs):
    data = {
        "name": "硅基流动向量",
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "BAAI/bge-m3",
        "api_key": "sk-embedding",
    }
    data.update(kwargs)
    return ModelProfileCreate(**data)


@pytest.mark.asyncio
async def test_first_embedding_profile_is_default_and_secret_is_not_returned(db):
    fake, secrets = db
    svc = _service()

    created = await svc.create_profile(fake, _payload())

    assert created.is_default is True
    assert created.model == "BAAI/bge-m3"
    assert created.secret_ref == f"embedding/{created.id}"
    assert not hasattr(created, "api_key")
    assert secrets[created.secret_ref] == "sk-embedding"


@pytest.mark.asyncio
async def test_setting_another_default_demotes_previous_embedding_profile(db):
    fake, _ = db
    svc = _service()
    first = await svc.create_profile(fake, _payload(name="第一"))
    second = await svc.create_profile(
        fake, _payload(name="第二", model="Qwen/Qwen3-Embedding-8B")
    )

    await svc.set_default_profile(fake, second.id)

    rows = await svc.list_profile_rows(fake)
    assert [row.id for row in rows] == [second.id, first.id]
    assert sum(row.is_default for row in rows) == 1


@pytest.mark.asyncio
async def test_default_embedding_profile_cannot_be_deleted_while_others_exist(db):
    fake, _ = db
    svc = _service()
    first = await svc.create_profile(fake, _payload(name="默认"))
    await svc.create_profile(fake, _payload(name="其他"))

    with pytest.raises(svc.ModelProfileDefaultConflictError):
        await svc.delete_profile(fake, first.id)


@pytest.mark.asyncio
async def test_update_with_empty_api_key_preserves_embedding_secret(db):
    fake, secrets = db
    svc = _service()
    created = await svc.create_profile(fake, _payload())

    updated = await svc.update_profile(
        fake,
        created.id,
        svc.ModelProfileUpdate(name="改名", api_key=""),
    )

    assert updated.name == "改名"
    assert secrets[created.secret_ref] == "sk-embedding"


@pytest.mark.asyncio
async def test_keychain_secret_ref_is_server_owned_and_cannot_overwrite_llm_key(db):
    fake, secrets = db
    svc = _service()
    secrets["profile/llm"] = "sk-llm"

    created = await svc.create_profile(
        fake, _payload(secret_ref="profile/llm")
    )

    assert created.secret_ref == f"embedding/{created.id}"
    assert secrets["profile/llm"] == "sk-llm"
    updated = await svc.update_profile(
        fake,
        created.id,
        svc.ModelProfileUpdate(secret_ref="profile/llm", api_key="sk-new"),
    )
    assert updated.secret_ref == created.secret_ref
    assert secrets["profile/llm"] == "sk-llm"
    assert secrets[created.secret_ref] == "sk-new"


@pytest.mark.asyncio
async def test_failed_embedding_profile_insert_rolls_back_before_secret_cleanup(
    db, monkeypatch
):
    fake, _ = db
    svc = _service()

    async def fail_pending_commit():
        if fake._pending is not None:
            raise RuntimeError("模拟配置插入失败")

    monkeypatch.setattr(fake, "commit", fail_pending_commit)

    with pytest.raises(svc.ModelProfileInvalidInputError):
        await svc.create_profile(fake, _payload())
    assert fake.rollbacks == 1


@pytest.mark.asyncio
async def test_create_probes_selected_model_before_saving(db):
    fake, _ = db
    svc = _service()

    await svc.create_profile(fake, _payload(model="model-a"))

    assert fake.probes == [
        ("https://api.siliconflow.cn/v1", "sk-embedding", "model-a")
    ]


@pytest.mark.asyncio
async def test_create_can_skip_probe_for_e2e_mock_mode(db):
    fake, _ = db
    svc = _service()

    await svc.create_profile(fake, _payload(), validate=False)

    assert fake.probes == []


@pytest.mark.asyncio
async def test_create_rejects_unreachable_model_and_saves_nothing(db, monkeypatch):
    fake, secrets = db
    svc = _service()
    monkeypatch.setattr(svc, "_probe_embedding_model", fake.real_probe)
    _ProbeClient.error = httpx.ConnectError("连接被拒绝")
    monkeypatch.setattr(svc.httpx, "AsyncClient", _ProbeClient)

    with pytest.raises(svc.ModelProfileInvalidInputError) as exc_info:
        await svc.create_profile(fake, _payload(model="bad-model"))

    message = str(exc_info.value)
    assert "bad-model" in message
    assert "校验失败" in message
    assert fake.rows == {}
    assert secrets == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"data": []},
        {"data": [{"embedding": []}]},
        {"data": [{"embedding": ["not-a-number"]}]},
        {"data": "invalid"},
    ],
)
async def test_create_rejects_response_without_valid_vector(db, monkeypatch, payload):
    fake, _ = db
    svc = _service()
    monkeypatch.setattr(svc, "_probe_embedding_model", fake.real_probe)
    _ProbeClient.error = None
    _ProbeClient.payload = payload
    monkeypatch.setattr(svc.httpx, "AsyncClient", _ProbeClient)

    with pytest.raises(svc.ModelProfileInvalidInputError) as exc_info:
        await svc.create_profile(fake, _payload(model="broken-model"))

    assert "broken-model" in str(exc_info.value)
    assert "校验失败" in str(exc_info.value)
    assert fake.rows == {}


@pytest.mark.asyncio
async def test_create_saves_when_probe_returns_valid_vector(db, monkeypatch):
    fake, secrets = db
    svc = _service()
    monkeypatch.setattr(svc, "_probe_embedding_model", fake.real_probe)
    _ProbeClient.error = None
    _ProbeClient.payload = {"data": [{"embedding": [0.1, 0.2, 0.3]}]}
    _ProbeClient.requests = []
    monkeypatch.setattr(svc.httpx, "AsyncClient", _ProbeClient)

    created = await svc.create_profile(fake, _payload())

    assert created.model == "BAAI/bge-m3"
    assert secrets[created.secret_ref] == "sk-embedding"
    assert _ProbeClient.requests == [
        {
            "url": "https://api.siliconflow.cn/v1/embeddings",
            "headers": {"Authorization": "Bearer sk-embedding"},
            "json": {"model": "BAAI/bge-m3", "input": "ping"},
        }
    ]


@pytest.mark.asyncio
async def test_probe_profile_dimension_returns_selected_model_vector_length(
    db, monkeypatch
):
    """重建索引前用同一配置真实探测一次，得到所选模型的输出维度。"""
    fake, _ = db
    svc = _service()
    created = await svc.create_profile(fake, _payload())

    async def _fake_probe(base_url, api_key, model):
        assert (base_url, api_key, model) == (
            created.base_url,
            "sk-embedding",
            created.model,
        )
        return [0.1] * 1536

    monkeypatch.setattr(svc, "_probe_embedding_model", _fake_probe)

    dim = await svc.probe_profile_dimension(fake, created.id)

    assert dim == 1536


@pytest.mark.asyncio
async def test_probe_profile_dimension_rejects_unknown_profile(db):
    fake, _ = db
    svc = _service()

    with pytest.raises(svc.ModelProfileNotFoundError):
        await svc.probe_profile_dimension(fake, "missing-profile")


@pytest.mark.asyncio
async def test_build_index_provider_uses_profile_endpoint_and_secret(db, monkeypatch):
    fake, _ = db
    svc = _service()
    created = await svc.create_profile(fake, _payload())
    row = await svc.get_profile_row(fake, created.id)

    provider = await svc.build_index_provider(fake, row, dim=3)

    calls = []

    def _fake_post(url, **kwargs):
        calls.append({"url": url, **kwargs})
        return httpx.Response(
            200,
            json={"data": [{"embedding": [0.1, 0.2, 0.3]}]},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr("httpx.post", _fake_post)

    assert provider.dim == 3
    assert provider.model_name == "BAAI/bge-m3"
    provider.embed_texts(["a"])
    assert calls[0]["url"] == "https://api.siliconflow.cn/v1/embeddings"
    assert calls[0]["headers"] == {"Authorization": "Bearer sk-embedding"}
    assert calls[0]["json"] == {"model": "BAAI/bge-m3", "input": ["a"]}


@pytest.mark.asyncio
async def test_rename_only_update_does_not_probe(db):
    fake, _ = db
    svc = _service()
    created = await svc.create_profile(fake, _payload())
    fake.probes.clear()

    await svc.update_profile(fake, created.id, svc.ModelProfileUpdate(name="仅改名"))

    assert fake.probes == []


@pytest.mark.asyncio
async def test_update_with_new_model_probes_using_stored_secret(db):
    fake, _ = db
    svc = _service()
    created = await svc.create_profile(fake, _payload())
    fake.probes.clear()

    await svc.update_profile(
        fake, created.id, svc.ModelProfileUpdate(model="new-embedding-model")
    )

    assert fake.probes == [(created.base_url, "sk-embedding", "new-embedding-model")]


@pytest.mark.asyncio
async def test_update_probe_failure_keeps_original_models(db, monkeypatch):
    fake, _ = db
    svc = _service()
    created = await svc.create_profile(fake, _payload())
    monkeypatch.setattr(svc, "_probe_embedding_model", fake.real_probe)
    _ProbeClient.error = httpx.ConnectError("连接被拒绝")
    monkeypatch.setattr(svc.httpx, "AsyncClient", _ProbeClient)

    with pytest.raises(svc.ModelProfileInvalidInputError):
        await svc.update_profile(
            fake, created.id, svc.ModelProfileUpdate(model="bad-model")
        )

    rows = await svc.list_profile_rows(fake)
    assert rows[0].model == "BAAI/bge-m3"


class _ProbeClient:
    """模拟 ``POST {base_url}/embeddings`` 探测请求。"""

    payload = {"data": [{"embedding": [0.1, 0.2]}]}
    requests: list[dict] = []
    error: Exception | None = None

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, headers=None, json=None):
        self.requests.append({"url": url, "headers": headers, "json": json})
        if self.error is not None:
            raise self.error
        return _Response(self.payload)


class _Response:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class _Client:
    """记录真实 HTTP 边界收到的 URL、参数和鉴权头。"""

    payload = {"data": []}
    requests: list[dict] = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, headers=None, params=None):
        self.requests.append({"url": url, "headers": headers, "params": params})
        return _Response(self.payload)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("base_url", "expected_url", "expected_params"),
    [
        (
            "https://api.siliconflow.cn/v1",
            "https://api.siliconflow.cn/v1/models",
            {"sub_type": "embedding"},
        ),
        (
            "https://openrouter.ai/api/v1",
            "https://openrouter.ai/api/v1/embeddings/models",
            None,
        ),
        (
            "https://api.moark.com/v1",
            "https://api.moark.com/v1/models",
            {"type": "embeddings"},
        ),
    ],
)
async def test_supported_providers_fetch_only_embedding_models(
    db, monkeypatch, base_url, expected_url, expected_params
):
    fake, _ = db
    svc = _service()
    _Client.payload = {"data": [{"id": "embedding-b"}, {"id": "embedding-a"}]}
    _Client.requests = []
    monkeypatch.setattr(svc.httpx, "AsyncClient", _Client)

    models = await svc.list_remote_models(
        fake,
        ModelProfileListModelsRequest(base_url=base_url, api_key="sk-test"),
    )

    assert models == ["embedding-a", "embedding-b"]
    assert _Client.requests == [
        {
            "url": expected_url,
            "headers": {"Authorization": "Bearer sk-test"},
            "params": expected_params,
        }
    ]


@pytest.mark.asyncio
async def test_aliyun_returns_builtin_embedding_models_without_network(db, monkeypatch):
    """阿里云无 OpenAI 兼容模型列表接口：直接返回官方内置候选，不发起请求。"""
    fake, _ = db
    svc = _service()

    def _fail_client(*args, **kwargs):
        raise AssertionError("内置候选不应发起网络请求")

    monkeypatch.setattr(svc.httpx, "AsyncClient", _fail_client)

    models = await svc.list_remote_models(
        fake,
        ModelProfileListModelsRequest(
            base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            api_key="",
        ),
    )

    # 官方文档中的 1024 维文本向量模型（与现有索引维度一致）。
    assert models == [
        "qwen3.7-text-embedding",
        "qwen3.7-text-embedding-flash",
        "text-embedding-v4",
        "text-embedding-v3",
    ]
    # v1/v2 固定 1536 维，选了无法重建，不应出现在候选里。
    assert "text-embedding-v1" not in models
    assert "text-embedding-v2" not in models


@pytest.mark.asyncio
async def test_volcengine_model_list_filters_embedding_domain(db, monkeypatch):
    fake, _ = db
    svc = _service()
    _Client.payload = {
        "data": [
            {"id": "doubao-chat", "domain": "Chat"},
            {"id": "doubao-embedding-text-240515", "domain": "Embedding"},
        ]
    }
    monkeypatch.setattr(svc.httpx, "AsyncClient", _Client)

    models = await svc.list_remote_models(
        fake,
        ModelProfileListModelsRequest(
            base_url="https://ark.cn-beijing.volces.com/api/v3",
            api_key="sk-test",
        ),
    )

    assert models == ["doubao-embedding-text-240515"]


@pytest.mark.asyncio
async def test_provider_without_embedding_list_api_requires_manual_input(db):
    fake, _ = db
    svc = _service()

    with pytest.raises(svc.EmbeddingModelListUnsupportedError):
        await svc.list_remote_models(
            fake,
            ModelProfileListModelsRequest(
                base_url="https://open.bigmodel.cn/api/paas/v4",
                api_key="sk-test",
            ),
        )


@pytest.mark.asyncio
async def test_remote_list_can_use_saved_embedding_profile_secret(db, monkeypatch):
    fake, secrets = db
    svc = _service()
    created = await svc.create_profile(fake, _payload())
    _Client.payload = {"data": [{"id": "BAAI/bge-m3"}]}
    _Client.requests = []
    monkeypatch.setattr(svc.httpx, "AsyncClient", _Client)

    await svc.list_remote_models(
        fake,
        ModelProfileListModelsRequest(
            base_url=created.base_url,
            profile_id=created.id,
        ),
    )

    assert secrets[created.secret_ref] == "sk-embedding"
    assert _Client.requests[0]["headers"]["Authorization"] == "Bearer sk-embedding"


@pytest.mark.asyncio
async def test_remote_list_http_error_has_service_specific_error(db, monkeypatch):
    fake, _ = db
    svc = _service()

    class _BrokenClient(_Client):
        async def get(self, *args, **kwargs):
            raise httpx.ConnectError("连接失败")

    monkeypatch.setattr(svc.httpx, "AsyncClient", _BrokenClient)

    with pytest.raises(svc.ModelListUnavailableError):
        await svc.list_remote_models(
            fake,
            ModelProfileListModelsRequest(
                base_url="https://api.siliconflow.cn/v1",
                api_key="sk-test",
            ),
        )


@pytest.mark.asyncio
async def test_remote_list_missing_saved_secret_is_a_readable_service_error(db):
    fake, secrets = db
    svc = _service()
    created = await svc.create_profile(fake, _payload())
    secrets.clear()

    with pytest.raises(svc.ModelProfileSecretError):
        await svc.list_remote_models(
            fake,
            ModelProfileListModelsRequest(
                base_url=created.base_url,
                profile_id=created.id,
            ),
        )


@pytest.mark.asyncio
async def test_remote_list_rejects_non_json_success_response(db, monkeypatch):
    fake, _ = db
    svc = _service()

    class _InvalidJsonResponse(_Response):
        def json(self):
            raise ValueError("不是 JSON")

    class _InvalidJsonClient(_Client):
        async def get(self, *args, **kwargs):
            return _InvalidJsonResponse({})

    monkeypatch.setattr(svc.httpx, "AsyncClient", _InvalidJsonClient)

    with pytest.raises(svc.ModelListUnavailableError):
        await svc.list_remote_models(
            fake,
            ModelProfileListModelsRequest(
                base_url="https://api.siliconflow.cn/v1",
                api_key="sk-test",
            ),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"data": None}, []),
        ({"data": [{"id": 123}, {"id": "valid"}, {"id": " "}]}, ["valid"]),
    ],
)
async def test_remote_list_ignores_malformed_model_entries(
    db, monkeypatch, payload, expected
):
    fake, _ = db
    svc = _service()
    _Client.payload = payload
    monkeypatch.setattr(svc.httpx, "AsyncClient", _Client)

    models = await svc.list_remote_models(
        fake,
        ModelProfileListModelsRequest(
            base_url="https://api.siliconflow.cn/v1",
            api_key="sk-test",
        ),
    )

    assert models == expected
