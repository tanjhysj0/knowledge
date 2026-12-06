/**
 * Shared cleanup utilities for E2E tests.
 * Provides fixtures to:
 * - Track documents uploaded during a test/spec and delete them on teardown
 * - Snapshot/restore model and embedding profile lists so provider/key changes don't leak between specs
 */
import { test as base, request as apiRequest, expect } from '@playwright/test';

export const BACKEND_BASE = process.env.E2E_BACKEND_URL || 'http://localhost:8000';

// #66 后续：preflight 无条件检查默认模型 api_key（chat.py 不再豁免 mock 请求），
// E2E 必须保证默认模型 key 恒非空。E2E 向 DB 提交的默认模型一律使用
// DeepSeek（OpenAI 兼容协议，项目统一模型）；api_key 优先取环境变量
// LLM_API_KEY（真实调用场景），缺失时回退占位 key——E2E 全程 mock，
// preflight 仅校验非空，不触发真实调用。
const E2E_DEFAULT_MODEL = {
  name: 'E2E 默认 · DeepSeek',
  baseUrl: 'https://api.deepseek.com',
  model: 'deepseek-chat',
  apiKey: process.env.LLM_API_KEY || 'e2e-test-key',
};

// preflight 未配置态测试专用：指向一个必然未设置的环境变量，使运行时
// resolve_secret 失败 → api_key 为空 → preflight 拒绝（对齐原「清空 key」语义）。
const E2E_UNCONFIGURED_SECRET_REF = 'E2E_UNCONFIGURED_LLM_KEY';

interface DocumentSummary {
  id: number;
  filename: string;
}

async function listDocuments(): Promise<DocumentSummary[]> {
  const ctx = await apiRequest.newContext({ baseURL: BACKEND_BASE });
  try {
    // #63：默认列表只返回 ready 小说，track 需全量视图才能找到刚上传
    // 仍处于 pending/processing 的文档。
    const res = await ctx.get('/api/documents?page=1&page_size=100&all_statuses=true');
    expect(res.ok()).toBeTruthy();
    const body = await res.json();
    return body.items || [];
  } finally {
    await ctx.dispose();
  }
}

async function deleteDocument(id: number): Promise<void> {
  const ctx = await apiRequest.newContext({ baseURL: BACKEND_BASE });
  try {
    await ctx.delete(`/api/documents/${id}`);
  } catch {
    /* ignore */
  } finally {
    await ctx.dispose();
  }
}

// 模型配置快照：列表 API 不回传密钥，恢复时统一用 E2E 默认 key 重建为
// keychain 配置（真实密钥不可恢复；environment 配置也降级为 keychain）。
interface ModelSummary {
  id: string;
  name: string;
  base_url: string;
  model: string;
  is_default: boolean;
  secret_kind: string;
}

/**
 * 确保存在一个带非空密钥、运行时已配置的默认配置。
 *
 * 列表响应不含密钥状态，无法像旧版那样靠 ``api_key_masked`` 判空；改由运行时
 * 状态 ``/api/llm/status`` 的 ``configured`` 标志判断。未配置时（如
 * ``clearDefaultApiKey`` 刚清空、或 DB 全新）清空残留并重建带 key 的默认。
 * 幂等；后端不可达时静默跳过。
 */
export async function ensureDefaultModelKey(): Promise<void> {
  const llm = E2E_DEFAULT_MODEL;
  const ctx = await apiRequest.newContext({ baseURL: BACKEND_BASE });
  try {
    const statusRes = await ctx.get('/api/llm/status').catch(() => null);
    let configured = true;
    if (statusRes && statusRes.ok()) {
      const status = (await statusRes.json().catch(() => ({}))) as {
        configured?: boolean;
      };
      configured = !!status.configured;
    }
    if (configured) return;

    // 未配置：清空残留（含指向未设置环境变量的默认配置），非默认先删。
    const listRes = await ctx.get('/api/model-profiles');
    if (listRes.ok()) {
      const current: ModelSummary[] = await listRes.json();
      const nonDefaultFirst = [
        ...current.filter((m) => !m.is_default),
        ...current.filter((m) => m.is_default),
      ];
      for (const profile of nonDefaultFirst) {
        await ctx.delete(`/api/model-profiles/${profile.id}`).catch(() => {});
      }
    }
    await ctx
      .post('/api/model-profiles', {
        data: {
          name: llm.name,
          base_url: llm.baseUrl,
          model: llm.model,
          secret_kind: 'keychain',
          secret_ref: '',
          api_key: llm.apiKey,
          is_default: true,
        },
      })
      .catch(() => {});
  } finally {
    await ctx.dispose();
  }
}

