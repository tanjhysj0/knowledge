# 模型管理对齐 Euler（Model Profiles）实现计划

## 仓库调研结论

### 参考实现 `../Euler`（Go + React/antd，桌面端）
- **数据结构** `internal/persistence/models.go` 的 `ModelProfile`：
  - `id`(uuid) / `name` / `base_url` / `models`(jsonb `[]string`) / `secret_kind` / `secret_ref` / `created_at` / `updated_at`。
  - **api_key 不在表内**：`secret_kind="keychain"` 时密钥存系统钥匙串，`secret_ref="profile/{id}"`；`secret_kind="environment"` 时 `secret_ref` 是环境变量名。
- **API** `internal/modelprofile/handler.go`（挂在认证组下）：
  - `GET /model-profiles` 列表（不含 api_key）
  - `POST /model-profiles` 新建 `{name, base_url, models, secret_kind, secret_ref, api_key}`
  - `POST /model-profiles/models` 拉取远程模型 `{base_url, api_key?, secret_kind?, secret_ref?, profile_id?}` → `{models:[]}`
  - `PUT /model-profiles/:id` 更新（api_key 留空=保留原密钥）
  - `DELETE /model-profiles/:id` 删除 → `{rebound_sessions}`（会话改绑到最早创建的剩余配置；仅剩一条拒绝删除）
- **拉取远程模型** `manage.go`：`GET {base_url}/models`，`Authorization: Bearer {key}`，解析 `data[].id` 去重排序。
- **所有内置 provider 均为 OpenAI 兼容 Chat Completions 协议**（不用 Anthropic 端点）。
- **默认语义**：无 `is_default`，默认=最早创建的配置；会话绑定 `model_profile_id + model`。
- **前端 UI** `web/src/features/settings/ModelProfiles.tsx`（antd）：
  - 标题「模型设置」+「新建模型配置」按钮 + Table（名称 / Base URL / 模型 Tags / 操作 编辑·删除）。
  - Modal 两步：① 服务商卡片网格（自定义 + 17 个内置品牌，每个含 1~2 个接入方式 variant 及固定 Base URL）→ ② 表单（接入方式 Select、仅自定义可填 Base URL、API Key 密码框、模型 `Select mode=tags` 聚焦自动拉取远程列表）。
  - 名称自动生成（按品牌+接入方式，重名加序号）；编辑时按 base_url 反查回填 provider/variant。

### 当前 `knowledge`（FastAPI + React/Tailwind，Web 端）
- 表 `llm_models`：`id` / `provider_type` / `base_url` / `model_name` / **api_key 明文** / `is_default` / 时间戳。`is_default` 由 partial unique index 保证唯一。
- 运行时：`services/runtime_config.py` 单例 `RuntimeModelConfig` 镜像「默认行」；`services/llm.py` 的 `OpenAIProvider`/`AnthropicProvider` 与 `is_llm_configured` 都读该单例；聊天始终用全局默认。
- 启动 `main.py` lifespan 调 `sync_runtime_model_from_db` 加载默认行；写路径（增/改/删/设默认）后 `_sync_runtime` 重新同步并 `reset_providers`。
- 前端 `SettingsPage.tsx`（plain Tailwind 表格+表单）挂在 `/settings` 与 `/admin/settings`；`services/api.ts` 的 `modelsApi` + `types/index.ts` 的 `LLMModel*`。
- 测试覆盖：后端 `tests/test_models.py`、`test_llm.py`、`test_llm_status.py`；前端 E2E `e2e/models.spec.ts`、`e2e/helpers/cleanup.ts`（modelsGuard 走 `/api/models`），`e2e/admin.spec.ts`/`llm-banner.spec.ts` 引用设置页文案。
- 建表方式：`core/database.py` 的 `init_db` 用 `Base.metadata.create_all` + 内联幂等迁移（`ALTER ... IF NOT EXISTS`、`DROP TABLE IF EXISTS`），无 Alembic。

### 已确认的用户决策
1. **UI**：用现有 Tailwind 1:1 复刻 Euler 的视觉与交互，**不引入 antd**。
2. **默认语义**：在 Euler 结构上**保留 `is_default` 列与「设默认」按钮**（与 Euler 原始结构有这一处偏差，用户要求保留）。
3. **范围**：**仅重构模型管理页**；聊天继续用全局默认模型，不做会话级模型切换。

