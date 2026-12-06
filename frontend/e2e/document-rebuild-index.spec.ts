import { expect, request as apiRequest } from '@playwright/test';
import { test as cleanupTest, BACKEND_BASE } from './helpers/cleanup';

/**
 * 小说重建索引：每条记录当前词嵌入模型，重建时可重新选择模型并刷新进度。
 *
 * 覆盖验收：
 * - 列表逐条展示当前索引使用的词嵌入模型；
 * - 重建弹窗可重新选择词嵌入配置，确认后重新入队并刷新进度条直至就绪；
 * - 重建完成后模型列更新为本次所选模型；
 * - 选择不存在的配置返回 400，且不重置原有索引状态。
 */

interface DocStatus {
  id: number;
  filename: string;
  status: string;
  progress: number;
  embedding_model: string | null;
  embedding_profile_id: string | null;
}

interface ProfileRow {
  id: string;
  model: string;
}

/** 直连后端且携带 X-E2E-Test（与浏览器上下文的 mock 语义一致）。 */
function backendContext() {
  return apiRequest.newContext({
    baseURL: BACKEND_BASE,
    extraHTTPHeaders: { 'X-E2E-Test': 'true' },
  });
}

async function uploadViaApi(filename: string, content: string): Promise<DocStatus> {
  const ctx = await backendContext();
  try {
    const res = await ctx.post('/api/documents/upload', {
      multipart: {
        file: { name: filename, mimeType: 'text/plain', buffer: Buffer.from(content) },
      },
    });
    expect(res.ok()).toBeTruthy();
    return (await res.json()) as DocStatus;
  } finally {
    await ctx.dispose();
  }
}

/** 轮询全量列表直到目标文档满足条件。 */
async function pollStatus(
  filename: string,
  predicate: (doc: DocStatus) => boolean,
  timeoutMs = 60_000
): Promise<DocStatus> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const ctx = await backendContext();
    try {
      const res = await ctx.get('/api/documents?page=1&page_size=100&all_statuses=true');
      expect(res.ok()).toBeTruthy();
      const body = await res.json();
      const doc = ((body.items || []) as DocStatus[]).find(
        (d) => d.filename === filename
      );
      if (doc && predicate(doc)) return doc;
    } finally {
      await ctx.dispose();
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error(`文档 ${filename} 在 ${timeoutMs}ms 内未达到预期状态`);
}

async function createEmbeddingProfile(model: string): Promise<ProfileRow> {
  const ctx = await backendContext();
  try {
    const res = await ctx.post('/api/embedding-profiles', {
      data: {
        name: `重建测试 ${model}`,
        base_url: 'https://api.siliconflow.cn/v1',
        model,
        secret_kind: 'keychain',
        secret_ref: '',
        api_key: 'sk-e2e-rebuild',
        is_default: false,
      },
    });
    expect(res.ok()).toBeTruthy();
    return (await res.json()) as ProfileRow;
  } finally {
    await ctx.dispose();
  }
}

const rowOf = (page: import('@playwright/test').Page, title: string) =>
  page.locator('[data-testid="novel-list-item"]').filter({ hasText: title });

