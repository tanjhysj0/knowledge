"""模型配置（model_profiles）服务层测试（对齐 ../Euler 数据结构）。

用内存假 DB 覆盖：CRUD、默认唯一性、密钥不回显、编辑留空保密钥、
远程模型列表拉取、运行时同步。
"""
from __future__ import annotations

import pytest

from app.models.model_profile import ModelProfile
from app.models.schemas import (
    ModelProfileCreate,
    ModelProfileListModelsRequest,
    ModelProfileUpdate,
)
from app.services import model_profile as svc
from app.services.model_profile import (
    ModelProfileDefaultConflictError,
    ModelProfileInvalidInputError,
    ModelProfileNotFoundError,
    ModelListUnavailableError,
    normalize_models,
)


# ----------------- 假 DB -----------------


class _FakeRow:
    """模拟 ORM 行：属性写入同步回内部数据，保证更新持久化。"""

    def __init__(self, data: dict):
        object.__setattr__(self, "_data", dict(data))
        for k, v in data.items():
            object.__setattr__(self, k, v)

    def __setattr__(self, key, value):
        object.__setattr__(self, key, value)
        if key != "_data":
            self._data[key] = value

    def to_dict(self) -> dict:
        return dict(self._data)


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return list(self._rows)


def _literal_value(node):
    """从 where 右操作数取出 Python 标量（兼容 BindParameter / true() / false()）。"""
    if node is None:
        return None
    val = getattr(node, "value", None)
    if val is not None and not hasattr(val, "__clause_element__"):
        return val
    cls = node.__class__.__name__
    if cls in ("true", "True_"):
        return True
    if cls in ("false", "False_"):
        return False
    return node


def _where_filters(stmt):
    """从 update/select 的 whereclause 提取 {列名: 值}（仅支持单层 =/is_）。"""
    where = getattr(stmt, "whereclause", None)
    if where is None:
        return {}
    filters: dict = {}
    left = getattr(where, "left", None)
    right = getattr(where, "right", None)
    if left is not None:
        col = getattr(left, "key", None) or getattr(left, "name", None)
        if col is not None:
            filters[col] = _literal_value(right)
    return filters


class _FakeDb:
    """内存存储，支持 service 用到的 db.execute/get/add/commit/refresh/delete。"""

    def __init__(self):
        self.rows: dict[str, _FakeRow] = {}  # id -> 行对象
        self.commits = 0
        self._pending = None

    def _sorted(self):
        items = list(self.rows.values())
        items.sort(key=lambda r: (not r.is_default, r.created_at))
        return items

    async def execute(self, stmt, *args, **kwargs):
        kind = stmt.__class__.__name__
        if kind == "Update":
            filters = _where_filters(stmt)
            raw_values = getattr(stmt, "_values", {}) or {}
            values: dict = {}
            for k, v in raw_values.items():
                name = getattr(k, "key", None) or getattr(k, "name", None)
                if not name and isinstance(k, str):
                    name = k
                if name:
                    values[name] = _literal_value(v)
            for r in self.rows.values():
                if all(getattr(r, k, None) == v for k, v in filters.items()):
                    for k, v in values.items():
                        setattr(r, k, v)
            return _FakeResult([])
        # select：返回全量（service 只查 model_profiles）
        return _FakeResult(self._sorted())

    async def get(self, model, ident):
        return self.rows.get(ident)

    def add(self, row):
        self._pending = row

    async def commit(self):
        self.commits += 1
        pending = self._pending
        if pending is not None:
            data = {
                "id": pending.id,
                "name": pending.name,
                "base_url": pending.base_url,
                "models": list(pending.models or []),
                "secret_kind": pending.secret_kind,
                "secret_ref": pending.secret_ref,
                "is_default": bool(pending.is_default),
                "created_at": pending.created_at,
                "updated_at": pending.updated_at,
            }
            self.rows[pending.id] = _FakeRow(data)
            self._pending = None

    async def refresh(self, row):
        # 行对象属性已在 service 中赋值，无需额外同步。
        return row

    async def delete(self, row):
        self.rows.pop(row.id, None)


# ----------------- 夹具 -----------------