## 文件与模块

### 后端
- `app/models/model_profile.py`（新）：`ModelProfile` SQLAlchemy 模型（uuid 主键、`name`、`base_url`、`models` JSONB、`secret_kind`、`secret_ref`、`is_default` + partial unique index、时间戳）。
- `app/models/model_secret.py`（新）：`ModelProfileSecret` 表（`secret_ref` PK、`value_enc`、`updated_at`），承载加密后的 api_key。
- `app/services/model_profile.py`（新，替代 `services/models.py` 的模型管理职责）：CRUD、设默认、拉取远程模型（统一 Bearer + `GET {base_url}/models`，去掉 anthropic 分支）、默认行加载到运行时单例、密钥加解密。
- `app/services/secret_store.py`（新）：`SecretStore` 抽象 + `EncryptedDbSecretStore` 实现（Fernet 加密，密钥来自 `MODEL_SECRET_KEY`）；`EnvironmentSecretStore` 读环境变量。
- `app/core/config.py`：新增 `model_secret_key` 设置（默认开发期固定值并告警，生产要求显式配置）。
- `app/models/schemas.py`：新增 `ModelProfile*` Pydantic schema（Create/Update/Response/ListModels 请求/响应），删除或保留旧 `LLMModel*`（移除避免误用）。
- `app/api/models.py`：重写为 `/api/model-profiles` 路由组（list/create/update/delete/models/default），写路径后同步运行时。
- `app/api/router.py`：挂载新路由（替换旧 models 路由）。
- `app/services/models.py`：删除（职责迁入 `model_profile.py`）；或保留为薄兼容层？→ 直接删除并更新所有引用。
- `app/services/llm.py`、`services/runtime_config.py`、`api/llm_status.py`：运行时单例来源改为「默认 model_profile」；`provider_type` 恒为 `openai`（Euler 全协议兼容），`model_name`=默认 profile 的 `models[0]`，`api_key` 从密钥存储解密。`AnthropicProvider` 类保留不动以免破坏 `test_llm.py`，但不再被选中。
- `app/core/database.py` `init_db`：① import 新模型注册 metadata；② 一次性迁移：若 `llm_models` 存在且 `model_profiles` 为空，把每行转成 profile + 加密 secret（保留 is_default），成功后 `DROP TABLE llm_models`（幂等）。
- `app/main.py`：启动加载改用新 service 的 `sync_runtime`。
- `backend/requirements.txt`：确认/新增 `cryptography`（Fernet 依赖）。

### 前端
- `frontend/src/types/index.ts`：用 `ModelProfile` / `ModelProfileCreate` / `ModelProfileUpdate` / `ListModelsRequest` / `ListModelsResponse` 替换 `LLMModel*`（`id` 为 string）。
- `frontend/src/services/api.ts`：`modelsApi` → `modelProfilesApi`，对接新端点。
- `frontend/src/pages/SettingsPage.tsx`：整体重写为 Euler 等价的 Tailwind 实现（provider presets 常量、matchProvider/resolveProfileName/uniqueProfileName、两步 Modal、表格、聚焦拉取、设默认、删除）。
- `frontend/src/index.css`：新增 `.provider-picker`、`.provider-card`、`.provider-grid`、`.provider-avatar`、`.provider-chevron`、`.model-profile-actions` 等样式。
- `frontend/src/pages/AdminLayout.tsx`：菜单项文案「LLM 设置」可保留（或改「模型设置」），不改路由。

### 测试
- `backend/tests/test_models.py`：重写为 model_profiles 新契约（CRUD、设默认唯一、拉取代理、密钥不回显、编辑留空保留密钥、默认行加载运行时）。
- `backend/tests/test_llm.py` / `test_llm_status.py`：仅在因运行时来源变化而失败时调整，目标保持通过。
- `frontend/e2e/models.spec.ts`：重写选择器与流程匹配新 UI（Modal 两步、provider 卡片、tags 多选）。
- `frontend/e2e/helpers/cleanup.ts`：modelsGuard 改用 `/api/model-profiles`。
- `frontend/e2e/admin.spec.ts`、`llm-banner.spec.ts`：检查是否引用旧设置页文案/选择器，按需微调。

