/**
 * Shared cleanup utilities for E2E tests.
 * Provides fixtures to:
 * - Track documents uploaded during a test/spec and delete them on teardown
 * - Snapshot/restore model, embedding and rerank profile lists so changes don't leak between specs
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
 * 确保默认模型可用（仅用于「列表为空」的全新环境）。
 *
 * 绝不删除或覆盖任何既有配置：用户真实配置的密钥无法从列表响应还原，
 * 清空重建会把真实 key 替换成占位 key，导致环境不可用。已有配置时
 * 即使运行时未配置也直接返回，交由人工处理。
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

    // 已有配置（哪怕密钥失效）属于真实数据，不动。
    const listRes = await ctx.get('/api/model-profiles');
    if (listRes.ok()) {
      const current: ModelSummary[] = await listRes.json();
      if (current.length > 0) return;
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
 * 临时制造「默认配置未配置」态（错误路径测试专用）。
 *
 * 只新增一条 environment 型临时默认配置（指向必然未设置的环境变量），
 * 不删除、不改写任何既有配置及其密钥。返回清理函数：恢复原默认并删除
 * 临时记录。
 */
export async function useTemporaryUnconfiguredModel(): Promise<
  () => Promise<void>
> {
  const llm = E2E_DEFAULT_MODEL;
  const ctx = await apiRequest.newContext({ baseURL: BACKEND_BASE });
  let originalDefaultId: string | null = null;
  let createdId: string | null = null;
  try {
    const listRes = await ctx.get('/api/model-profiles');
    if (listRes.ok()) {
      const current: ModelSummary[] = await listRes.json();
      originalDefaultId = current.find((m) => m.is_default)?.id ?? null;
    }
    const createRes = await ctx.post('/api/model-profiles', {
      data: {
        name: `${llm.name} · 临时未配置`,
        base_url: llm.baseUrl,
        model: llm.model,
        secret_kind: 'environment',
        secret_ref: E2E_UNCONFIGURED_SECRET_REF,
        is_default: true,
      },
    });
    if (createRes.ok()) {
      createdId = ((await createRes.json()) as { id: string }).id;
    }
  } finally {
    await ctx.dispose();
  }

  return async () => {
    const cleanupCtx = await apiRequest.newContext({ baseURL: BACKEND_BASE });
    try {
      // 先恢复原默认，再删除临时记录（默认项在列表仍有记录时不可删）。
      if (originalDefaultId) {
        await cleanupCtx
          .put(`/api/model-profiles/${originalDefaultId}/default`)
          .catch(() => {});
      }
      if (createdId) {
        await cleanupCtx
          .delete(`/api/model-profiles/${createdId}`)
          .catch(() => {});
      }
    } finally {
      await cleanupCtx.dispose();
    }
  };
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

async function cleanupCreatedModels(
  snapshot: ModelSummary[],
  endpoint = '/api/model-profiles',
): Promise<void> {
  // 只删除测试期间新增的记录并恢复原默认标志；绝不重建、改写既有配置
  // （真实密钥无法从列表还原，重建会用占位 key 覆盖用户配置）。
  const ctx = await apiRequest.newContext({ baseURL: BACKEND_BASE });
  try {
    const listRes = await ctx.get(endpoint);
    if (!listRes.ok()) return;
    const current: ModelSummary[] = await listRes.json();
    const snapshotIds = new Set(snapshot.map((profile) => profile.id));
    const created = current.filter((profile) => !snapshotIds.has(profile.id));

    // 测试可能切换过默认项：先恢复快照中的原默认。
    const originalDefault = snapshot.find((profile) => profile.is_default);
    const currentOriginal = originalDefault
      ? current.find((profile) => profile.id === originalDefault.id)
      : undefined;
    if (originalDefault && currentOriginal && !currentOriginal.is_default) {
      await ctx
        .put(`${endpoint}/${originalDefault.id}/default`)
        .catch(() => {});
    }

    // 再删除测试新增记录：非默认先删，最后删默认。
    // 删除默认项时后端要求先切换默认，失败则切回原默认后重试一次。
    const nonDefaultFirst = [
      ...created.filter((profile) => !profile.is_default),
      ...created.filter((profile) => profile.is_default),
    ];
    for (const profile of nonDefaultFirst) {
      const deleteRes = await ctx.delete(`${endpoint}/${profile.id}`);
      if (!deleteRes.ok() && originalDefault) {
        await ctx
          .put(`${endpoint}/${originalDefault.id}/default`)
          .catch(() => {});
        await ctx.delete(`${endpoint}/${profile.id}`).catch(() => {});
      }
    }
  } finally {
    await ctx.dispose();
  }
}

async function cleanupIsolatedProfiles(
  snapshot: ModelSummary[],
  endpoint: string,
): Promise<void> {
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
  /** 快照/清理 LLM 配置：只删除测试新增记录，绝不重建或改写既有配置。 */
  modelsGuard: {
    snapshot: ModelSummary[];
    restore: () => Promise<void>;
  };
  /** 只清理测试新增词嵌入配置，不重写既有记录与密钥。 */
  embeddingModelsGuard: {
    snapshot: ModelSummary[];
    restore: () => Promise<void>;
  };
  /** 只清理测试新增重排配置，不重写既有记录与密钥。 */
  rerankModelsGuard: {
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
    const restore = async () => cleanupCreatedModels(snapshot);

    await use({ snapshot, restore });

    // after the spec, restore the models list
    await restore();
  },

  embeddingModelsGuard: async ({}, use) => {
    const endpoint = '/api/embedding-profiles';
    const snapshot = await getModelsSnapshot(endpoint);
    const restore = async () => cleanupIsolatedProfiles(snapshot, endpoint);

    await use({ snapshot, restore });
    await restore();
  },

  rerankModelsGuard: async ({}, use) => {
    const endpoint = '/api/rerank-profiles';
    const snapshot = await getModelsSnapshot(endpoint);
    const restore = async () => cleanupIsolatedProfiles(snapshot, endpoint);

    await use({ snapshot, restore });
    await restore();
  },
});

export { expect };