@pytest.fixture()
def db(monkeypatch):
    fake = _FakeDb()
    captured: dict = {"runtime": None, "secrets": {}}

    async def _set_secret(_db, ref, value):
        captured["secrets"][ref] = value

    async def _get_secret(_db, ref):
        return captured["secrets"].get(ref)

    async def _del_secret(_db, ref):
        captured["secrets"].pop(ref, None)

    async def _resolve_secret(_db, secret_kind, secret_ref):
        if secret_kind == "environment":
            raise ValueError("env not set in test")
        val = captured["secrets"].get(secret_ref)
        if not val:
            raise ValueError("missing")
        return val

    def _set_runtime(cfg):
        captured["runtime"] = cfg

    def _reset_runtime():
        captured["runtime"] = None

    monkeypatch.setattr(svc.secret_store, "set_secret", _set_secret)
    monkeypatch.setattr(svc.secret_store, "get_secret", _get_secret)
    monkeypatch.setattr(svc.secret_store, "delete_secret", _del_secret)
    monkeypatch.setattr(svc.secret_store, "resolve_secret", _resolve_secret)
    monkeypatch.setattr(svc, "set_runtime_model", _set_runtime)
    monkeypatch.setattr(svc, "reset_runtime_model", _reset_runtime)
    return fake, captured


def _make(**kw):
    base = dict(
        name="默认",
        base_url="https://api.openai.com/v1",
        models=["gpt-4o"],
        api_key="sk-1",
    )
    base.update(kw)
    return ModelProfileCreate(**base)


# ----------------- 测试 -----------------


class TestNormalizeModels:
    def test_trim_dedupe_keep_order(self):
        assert normalize_models([" b ", "a", "b", "", "a"]) == ["b", "a"]


class TestCreateProfile:
    @pytest.mark.asyncio
    async def test_first_becomes_default_and_hides_api_key(self, db):
        fake, captured = db
        resp = await svc.create_profile(fake, _make())
        assert resp.is_default is True
        assert resp.models == ["gpt-4o"]
        assert resp.secret_kind == "keychain"
        assert resp.secret_ref == f"profile/{resp.id}"
        assert not hasattr(resp, "api_key")
        # 密钥写入了 secret store（未进响应）
        assert captured["secrets"][f"profile/{resp.id}"] == "sk-1"

    @pytest.mark.asyncio
    async def test_second_not_default(self, db):
        fake, _ = db
        await svc.create_profile(fake, _make(name="一"))
        second = await svc.create_profile(fake, _make(name="二", models=["gpt-4o-mini"]))
        assert second.is_default is False
        rows = await svc.list_profile_rows(fake)
        assert rows[0].is_default is True and rows[0].name == "一"

    @pytest.mark.asyncio
    async def test_explicit_default_demotes_old(self, db):
        fake, _ = db
        await svc.create_profile(fake, _make(name="一"))
        second = await svc.create_profile(fake, _make(name="二", is_default=True))
        assert second.is_default is True
        rows = await svc.list_profile_rows(fake)
        assert sum(1 for r in rows if r.is_default) == 1
        assert rows[0].name == "二"

    @pytest.mark.asyncio
    async def test_missing_models_rejected(self, db):
        fake, _ = db
        with pytest.raises(ModelProfileInvalidInputError):
            await svc.create_profile(fake, _make(models=[]))

    @pytest.mark.asyncio
    async def test_keychain_requires_api_key(self, db):
        fake, _ = db
        with pytest.raises(ModelProfileInvalidInputError):
            await svc.create_profile(fake, _make(api_key=""))

    @pytest.mark.asyncio
    async def test_environment_rejects_api_key(self, db):
        fake, _ = db
        with pytest.raises(ModelProfileInvalidInputError):
            await svc.create_profile(
                fake,
                _make(
                    secret_kind="environment",
                    secret_ref="OPENAI_KEY",
                    api_key="should-be-empty",
                ),
            )

    @pytest.mark.asyncio
    async def test_environment_invalid_name(self, db):
        fake, _ = db
        with pytest.raises(ModelProfileInvalidInputError):
            await svc.create_profile(
                fake, _make(secret_kind="environment", secret_ref="9bad")
            )