## 实现步骤（依赖序）

1. **后端数据层**：新增 `model_profile` / `model_secret` 模型；`config.py` 加 `model_secret_key`；`requirements.txt` 加 `cryptography`（若缺）。
2. **密钥存储**：实现 `EncryptedDbSecretStore`（Fernet 加解密）与环境变量分支，单测加解密往返。
3. **服务层**：`model_profile.py` 实现 list/create/update/delete/set-default/list-models + `sync_runtime`（默认 profile → 运行时单例，models[0] 为 model_name）；错误类型对齐。
4. **API 层**：重写 `api/models.py` 为 `/api/model-profiles` 路由；`router.py` 换挂；删除 `services/models.py`。
5. **运行时集成**：改 `llm.py` / `runtime_config` 使用点（provider_type 固定 openai）；`main.py` 启动加载切新 service；`llm_status.py` 不变（读单例）。
6. **数据库迁移**：`init_db` 内联迁移 `llm_models → model_profiles + model_profile_secrets`，成功后删旧表；import 新模型。
7. **后端测试**：重写 `test_models.py`；跑 `make unit-test` 修绿。
8. **前端类型/API**：更新 `types/index.ts`、`services/api.ts`。
9. **前端 UI**：重写 `SettingsPage.tsx` + `index.css`，`npm run build`（tsc）类型通过。
10. **E2E**：重写 `models.spec.ts` + `cleanup.ts`，检查 `admin.spec.ts`/`llm-banner.spec.ts`；跑 `make e2e-test` 修绿。
11. **全量验证**：`make unit-test` + `make e2e-test` + 前端 build 全绿。

## 依赖与注意事项
- **协议统一**：Euler 全部 provider 走 OpenAI 兼容，故运行时 `provider_type` 恒 `openai`，`fetch_provider_models` 去掉 anthropic 的 `x-api-key` 分支。`AnthropicProvider` 类保留但不再可达，避免动 `test_llm.py`。
- **密钥不回显**：`ModelProfileResponse` 不含 api_key；列表/详情都不返回密钥，与 Euler 一致。
- **密钥加解密密钥**：`MODEL_SECRET_KEY`（Fernet key，base64 url-safe 32 字节）。开发未设置时用固定默认值并在启动日志告警；生产缺失时拒绝启动或告警（建议明确设置）。同一库的密钥须用同一 key 解密。
- **默认唯一**：复用现有 partial unique index（仅 `is_default=true` 参与唯一）+ 写时全表 `FOR UPDATE` 锁两步降级的模式，搬到新表。
- **幂等迁移**：迁移仅在 `model_profiles` 为空时执行；成功后删 `llm_models`；失败则保留旧表并日志告警，不阻断启动（运行时从新表读，空则未配置）。
- **不做会话级模型切换**：`conversations` 表不加 `model_profile_id`，聊天请求体不变。
- **E2E mock**：本项目 E2E 聊天走 `X-E2E-Test` mock LLM，不受模型配置影响；仅 `models.spec.ts` 直接测管理页。

## 验证
- `make unit-test`（后端 pytest，含重写后的 model_profiles 测试）全绿。
- `make e2e-test`（Playwright）全绿：注意沙箱需 `env -u CI` 以复用 `make start` 的 vite。
- 前端 `cd frontend && npm run build`（tsc 类型检查 + vite build）通过。
- 手动：`make start` 后访问 `/settings`，验证新建（自定义 + 内置 provider）、聚焦拉取、多选、设默认、编辑留空保密钥、删除；`/api/llm/status` 返回默认 profile 的配置状态。

## 风险与处理
- **`cryptography` 未安装/编译问题**：先检查 requirements 与环境；若本机已带（常为其它依赖传递引入）则无需新增，否则加依赖并在干净环境验证安装。
- **迁移丢失明文 api_key**：迁移在事务内完成 profile + secret 写入后才删旧表；失败保留旧表可重试。
- **`MODEL_SECRET_KEY` 变更导致历史密钥无法解密**：文档化并在启动日志告警默认 key；不做自动重加密。
- **E2E 选择器大面积变动**：重写 `models.spec.ts`，不追求复用旧选择器。
- **删除 `services/models.py` 波及引用**：先全局 grep 确认仅 api/router/main 引用，逐一更新。
