/* eslint-disable max-lines -- SettingsPage 含大量内置服务商预设与两步表单逻辑，超 500 行；拆分预设表与表单子组件见后续任务 */
import { useEffect, useRef, useState } from 'react';
import { embeddingProfilesApi, modelProfilesApi, rerankProfilesApi } from '../services/api';
import type { ModelProfile, ModelProfileUpdate } from '../types';

// 模型配置：服务商卡片选择 → 表单填写接入方式 / Base URL / API Key → 填单个模型
// （聚焦可拉取远程模型列表作为建议）。每条配置只保存一个模型。

interface ProfileForm {
  provider: string;
  variant?: string;
  base_url: string;
  model: string;
  api_key: string;
}

interface ProviderVariant {
  key: string;
  label: string;
  baseUrl: string;
  supportsModelList?: boolean;
}

interface ProviderPreset {
  key: string;
  label: string;
  initial: string;
  variants: ProviderVariant[];
  supportsModelList?: boolean;
}

const customProviderKey = 'custom';

const customProvider: ProviderPreset = {
  key: customProviderKey,
  label: '自定义模型',
  initial: '自',
  variants: [],
};

// 内置服务商：所有变体均取各官网明确标注的 OpenAI 兼容协议（Chat Completions）
// 地址；按量计费与 Coding Plan 的地址和 API Key 通常不互通，因此分开列出。
const providerPresets: ProviderPreset[] = [
  { key: 'deepseek', label: 'DeepSeek', initial: 'D', variants: [{ key: 'standard', label: '按量计费', baseUrl: 'https://api.deepseek.com' }] },
  { key: 'volcengine', label: '火山引擎', initial: '火', variants: [{ key: 'standard', label: '按量计费', baseUrl: 'https://ark.cn-beijing.volces.com/api/v3' }, { key: 'coding', label: 'Coding Plan', baseUrl: 'https://ark.cn-beijing.volces.com/api/coding/v3' }] },
  { key: 'minimax-cn', label: 'MiniMax 国内', initial: 'M', variants: [{ key: 'standard', label: '按量计费', baseUrl: 'https://api.minimax.cn/v1' }, { key: 'coding', label: 'Coding Plan', baseUrl: 'https://api.minimaxi.com/v1' }] },
  { key: 'minimax-global', label: 'MiniMax 海外', initial: 'M', variants: [{ key: 'standard', label: '按量计费', baseUrl: 'https://api.minimax.io/v1' }] },
  { key: 'bigmodel', label: '智谱 BigModel', initial: '智', variants: [{ key: 'standard', label: '按量计费', baseUrl: 'https://open.bigmodel.cn/api/paas/v4' }, { key: 'coding', label: 'Coding Plan', baseUrl: 'https://open.bigmodel.cn/api/coding/paas/v4' }] },
  { key: 'aliyun', label: '阿里云', initial: '阿', variants: [{ key: 'standard', label: '按量计费', baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1' }, { key: 'coding', label: 'Coding Plan', baseUrl: 'https://coding.dashscope.aliyuncs.com/v1' }] },
  { key: 'xiaomi', label: 'Xiaomi MiMo', initial: 'M', variants: [{ key: 'standard', label: '按量计费', baseUrl: 'https://api.xiaomimimo.com/v1' }, { key: 'coding', label: 'Coding Plan', baseUrl: 'https://token-plan-cn.xiaomimimo.com/v1' }] },
  { key: 'siliconflow', label: '硅基流动', initial: '硅', variants: [{ key: 'standard', label: '按量计费', baseUrl: 'https://api.siliconflow.cn/v1' }] },
  { key: 'zai', label: 'Z.ai', initial: 'Z', variants: [{ key: 'standard', label: '按量计费', baseUrl: 'https://api.z.ai/api/paas/v4' }, { key: 'coding', label: 'Coding Plan', baseUrl: 'https://api.z.ai/api/coding/paas/v4' }] },
  { key: 'openrouter', label: 'OpenRouter', initial: 'O', variants: [{ key: 'standard', label: '按量计费', baseUrl: 'https://openrouter.ai/api/v1' }] },
  { key: 'kimi-cn', label: 'Kimi 国内', initial: 'K', variants: [{ key: 'standard', label: '按量计费', baseUrl: 'https://api.moonshot.cn/v1' }, { key: 'coding', label: 'Coding Plan', baseUrl: 'https://api.kimi.com/coding/v1' }] },
  { key: 'kimi-global', label: 'Kimi 海外', initial: 'K', variants: [{ key: 'standard', label: '按量计费', baseUrl: 'https://api.moonshot.ai/v1' }, { key: 'coding', label: 'Coding Plan', baseUrl: 'https://api.kimi.ai/coding/v1' }] },
  { key: 'byteplus', label: 'BytePlus', initial: 'B', variants: [{ key: 'standard', label: '按量计费', baseUrl: 'https://ark.ap-southeast.bytepluses.com/api/v3' }, { key: 'coding', label: 'Coding Plan', baseUrl: 'https://ark.ap-southeast.bytepluses.com/api/coding/v3' }] },
  { key: 'tencent', label: '腾讯云', initial: '腾', variants: [{ key: 'standard', label: '按量计费', baseUrl: 'https://api.hunyuan.cloud.tencent.com/v1' }, { key: 'coding', label: 'Coding Plan', baseUrl: 'https://api.lkeap.cloud.tencent.com/coding/v3' }] },
  { key: 'moark', label: '模力方舟', initial: '模', variants: [{ key: 'standard', label: '按量计费', baseUrl: 'https://api.moark.com/v1' }] },
  { key: 'ppio', label: 'PPIO', initial: 'P', variants: [{ key: 'standard', label: '按量计费', baseUrl: 'https://api.ppio.com/openai' }] },
  { key: 'tokenpony', label: '小马算力', initial: '小', variants: [{ key: 'standard', label: '按量计费', baseUrl: 'https://api.tokenpony.cn/v1' }] },
];

type SettingsKind = 'llm' | 'embedding' | 'rerank';

// 仅列入现行官方文档已确认支持文本 Embedding 的服务商与接入方式。
function makeEmbeddingPreset(
  key: string,
  allowedVariants: string[],
  fetchableVariants: string[] = [],
  baseUrl?: string,
): ProviderPreset {
  const preset = providerPresets.find((item) => item.key === key)!;
  return {
    ...preset,
    supportsModelList: false,
    variants: preset.variants
      .filter((variant) => allowedVariants.includes(variant.key))
      .map((variant) => ({
        ...variant,
        baseUrl: baseUrl ?? variant.baseUrl,
        supportsModelList: fetchableVariants.includes(variant.key),
      })),
  };
}

const embeddingProviderPresets: ProviderPreset[] = [
  makeEmbeddingPreset('volcengine', ['standard', 'coding'], ['standard']),
  makeEmbeddingPreset('bigmodel', ['standard']),
  makeEmbeddingPreset('aliyun', ['standard'], ['standard']),
  makeEmbeddingPreset('siliconflow', ['standard'], ['standard']),
  makeEmbeddingPreset('openrouter', ['standard'], ['standard']),
  makeEmbeddingPreset('byteplus', ['standard', 'coding'], ['standard']),
  makeEmbeddingPreset('tencent', ['standard']),
  makeEmbeddingPreset('moark', ['standard'], ['standard']),
  makeEmbeddingPreset('ppio', ['standard'], [], 'https://api.ppio.com/openai/v1'),
];

// 重排仅保留官方明确支持文本 Rerank 的按量接入，复用品牌信息但使用独立端点。
function makeRerankPreset(key: string, baseUrl?: string): ProviderPreset {
  const preset = providerPresets.find((item) => item.key === key)!;
  const standard = preset.variants.find((variant) => variant.key === 'standard')!;
  return {
    ...preset,
    supportsModelList: true,
    variants: [
      {
        ...standard,
        baseUrl: baseUrl ?? standard.baseUrl,
        supportsModelList: true,
      },
    ],
  };
}

function makeDedicatedRerankPreset(
  key: string,
  label: string,
  initial: string,
  baseUrl: string,
): ProviderPreset {
  return {
    key,
    label,
    initial,
    supportsModelList: true,
    variants: [
      { key: 'standard', label: '按量计费', baseUrl, supportsModelList: true },
    ],
  };
}

const rerankProviderPresets: ProviderPreset[] = [
  makeRerankPreset('bigmodel'),
  makeRerankPreset('aliyun', 'https://dashscope.aliyuncs.com/compatible-api/v1'),
  makeRerankPreset('siliconflow'),
  makeRerankPreset('openrouter'),
  makeRerankPreset('ppio', 'https://api.ppio.com/openai/v1'),
  makeRerankPreset('moark', 'https://ai.gitee.com/v1'),
  makeDedicatedRerankPreset('cohere', 'Cohere', 'C', 'https://api.cohere.com/v2'),
  makeDedicatedRerankPreset('jina', 'Jina AI', 'J', 'https://api.jina.ai/v1'),
  makeDedicatedRerankPreset('voyage', 'Voyage AI', 'V', 'https://api.voyageai.com/v1'),
];

function findProvider(
  key: string | undefined,
  presets: ProviderPreset[] = providerPresets,
): ProviderPreset | undefined {
  if (!key) return undefined;
  if (key === customProviderKey) return customProvider;
  return presets.find((item) => item.key === key);
}

function findVariant(provider?: ProviderPreset, key?: string): ProviderVariant | undefined {
  if (!provider || provider.variants.length === 0) return undefined;
  return provider.variants.find((item) => item.key === key) ?? provider.variants[0];
}

function buildProfileName(provider: ProviderPreset, variant?: ProviderVariant): string {
  if (provider.variants.length > 1 && variant) {
    return `${provider.label} · ${variant.label}`;
  }
  return provider.label;
}

// 内置服务商用「品牌 · 接入方式」，自定义用 Base URL 主机名。
function resolveProfileName(provider?: ProviderPreset, variant?: ProviderVariant, baseURL = ''): string {
  if (provider && provider.key !== customProviderKey) {
    return buildProfileName(provider, variant);
  }
  try {
    const host = new URL(baseURL.trim()).host;
    return host ? `自定义 · ${host}` : '自定义模型';
  } catch {
    return '自定义模型';
  }
}

function uniqueProfileName(base: string, existing: string[]): string {
  if (!existing.includes(base)) return base;
  let index = 2;
  while (existing.includes(`${base} ${index}`)) index += 1;
  return `${base} ${index}`;
}

function normalizeBaseURL(value: string): string {
  return value.trim().replace(/\/+$/, '');
}

// 编辑时按 Base URL 反查内置服务商，回填品牌与接入方式。
function matchProvider(
  baseURL: string,
  presets: ProviderPreset[] = providerPresets,
): { provider?: ProviderPreset; variant?: ProviderVariant } {
  const target = normalizeBaseURL(baseURL);
  for (const provider of presets) {
    for (const variant of provider.variants) {
      if (normalizeBaseURL(variant.baseUrl) === target) {
        return { provider, variant };
      }
    }
  }
  return {};
}

function errMessage(err: unknown, fallback: string): string {
  if (err && typeof err === 'object' && 'response' in err) {
    const resp = (err as { response?: { data?: { detail?: string } } }).response;
    if (resp?.data?.detail) return resp.data.detail;
  }
  if (err instanceof Error) return err.message;
  return fallback;
}

const emptyForm: ProfileForm = {
  provider: customProviderKey,
  variant: undefined,
  base_url: '',
  model: '',
  api_key: '',
};

/** 拉取模型列表前的静默跳过条件。 */
function shouldSkipModelFetch(
  form: ProfileForm,
  editing: ModelProfile | null,
  requiresApiKey = true,
): boolean {
  return !form.base_url || (requiresApiKey && !editing && !form.api_key);
}

/** 用请求参数生成缓存键，避免重复拉取同一端点的模型列表。 */
function buildModelRequestKey(form: ProfileForm, editing: ModelProfile | null): string {
  return [form.base_url, form.api_key ?? '', editing?.id ?? ''].join('|');
}

/** 按原顺序校验保存表单，并返回第一条错误。 */
function validateProfileForm(
  form: ProfileForm,
  editing: ModelProfile | null,
  model: string
): string | null {
  if (!form.base_url.trim()) return 'Base URL 不能为空';
  if (!model) return '请先填写模型';
  if (!editing && !form.api_key.trim()) return 'API Key 不能为空';
  return null;
}

interface SettingsPageProps {
  kind?: SettingsKind;
}

/** 模型 / 词嵌入配置页：服务商选择 → 表单填写 → 保存，新建与编辑共用。 */
// 聚合页面：服务商预设 + 两步表单 + 表格操作集中于此，拆分见后续任务
// eslint-disable-next-line max-lines-per-function, complexity
export default function SettingsPage({ kind = 'llm' }: SettingsPageProps) {
  const isEmbedding = kind === 'embedding';
  const isRerank = kind === 'rerank';
  const supportsDefaultSelection = isEmbedding || isRerank;
  const resourceName = isEmbedding ? '词嵌入配置' : isRerank ? '重排配置' : '模型配置';
  const modelNoun = isEmbedding ? '向量模型' : isRerank ? '重排模型' : '模型';
  const activeProviderPresets = isEmbedding
    ? embeddingProviderPresets
    : isRerank
      ? rerankProviderPresets
      : providerPresets;
  const profileApi = isEmbedding
    ? embeddingProfilesApi
    : isRerank
      ? rerankProfilesApi
      : modelProfilesApi;
  const [profiles, setProfiles] = useState<ModelProfile[]>([]);
  const [loading, setLoading] = useState(true);
  const [modalOpen, setModalOpen] = useState(false);
  const [step, setStep] = useState<'provider' | 'form'>('provider');
  const [editing, setEditing] = useState<ModelProfile | null>(null);
  const [form, setForm] = useState<ProfileForm>(emptyForm);
  const [fetchedModels, setFetchedModels] = useState<string[]>([]);
  // 新建时是否设为默认：默认勾选，保存后直接生效。
  const [setAsDefault, setSetAsDefault] = useState(true);
  const [showModelDropdown, setShowModelDropdown] = useState(false);
  const [fetching, setFetching] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const fetchedKey = useRef('');

  const provider = findProvider(form.provider, activeProviderPresets);
  const selectedVariant = findVariant(provider, form.variant);
  const isCustom = form.provider === customProviderKey;
  const needsVariant = (provider?.variants.length ?? 0) > 1;
  const canFetchModels =
    kind === 'llm' || Boolean(selectedVariant?.supportsModelList ?? provider?.supportsModelList);

  const loadProfiles = async () => {
    try {
      const data = await profileApi.list();
      setProfiles(data);
    } catch (err) {
      setError(errMessage(err, `加载${resourceName}失败`));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    setLoading(true);
    loadProfiles();
  // loadProfiles 每次渲染重建，加入依赖会导致每次渲染重复请求；仅在 kind 变化时重新加载
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [kind]);

  const openCreate = () => {
    setEditing(null);
    setForm({ ...emptyForm });
    setFetchedModels([]);
    setError(null);
    setSetAsDefault(true);
    fetchedKey.current = '';
    setStep('provider');
    setModalOpen(true);
  };

  const openEdit = (profile: ModelProfile) => {
    const matched = matchProvider(profile.base_url, activeProviderPresets);
    setEditing(profile);
    setFetchedModels([]);
    setError(null);
    fetchedKey.current = '';
    setForm({
      provider: matched.provider?.key ?? customProviderKey,
      variant: matched.variant?.key,
      base_url: profile.base_url,
      model: profile.model,
      api_key: '',
    });
    setStep('form');
    setModalOpen(true);
  };

  const closeModal = () => {
    setModalOpen(false);
    setEditing(null);
    setForm({ ...emptyForm });
    setFetchedModels([]);
    setError(null);
    fetchedKey.current = '';
  };

  const chooseProvider = (target: ProviderPreset) => {
    const nextVariant = target.variants[0];
    setForm((prev) => ({
      ...prev,
      provider: target.key,
      variant: nextVariant?.key,
      base_url: nextVariant?.baseUrl ?? '',
      model: '',
      api_key: '',
    }));
    setFetchedModels([]);
    setError(null);
    fetchedKey.current = '';
    setStep('form');
  };

  const chooseVariant = (key: string) => {
    if (!provider) return;
    const nextVariant = findVariant(provider, key);
    if (!nextVariant) return;
    setForm((prev) => ({ ...prev, variant: nextVariant.key, base_url: nextVariant.baseUrl, model: '' }));
    setFetchedModels([]);
    setError(null);
    fetchedKey.current = '';
  };

  // 向量与重排只获取对应类型的官方候选；不支持的自定义端点手工录入。
  const handleFetchModels = async () => {
    if (!canFetchModels) {
      setFetchedModels([]);
      setShowModelDropdown(false);
      return;
    }
    // 重排候选由后端按官方文档内置，展示列表不依赖用户先填写 API Key。
    if (shouldSkipModelFetch(form, editing, !isRerank)) return;
    const requestKey = buildModelRequestKey(form, editing);
    if (fetchedKey.current === requestKey) {
      setShowModelDropdown(true);
      return;
    }
    fetchedKey.current = requestKey;
    setError(null);
    setFetching(true);
    setShowModelDropdown(true);
    try {
      const result = await profileApi.listModels({
        base_url: form.base_url,
        api_key: form.api_key || undefined,
        profile_id: editing?.id,
      });
      setFetchedModels(result.models);
      if (result.models.length === 0) {
        fetchedKey.current = '';
        setError(`该端点没有返回可用${modelNoun}，可直接在输入框中填写模型 ID`);
        return;
      }
    } catch (err) {
      fetchedKey.current = '';
      setError(`${errMessage(err, `获取${modelNoun}列表失败`)}，可直接在输入框中填写模型 ID`);
    } finally {
      setFetching(false);
    }
  };

  // 点击下拉建议：直接覆盖输入框的单模型值并收起下拉。
  const chooseModel = (value: string) => {
    setForm((prev) => ({ ...prev, model: value }));
    setShowModelDropdown(false);
  };

  const handleSave = async () => {
    setError(null);
    const model = form.model.trim();
    const validationError = validateProfileForm(form, editing, model);
    if (validationError) {
      setError(validationError);
      return;
    }
    const currentProvider = findProvider(form.provider, activeProviderPresets);
    const currentVariant = findVariant(currentProvider, form.variant);
    const baseName = resolveProfileName(currentProvider, currentVariant, form.base_url);
    const existingNames = profiles.filter((p) => p.id !== editing?.id).map((p) => p.name);
    setSaving(true);
    try {
      if (editing) {
        const original = matchProvider(editing.base_url, activeProviderPresets);
        const originalName = resolveProfileName(
          original.provider,
          original.variant,
          editing.base_url
        );
        const name =
          editing.name === originalName
            ? uniqueProfileName(baseName, existingNames)
            : editing.name;
        // 编辑只提交变化过的字段（后端只对变化项做校验与探测）。
        const payload: ModelProfileUpdate = {};
        if (form.base_url !== editing.base_url) payload.base_url = form.base_url;
        if (model !== editing.model) payload.model = model;
        if (form.api_key.trim()) payload.api_key = form.api_key.trim();
        if (name !== editing.name) payload.name = name;
        await profileApi.update(editing.id, payload);
      } else {
        await profileApi.create({
          name: uniqueProfileName(baseName, existingNames),
          base_url: form.base_url,
          model,
          secret_kind: 'keychain',
          secret_ref: '',
          api_key: form.api_key,
          is_default: supportsDefaultSelection ? setAsDefault : profiles.length === 0,
        });
      }
      closeModal();
      await loadProfiles();
    } catch (err) {
      setError(errMessage(err, `保存${resourceName}失败`));
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async (profile: ModelProfile) => {
    if (!window.confirm(`确定删除${resourceName}「${profile.name}」？`)) return;
    try {
      await profileApi.remove(profile.id);
      await loadProfiles();
    } catch (err) {
      setError(errMessage(err, `删除${resourceName}失败`));
    }
  };

  const handleSetDefault = async (profile: ModelProfile) => {
    try {
      await profileApi.setDefault(profile.id);
      await loadProfiles();
    } catch (err) {
      setError(errMessage(err, '设置默认失败'));
    }
  };

  const modalTitle = editing
    ? `编辑${resourceName}`
    : step === 'provider'
      ? `添加${modelNoun}`
      : `添加${modelNoun} · ${provider?.label ?? '自定义模型'}`;

  // 下拉候选项 = 拉取到的远程模型，去掉输入框当前填写的同款模型。
  const dropdownOptions = fetchedModels.filter((m) => m !== form.model.trim());

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h2 className="text-lg font-semibold text-slate-800">
          {isEmbedding ? '词嵌入设置' : isRerank ? '重排模型设置' : '模型设置'}
        </h2>
        <button
          type="button"
          onClick={openCreate}
          data-testid="new-profile-button"
          className="rounded-md bg-blue-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-blue-700"
        >
          新建{resourceName}
        </button>
      </div>

      {error && (
        <div className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">{error}</div>
      )}

      {loading ? (
        <div className="text-sm text-slate-500">加载中…</div>
      ) : profiles.length === 0 ? (
        <div className="rounded-md border border-dashed border-slate-300 px-4 py-8 text-center text-sm text-slate-500">
          暂无{resourceName}，点击右上角「新建{resourceName}」开始。
        </div>
      ) : (
        <div className="overflow-hidden rounded-md border border-slate-200">
          <table className="w-full text-left text-sm">
            <thead className="bg-slate-50 text-slate-600">
              <tr>
                <th className="px-3 py-2 font-medium">名称</th>
                <th className="px-3 py-2 font-medium">Base URL</th>
                <th className="px-3 py-2 font-medium">模型</th>
                <th className="px-3 py-2 font-medium">默认</th>
                <th className="px-3 py-2 text-right font-medium">操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {profiles.map((profile) => (
                <tr key={profile.id} data-testid="profile-row" className="hover:bg-slate-50">
                  <td className="px-3 py-2 text-slate-800">{profile.name}</td>
                  <td className="px-3 py-2 font-mono text-xs text-slate-500">{profile.base_url}</td>
                  <td className="px-3 py-2">
                    <span className="rounded bg-slate-100 px-1.5 py-0.5 text-xs text-slate-600">{profile.model}</span>
                  </td>
                  <td className="px-3 py-2">
                    {profile.is_default ? (
                      <span className="rounded bg-blue-100 px-1.5 py-0.5 text-xs text-blue-700">默认</span>
                    ) : (
                      <button
                        type="button"
                        onClick={() => handleSetDefault(profile)}
                        className="text-xs text-blue-600 hover:underline"
                      >
                        设默认
                      </button>
                    )}
                  </td>
                  <td className="px-3 py-2 text-right">
                    <div className="model-profile-actions inline-flex gap-3">
                      <button type="button" onClick={() => openEdit(profile)} className="text-xs text-slate-600 hover:text-blue-600">编辑</button>
                      <button type="button" onClick={() => handleDelete(profile)} className="text-xs text-slate-600 hover:text-red-600">删除</button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {modalOpen && (
        <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/40 p-4" onClick={closeModal}>
          <div
            className="mt-16 w-full rounded-lg bg-white shadow-xl"
            style={{ maxWidth: step === 'provider' ? 660 : 520 }}
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between border-b border-slate-200 px-4 py-3">
              <h3 className="text-base font-semibold text-slate-800">{modalTitle}</h3>
              <button type="button" onClick={closeModal} className="text-slate-400 hover:text-slate-600">✕</button>
            </div>
            <div className="px-4 py-4">
              {error && (
                <div className="mb-3 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">{error}</div>
              )}

              {step === 'provider' ? (
                <div className="provider-picker">
                  <div className="provider-grid">
                    <ProviderCard
                      preset={customProvider}
                      subtitle={`手动填写 Base URL 与${modelNoun}`}
                      onClick={() => chooseProvider(customProvider)}
                    />
                    {activeProviderPresets.map((preset) => (
                      <ProviderCard
                        key={preset.key}
                        preset={preset}
                        subtitle={preset.variants.length > 1 ? preset.variants.map((v) => v.label).join(' / ') : undefined}
                        onClick={() => chooseProvider(preset)}
                      />
                    ))}
                  </div>
                </div>
              ) : (
                <div className="space-y-4">
                  {needsVariant && (
                    <div>
                      <label className="mb-1 block text-sm font-medium text-slate-700">接入方式</label>
                      <select
                        value={form.variant ?? ''}
                        onChange={(e) => chooseVariant(e.target.value)}
                        className="w-full rounded-md border border-slate-300 px-2 py-1.5 text-sm"
                      >
                        {provider?.variants.map((v) => (
                          <option key={v.key} value={v.key}>{v.label}</option>
                        ))}
                      </select>
                      <p className="mt-1 text-xs text-slate-400">按量计费与 Coding Plan 使用不同的 Base URL 和 API Key</p>
                    </div>
                  )}

                  {isCustom && (
                    <div>
                      <label className="mb-1 block text-sm font-medium text-slate-700">Base URL</label>
                      <input
                        type="text"
                        value={form.base_url}
                        onChange={(e) => setForm({ ...form, base_url: e.target.value })}
                        placeholder="https://api.example.com/v1"
                        data-testid="base-url-input"
                        className="w-full rounded-md border border-slate-300 px-2 py-1.5 font-mono text-sm"
                      />
                      <p className="mt-1 text-xs text-slate-400">
                        {isRerank
                          ? '填写远程文本重排接口地址'
                          : `填写兼容 OpenAI 的${isEmbedding ? '词嵌入' : ''}接口地址`}
                      </p>
                    </div>
                  )}

                  <div>
                    <label className="mb-1 block text-sm font-medium text-slate-700">API Key</label>
                    <input
                      type="password"
                      value={form.api_key}
                      onChange={(e) => setForm({ ...form, api_key: e.target.value })}
                      placeholder="sk-..."
                      data-testid="api-key-input"
                      className="w-full rounded-md border border-slate-300 px-2 py-1.5 font-mono text-sm"
                    />
                    <p className="mt-1 text-xs text-slate-400">
                      {editing ? '留空则保留原密钥' : '只写入本机钥匙串，不会回显'}
                    </p>
                  </div>

                  <div>
                    <label className="mb-1 block text-sm font-medium text-slate-700">{modelNoun}</label>
                    <div className="relative">
                      <div className="flex flex-wrap items-center gap-1 rounded-md border border-slate-300 px-2 py-1.5">
                        <input
                          type="text"
                          value={form.model}
                          onChange={(e) => setForm((prev) => ({ ...prev, model: e.target.value }))}
                          onFocus={handleFetchModels}
                          onBlur={() => setTimeout(() => setShowModelDropdown(false), 150)}
                          placeholder={
                            canFetchModels
                              ? `聚焦以拉取${modelNoun}列表并选择，或直接输入模型 ID`
                              : `输入${modelNoun} ID`
                          }
                          data-testid="models-input"
                          className="min-w-[12rem] flex-1 border-none px-1 py-0.5 text-sm outline-none"
                        />
                      </div>
                      {showModelDropdown && (
                        <div className="absolute z-10 mt-1 max-h-56 w-full overflow-auto rounded-md border border-slate-200 bg-white shadow-md">
                          {fetching ? (
                            <div className="px-3 py-2 text-xs text-slate-500">拉取中…</div>
                          ) : dropdownOptions.length === 0 ? (
                            <div className="px-3 py-2 text-xs text-slate-500">无更多模型</div>
                          ) : (
                            dropdownOptions.map((m) => (
                              <button
                                key={m}
                                type="button"
                                onMouseDown={(e) => { e.preventDefault(); chooseModel(m); }}
                                className="block w-full px-3 py-1.5 text-left text-sm text-slate-700 hover:bg-slate-50"
                              >
                                {m}
                              </button>
                            ))
                          )}
                        </div>
                      )}
                    </div>
                    <p className="mt-1 text-xs text-slate-400">
                      {canFetchModels
                        ? `聚焦可自动获取云端${modelNoun}列表并选择；端点不支持模型列表时，可直接输入模型 ID`
                        : `该服务商未提供可用的${modelNoun}列表接口，请直接输入模型 ID`}
                    </p>
                  </div>
                </div>
              )}
            </div>
            {step === 'form' && (
              <div className="flex items-center justify-between border-t border-slate-200 px-4 py-3">
                <div className="flex items-center gap-3">
                  {!editing && supportsDefaultSelection && (
                    <label className="flex items-center gap-1.5 text-sm text-slate-600">
                      <input
                        type="checkbox"
                        checked={setAsDefault}
                        onChange={(e) => setSetAsDefault(e.target.checked)}
                        data-testid="set-default-checkbox"
                        className="h-4 w-4 rounded border-slate-300"
                      />
                      设为默认
                    </label>
                  )}
                  {!editing && (
                    <button type="button" onClick={() => setStep('provider')} className="rounded-md border border-slate-300 px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50">上一步</button>
                  )}
                </div>
                <div className="flex gap-2">
                  <button type="button" onClick={closeModal} className="rounded-md border border-slate-300 px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50">取消</button>
                  <button
                    type="button"
                    onClick={handleSave}
                    disabled={saving}
                    data-testid="save-profile-button"
                    className="rounded-md bg-blue-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50"
                  >
                    {saving ? (isEmbedding || isRerank ? '校验并保存中…' : '保存中…') : '保存'}
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function ProviderCard({
  preset,
  subtitle,
  onClick,
}: {
  preset: ProviderPreset;
  subtitle?: string;
  onClick: () => void;
}) {
  return (
    <button type="button" onClick={onClick} data-testid="provider-card" data-provider-key={preset.key} className="provider-card group">
      <div className="flex items-center gap-2">
        <span className="provider-avatar">{preset.initial}</span>
        <div className="provider-card-text">
          <strong className="block text-sm font-medium text-slate-700 group-hover:text-blue-700">{preset.label}</strong>
          {subtitle && <small className="block text-[11px] text-slate-400">{subtitle}</small>}
        </div>
      </div>
      {preset.variants.length > 1 && <span className="provider-chevron">›</span>}
    </button>
  );
}