class TestUpdateProfile:
    @pytest.mark.asyncio
    async def test_update_name_only_keeps_secret(self, db):
        fake, captured = db
        created = await svc.create_profile(fake, _make(name="一"))
        updated = await svc.update_profile(
            fake, created.id, ModelProfileUpdate(name="改名")
        )
        assert updated.name == "改名"
        assert captured["secrets"][f"profile/{created.id}"] == "sk-1"

    @pytest.mark.asyncio
    async def test_update_api_key_rewrites_secret(self, db):
        fake, captured = db
        created = await svc.create_profile(fake, _make())
        await svc.update_profile(
            fake, created.id, ModelProfileUpdate(api_key="sk-new")
        )
        assert captured["secrets"][f"profile/{created.id}"] == "sk-new"

    @pytest.mark.asyncio
    async def test_update_not_found(self, db):
        fake, _ = db
        with pytest.raises(ModelProfileNotFoundError):
            await svc.update_profile(
                fake, "nonexistent", ModelProfileUpdate(name="x")
            )


class TestDeleteAndDefault:
    @pytest.mark.asyncio
    async def test_delete_default_with_others_conflicts(self, db):
        fake, _ = db
        first = await svc.create_profile(fake, _make(name="一"))
        await svc.create_profile(fake, _make(name="二"))
        with pytest.raises(ModelProfileDefaultConflictError):
            await svc.delete_profile(fake, first.id)

    @pytest.mark.asyncio
    async def test_delete_last_default_allowed_and_resets_runtime(self, db):
        fake, captured = db
        created = await svc.create_profile(fake, _make(name="唯一"))
        await svc.sync_runtime_from_db(fake)
        assert captured["runtime"] is not None
        await svc.delete_profile(fake, created.id)
        await svc.sync_runtime_from_db(fake)
        assert captured["runtime"] is None
        assert fake.rows == {}

    @pytest.mark.asyncio
    async def test_set_default_demotes_old(self, db):
        fake, _ = db
        await svc.create_profile(fake, _make(name="一"))
        second = await svc.create_profile(fake, _make(name="二"))
        resp = await svc.set_default_profile(fake, second.id)
        assert resp.is_default is True
        rows = await svc.list_profile_rows(fake)
        assert sum(1 for r in rows if r.is_default) == 1


class TestSyncRuntime:
    @pytest.mark.asyncio
    async def test_runtime_uses_openai_and_first_model(self, db):
        fake, captured = db
        await svc.create_profile(
            fake, _make(name="一", models=["gpt-4o-mini", "gpt-4o"])
        )
        await svc.sync_runtime_from_db(fake)
        rt = captured["runtime"]
        assert rt is not None
        assert rt.provider_type == "openai"
        assert rt.model_name == "gpt-4o-mini"  # 第一个
        assert rt.api_key == "sk-1"


class TestListRemoteModels:
    @pytest.mark.asyncio
    async def test_empty_base_url_rejected(self, db):
        fake, _ = db
        with pytest.raises(ModelProfileInvalidInputError):
            await svc.list_remote_models(
                fake, ModelProfileListModelsRequest(base_url="", api_key="k")
            )

    @pytest.mark.asyncio
    async def test_parses_data_ids_dedupe_sorted(self, db, monkeypatch):
        fake, _ = db

        class _Resp:
            def raise_for_status(self):
                return None

            def json(self):
                return {
                    "data": [{"id": "b"}, {"id": "a"}, {"id": "b"}],
                    "object": "list",
                }

        class _Client:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def get(self, url, headers=None):
                assert url.endswith("/models")
                assert headers["Authorization"] == "Bearer k"
                return _Resp()

        monkeypatch.setattr(svc.httpx, "AsyncClient", _Client)
        models = await svc.list_remote_models(
            fake,
            ModelProfileListModelsRequest(
                base_url="https://api.openai.com/v1", api_key="k"
            ),
        )
        assert models == ["a", "b"]

    @pytest.mark.asyncio
    async def test_http_error_raises_unavailable(self, db, monkeypatch):
        fake, _ = db

        class _Client:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def get(self, *a, **k):
                import httpx

                raise httpx.ConnectError("boom")

        monkeypatch.setattr(svc.httpx, "AsyncClient", _Client)
        with pytest.raises(ModelListUnavailableError):
            await svc.list_remote_models(
                fake,
                ModelProfileListModelsRequest(
                    base_url="https://api.openai.com/v1", api_key="k"
                ),
            )


# 占位导入，避免未使用告警（ModelProfile 供未来扩展断言使用）。
_ = ModelProfile