/**
 * 制造「默认配置未配置」态（错误路径测试专用）：清空全部配置后，以
 * environment 接入方式指向一个必然未设置的环境变量重建默认配置，使运行时
 * resolve_secret 失败 → api_key 为空 → preflight 拒绝。仅在
 * preflight-unconfigured.spec（前置 project）中调用，主套件并行期间不得调用。
 */
export async function clearDefaultApiKey(): Promise<void> {
  const llm = E2E_DEFAULT_MODEL;
  const ctx = await apiRequest.newContext({ baseURL: BACKEND_BASE });
  try {
    const res = await ctx.get('/api/model-profiles');
    if (res.ok()) {
      const current: ModelSummary[] = await res.json();
      const nonDefaultFirst = [
        ...current.filter((m) => !m.is_default),
        ...current.filter((m) => m.is_default),
      ];
      for (const profile of nonDefaultFirst) {
        await ctx.delete(`/api/model-profiles/${profile.id}`).catch(() => {});
      }
    }
    await ctx
      .post('/api/model-profiles', {
        data: {
          name: llm.name,
          base_url: llm.baseUrl,
          model: llm.model,
          secret_kind: 'environment',
          secret_ref: E2E_UNCONFIGURED_SECRET_REF,
          is_default: true,
        },
      })
      .catch(() => {});
  } finally {
    await ctx.dispose();
  }
}

async function getModelsSnapshot(
  endpoint = '/api/model-profiles',
): Promise<ModelSummary[]> {
  const ctx = await apiRequest.newContext({ baseURL: BACKEND_BASE });
  try {
    const res = await ctx.get(endpoint);
    expect(res.ok()).toBeTruthy();
    const body = await res.json();
    return (body || []).map((m: ModelSummary) => ({
      id: m.id,
      name: m.name,
      base_url: m.base_url,
      model: m.model,
      is_default: m.is_default,
      secret_kind: m.secret_kind,
    }));
  } finally {
    await ctx.dispose();
  }
}

async function restoreModels(
  snapshot: ModelSummary[],
  endpoint = '/api/model-profiles',
): Promise<void> {
  // 重建用 key：优先 DeepSeek 默认 key（环境变量缺失时回退占位 key）。
  // 列表响应不含真实密钥，恢复时统一以 keychain + 该 key 重建，保持非空——
  // preflight 无条件检查配置，空 key 会打挂并行聊天测试。
  const restoreKey = E2E_DEFAULT_MODEL.apiKey;
  const ctx = await apiRequest.newContext({ baseURL: BACKEND_BASE });
  try {
    // 先清空当前列表（删除全部，包括测试新增的记录）。
    // 默认配置在列表仍有其它记录时不可删（400），故先删非默认、最后删默认。
    const listRes = await ctx.get(endpoint);
    if (listRes.ok()) {
      const current: ModelSummary[] = await listRes.json();
      const nonDefaultFirst = [
        ...current.filter((m) => !m.is_default),
        ...current.filter((m) => m.is_default),
      ];
      for (const profile of nonDefaultFirst) {
        await ctx.delete(`${endpoint}/${profile.id}`).catch(() => {});
      }
    }
    // 再按快照重建：先建非默认（is_default=false），最后建默认，
    // 确保默认标志与快照一致（空列表首条会被后端强制设默认，靠顺序修正）。
    const ordered = [
      ...snapshot.filter((m) => !m.is_default),
      ...snapshot.filter((m) => m.is_default),
    ];
    for (const profile of ordered) {
      await ctx
        .post(endpoint, {
          data: {
            name: profile.name,
            base_url: profile.base_url,
            model: profile.model,
            secret_kind: 'keychain',
            secret_ref: '',
            api_key: restoreKey,
            is_default: profile.is_default,
          },
        })
        .catch(() => {});
    }
  } catch {
    /* ignore */
  } finally {
    await ctx.dispose();
  }
}