cleanupTest.describe('重建索引与词嵌入模型 - E2E', () => {
  cleanupTest.beforeEach(async ({ embeddingModelsGuard }) => {
    void embeddingModelsGuard;
    // 后台索引含真实 bge-m3 embedding 推理（CPU），放宽单个用例超时。
    cleanupTest.setTimeout(120_000);
  });

  cleanupTest('重建索引可重新选择词嵌入模型并刷新进度', async ({
    page,
    uploadedDocs,
  }) => {
    const suffix = `${Date.now()}`;
    const filename = `rebuild-${suffix}.txt`;
    const title = filename.replace(/\.txt$/, '');
    // 内容足够长，重建过程可观察到处理中状态与进度。
    await uploadViaApi(filename, `重建索引测试。${'蓝色独角兽漫游星海。'.repeat(150)}`);
    const ready = await pollStatus(filename, (d) => d.status === 'ready');
    // 上传索引完成即记录当前使用的词嵌入模型。
    expect(ready.embedding_model).toBeTruthy();

    const model = `e2e-rebuild-${suffix}`;
    const profile = await createEmbeddingProfile(model);

    await page.goto('/admin');
    await page.waitForLoadState('networkidle').catch(() => {});
    const row = rowOf(page, title);
    await expect(row).toBeVisible({ timeout: 15_000 });
    // 列表逐条展示当前索引使用的词嵌入模型。
    await expect(row.locator('[data-testid="doc-embedding-model"]')).toContainText(
      ready.embedding_model as string
    );

    // 打开重建弹窗并选择新模型。
    await row.locator('[data-testid="novel-reindex-btn"]').click();
    await expect(page.locator('[data-testid="reindex-modal"]')).toBeVisible();
    await page.locator('[data-testid="reindex-model-select"]').selectOption(profile.id);
    await page.locator('[data-testid="reindex-confirm-btn"]').click();

    // 重建重新入队：非终态徽标出现后，列表轮询自动跟进进度直至就绪。
    await expect(row.locator('[data-testid="doc-status-badge"]')).toContainText(
      /排队中|处理中/,
      { timeout: 15_000 }
    );
    await expect(row.locator('[data-testid="doc-status-badge"]')).toContainText(
      '就绪',
      { timeout: 90_000 }
    );
    await expect(row.locator('[data-testid="doc-progress-bar"]')).toHaveCount(0);
    // 重建完成后模型列更新为本次所选的模型。
    await expect(row.locator('[data-testid="doc-embedding-model"]')).toContainText(model);

    // 再次打开弹窗：该配置即为小说当前模型，选项上带「当前模型」备注。
    await row.locator('[data-testid="novel-reindex-btn"]').click();
    await expect(page.locator('[data-testid="reindex-modal"]')).toBeVisible();
    await expect(
      page.locator(`[data-testid="reindex-model-select"] option[value="${profile.id}"]`)
    ).toContainText('当前模型');
    await page.locator('[data-testid="reindex-cancel-btn"]').click();
    await expect(page.locator('[data-testid="reindex-modal"]')).toHaveCount(0);

    await uploadedDocs.track(filename);
  });

  cleanupTest('原配置被删除后不能再选它重建，回退到其他可用配置', async ({
    page,
    uploadedDocs,
  }) => {
    const suffix = `${Date.now()}`;
    const filename = `rebuild-stale-${suffix}.txt`;
    const title = filename.replace(/\.txt$/, '');
    await uploadViaApi(filename, '原配置删除后的重建校验内容');
    const ready = await pollStatus(filename, (d) => d.status === 'ready');

    const model = `e2e-stale-${suffix}`;
    const profile = await createEmbeddingProfile(model);

    // 先用该配置重建一次，让小说记录指向它。
    const ctx = await backendContext();
    try {
      const res = await ctx.post(`/api/documents/${ready.id}/reindex`, {
        data: { embedding_profile_id: profile.id },
      });
      expect(res.ok()).toBeTruthy();
    } finally {
      await ctx.dispose();
    }
    await pollStatus(
      filename,
      (d) => d.status === 'ready' && d.embedding_model === model
    );

    // 删除该配置：小说仍展示历史模型名，但配置已失效。
    const deleteCtx = await backendContext();
    try {
      const res = await deleteCtx.delete(`/api/embedding-profiles/${profile.id}`);
      expect(res.ok()).toBeTruthy();
    } finally {
      await deleteCtx.dispose();
    }

    await page.goto('/admin');
    await page.waitForLoadState('networkidle').catch(() => {});
    const row = rowOf(page, title);
    await expect(row.locator('[data-testid="doc-embedding-model"]')).toContainText(
      model,
      { timeout: 15_000 }
    );
    await expect(row.locator('[data-testid="doc-embedding-model"]')).toContainText(
      '配置已删除'
    );

    await row.locator('[data-testid="novel-reindex-btn"]').click();
    await expect(page.locator('[data-testid="reindex-modal"]')).toBeVisible();
    // 已删除的配置不再出现在可选项中（无法再用它重建）。
    const options = await page
      .locator('[data-testid="reindex-model-select"] option')
      .allTextContents();
    expect(options.some((text) => text.includes(model))).toBeFalsy();
    // 默认不再选中已删除的配置，避免提交失效配置。
    await expect(page.locator('[data-testid="reindex-model-select"]')).not.toHaveValue(
      profile.id
    );
    await expect(page.locator('[data-testid="reindex-hint"]')).toContainText(
      '配置已删除'
    );

    await uploadedDocs.track(filename);
  });

  cleanupTest('选择不存在的词嵌入配置返回 400 且不重置索引', async ({
    uploadedDocs,
  }) => {
    const filename = `rebuild-missing-${Date.now()}.txt`;
    await uploadViaApi(filename, '不存在配置的重建校验内容');
    const ready = await pollStatus(filename, (d) => d.status === 'ready');

    const ctx = await backendContext();
    try {
      const res = await ctx.post(`/api/documents/${ready.id}/reindex`, {
        data: { embedding_profile_id: 'missing-profile' },
      });
      expect(res.status()).toBe(400);
      expect((await res.json()).detail).toContain('不存在');
      // 校验失败不得重置原有就绪状态。
      const check = await ctx.get(
        `/api/documents?page=1&page_size=100&all_statuses=true`
      );
      const body = await check.json();
      const doc = ((body.items || []) as DocStatus[]).find(
        (d) => d.id === ready.id
      );
      expect(doc?.status).toBe('ready');
    } finally {
      await ctx.dispose();
    }

    await uploadedDocs.track(filename);
  });
});