async function cleanupEmbeddingProfiles(snapshot: ModelSummary[]): Promise<void> {
  const endpoint = '/api/embedding-profiles';
  const ctx = await apiRequest.newContext({ baseURL: BACKEND_BASE });
  try {
    const listRes = await ctx.get(endpoint);
    expect(listRes.ok()).toBeTruthy();
    const current: ModelSummary[] = await listRes.json();
    const snapshotIds = new Set(snapshot.map((profile) => profile.id));
    const created = current.filter((profile) => !snapshotIds.has(profile.id));

    // 测试只切换默认标志；恢复原默认项后即可安全删除测试新增记录，
    // 不重建既有配置，也不会改写其密钥或 environment 接入方式。
    const originalDefault = snapshot.find((profile) => profile.is_default);
    if (originalDefault) {
      const currentOriginal = current.find((profile) => profile.id === originalDefault.id);
      if (currentOriginal && !currentOriginal.is_default) {
        const restoreRes = await ctx.put(`${endpoint}/${originalDefault.id}/default`);
        expect(restoreRes.ok()).toBeTruthy();
      }
    }

    const nonDefaultFirst = [
      ...created.filter((profile) => !profile.is_default),
      ...created.filter((profile) => profile.is_default),
    ];
    for (const profile of nonDefaultFirst) {
      const deleteRes = await ctx.delete(`${endpoint}/${profile.id}`);
      expect(deleteRes.ok()).toBeTruthy();
    }
  } finally {
    await ctx.dispose();
  }
}

interface E2EFixtures {
  /**
   * Documents uploaded during a spec are deleted automatically after the spec.
   * Use upload() inside the test to register a document for cleanup.
   */
  uploadedDocs: {
    track: (filename: string) => Promise<DocumentSummary | null>;
    cleanupAll: () => Promise<void>;
  };
  /** 快照/恢复 LLM 配置列表，测试间不泄漏模型记录。 */
  modelsGuard: {
    snapshot: ModelSummary[];
    restore: () => Promise<void>;
  };
  /** 只清理测试新增词嵌入配置，不重写既有记录与密钥。 */
  embeddingModelsGuard: {
    snapshot: ModelSummary[];
    restore: () => Promise<void>;
  };
}

export const test = base.extend<E2EFixtures>({
  uploadedDocs: async ({}, use) => {
    const tracked: DocumentSummary[] = [];

    const track = async (filename: string): Promise<DocumentSummary | null> => {
      const docs = await listDocuments();
      const doc = docs.find((d) => d.filename === filename);
      if (doc) {
        tracked.push(doc);
      }
      return doc || null;
    };

    const cleanupAll = async (): Promise<void> => {
      // 仅删除当前测试显式追踪的文档，避免并行测试互相清理数据。
      for (const doc of tracked) {
        await deleteDocument(doc.id);
      }
      tracked.length = 0;
    };

    await use({ track, cleanupAll });

    // after the spec
    await cleanupAll();
  },

  modelsGuard: async ({}, use) => {
    const snapshot = await getModelsSnapshot();
    const restore = async () => restoreModels(snapshot);

    await use({ snapshot, restore });

    // after the spec, restore the models list
    await restore();
  },

  embeddingModelsGuard: async ({}, use) => {
    const endpoint = '/api/embedding-profiles';
    const snapshot = await getModelsSnapshot(endpoint);
    const restore = async () => cleanupEmbeddingProfiles(snapshot);

    await use({ snapshot, restore });
    await restore();
  },
});

export { expect };
