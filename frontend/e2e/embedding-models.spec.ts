import { expect } from '@playwright/test';
import { test as cleanupTest } from './helpers/cleanup';

const SUFFIX = `${Date.now()}-${Math.floor(Math.random() * 10000)}`;
const rowWithModel = (page: import('@playwright/test').Page, model: string) =>
  page.locator('[data-testid="profile-row"]').filter({ hasText: model });

cleanupTest.describe.configure({ mode: 'serial', timeout: 20_000 });
cleanupTest.describe('词嵌入配置管理', () => {
  cleanupTest.beforeEach(async ({ embeddingModelsGuard }) => {
    // 注入夹具以在测试后清理新增记录并恢复原默认项。
    void embeddingModelsGuard;
  });

  cleanupTest('管理端应展示词嵌入菜单并进入独立配置页', async ({ page }) => {
    await page.goto('/admin');
    await page.locator('.admin-menu-item', { hasText: '词嵌入设置' }).click();

    await expect(page).toHaveURL(/\/admin\/embeddings$/);
    await expect(page.locator('h2')).toContainText('词嵌入设置');
    await expect(page.locator('[data-testid="new-profile-button"]')).toContainText(
      '新建词嵌入配置',
    );
    await expect(page.locator('.admin-menu-item', { hasText: '词嵌入设置' })).toHaveClass(
      /active/,
    );
  });

  cleanupTest('只展示已确认提供向量模型的服务商', async ({ page }) => {
    await page.goto('/admin/embeddings');
    await page.locator('[data-testid="new-profile-button"]').click();

    const supported = [
      'custom',
      'volcengine',
      'bigmodel',
      'aliyun',
      'siliconflow',
      'openrouter',
      'byteplus',
      'tencent',
      'moark',
      'ppio',
    ];
    for (const provider of supported) {
      await expect(
        page.locator(`[data-testid="provider-card"][data-provider-key="${provider}"]`),
      ).toBeVisible();
    }
    const actualProviders = await page
      .locator('[data-testid="provider-card"]')
      .evaluateAll((elements) =>
        elements.map((element) => element.getAttribute('data-provider-key')).sort(),
      );
    expect(actualProviders).toEqual([...supported].sort());

    await page.locator('[data-provider-key="bigmodel"]').click();
    await expect(page.getByText('Coding Plan')).toHaveCount(0);
  });

  cleanupTest('硅基流动聚焦后只拉取向量模型并可创建配置', async ({ page }) => {
    const model = `e2e-embedding-${SUFFIX}`;
    await page.route('**/api/embedding-profiles/models', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ models: [model, 'BAAI/bge-m3'] }),
      });
    });

    await page.goto('/admin/embeddings');
    await page.locator('[data-testid="new-profile-button"]').click();
    await page.locator('[data-provider-key="siliconflow"]').click();
    await page.locator('[data-testid="api-key-input"]').fill('sk-embedding-e2e');
    await page.locator('[data-testid="models-input"]').focus();
    await page.locator('button', { hasText: model }).click();
    await page.locator('[data-testid="save-profile-button"]').click();

    await expect(rowWithModel(page, model)).toBeVisible();
  });

  cleanupTest('阿里云内置文本向量模型可直接选择，无需手写', async ({ page }) => {
    await page.goto('/admin/embeddings');
    await page.locator('[data-testid="new-profile-button"]').click();
    await page.locator('[data-provider-key="aliyun"]').click();
    await page.locator('[data-testid="api-key-input"]').fill('sk-aliyun-e2e');

    // 聚焦模型输入框：直接获得官方内置候选，点击即可填入（无需手写）。
    await page.locator('[data-testid="models-input"]').focus();
    const option = page.locator('button', { hasText: 'text-embedding-v4' });
    await expect(option).toBeVisible();
    await expect(page.locator('button', { hasText: 'text-embedding-v3' })).toBeVisible();
    await option.click();
    await expect(page.locator('[data-testid="models-input"]')).toHaveValue(
      'text-embedding-v4',
    );

    const saveResponse = page.waitForResponse(
      (res) =>
        res.url().includes('/api/embedding-profiles') &&
        res.request().method() === 'POST',
    );
    await page.locator('[data-testid="save-profile-button"]').click();
    expect((await saveResponse).ok()).toBeTruthy();

    // 同模型可能已有其他配置，列表断言取第一条匹配行（避免 strict 冲突）。
    await expect(rowWithModel(page, 'text-embedding-v4').first()).toBeVisible();
  });

  cleanupTest('无向量列表接口的服务商只手工输入且不发送拉取请求', async ({ page }) => {
    const model = `e2e-bigmodel-embedding-${SUFFIX}`;
    let listRequests = 0;
    await page.route('**/api/embedding-profiles/models', async (route) => {
      listRequests += 1;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ models: ['should-not-be-used'] }),
      });
    });

    await page.goto('/admin/embeddings');
    await page.locator('[data-testid="new-profile-button"]').click();
    await page.locator('[data-provider-key="bigmodel"]').click();
    await page.locator('[data-testid="api-key-input"]').fill('sk-embedding-e2e');
    const input = page.locator('[data-testid="models-input"]');
    await input.focus();
    await input.fill(model);
    await expect(page.getByText('请直接输入模型 ID')).toBeVisible();
    await page.locator('[data-testid="save-profile-button"]').click();

    await expect(rowWithModel(page, model)).toBeVisible();
    expect(listRequests).toBe(0);
  });

  cleanupTest('直接输入模型即可保存（单模型，无需回车）', async ({ page }) => {
    const model = `e2e-embedding-pending-${SUFFIX}`;
    await page.goto('/admin/embeddings');
    await page.locator('[data-testid="new-profile-button"]').click();
    await page.locator('[data-provider-key="custom"]').click();
    await page.locator('[data-testid="base-url-input"]').fill('https://embedding-pending.example.com/v1');
    await page.locator('[data-testid="api-key-input"]').fill('sk-embedding-e2e');
    // 只填模型名，不回车，直接点保存。
    await page.locator('[data-testid="models-input"]').fill(model);
    await page.locator('[data-testid="save-profile-button"]').click();

    await expect(rowWithModel(page, model)).toBeVisible();
  });

  cleanupTest('编辑词嵌入配置可修改模型', async ({ page }) => {
    const original = `e2e-embedding-edit-${SUFFIX}`;
    const updated = `${original}-v2`;
    await page.goto('/admin/embeddings');
    await page.locator('[data-testid="new-profile-button"]').click();
    await page.locator('[data-provider-key="custom"]').click();
    await page.locator('[data-testid="base-url-input"]').fill('https://embedding-e2e.example.com/v1');
    await page.locator('[data-testid="api-key-input"]').fill('sk-embedding-e2e');
    await page.locator('[data-testid="models-input"]').fill(original);
    await page.locator('[data-testid="save-profile-button"]').click();
    await expect(rowWithModel(page, original)).toBeVisible();

    // 单模型：编辑时新模型直接覆盖原模型。
    await rowWithModel(page, original).getByRole('button', { name: '编辑' }).click();
    await page.locator('[data-testid="models-input"]').fill(updated);
    await page.locator('[data-testid="save-profile-button"]').click();

    await expect(rowWithModel(page, updated)).toBeVisible();
  });

  cleanupTest('新建时可勾选设为默认并立即生效', async ({ page }) => {
    const first = `e2e-embedding-def-a-${SUFFIX}`;
    const second = `e2e-embedding-def-b-${SUFFIX}`;
    await page.goto('/admin/embeddings');

    const createCustom = async (model: string) => {
      await page.locator('[data-testid="new-profile-button"]').click();
      await page.locator('[data-provider-key="custom"]').click();
      await page
        .locator('[data-testid="base-url-input"]')
        .fill(`https://${model}.example.com/v1`);
      await page.locator('[data-testid="api-key-input"]').fill('sk-embedding-e2e');
      await page.locator('[data-testid="models-input"]').fill(model);
      await page.locator('[data-testid="save-profile-button"]').click();
      await expect(rowWithModel(page, model)).toBeVisible();
    };

    await createCustom(first);
    await createCustom(second);

    await expect(rowWithModel(page, second).getByText('默认', { exact: true })).toBeVisible();
    await expect(rowWithModel(page, first).getByText('默认', { exact: true })).toHaveCount(0);
  });

  cleanupTest('可切换默认词嵌入配置并删除非默认项', async ({ page }) => {
    const first = `e2e-embedding-first-${SUFFIX}`;
    const second = `e2e-embedding-second-${SUFFIX}`;
    await page.goto('/admin/embeddings');

    const createCustom = async (model: string, asDefault: boolean) => {
      await page.locator('[data-testid="new-profile-button"]').click();
      await page.locator('[data-provider-key="custom"]').click();
      await page
        .locator('[data-testid="base-url-input"]')
        .fill(`https://${model}.example.com/v1`);
      await page.locator('[data-testid="api-key-input"]').fill('sk-embedding-e2e');
      await page.locator('[data-testid="models-input"]').fill(model);
      if (!asDefault) {
        await page.locator('[data-testid="set-default-checkbox"]').uncheck();
      }
      await page.locator('[data-testid="save-profile-button"]').click();
      await expect(rowWithModel(page, model)).toBeVisible();
    };

    await createCustom(first, true);
    await createCustom(second, false);
    await rowWithModel(page, second).getByRole('button', { name: '设默认' }).click();
    await expect(rowWithModel(page, second).getByText('默认', { exact: true })).toBeVisible();

    page.once('dialog', (dialog) => void dialog.accept());
    await rowWithModel(page, first).getByRole('button', { name: '删除' }).click();
    await expect(rowWithModel(page, first)).toHaveCount(0);
    await expect(rowWithModel(page, second)).toBeVisible();
  });
});

cleanupTest.describe('词嵌入保存前校验', () => {
  cleanupTest.beforeEach(async ({ embeddingModelsGuard }) => {
    void embeddingModelsGuard;
  });

  cleanupTest('模型不可用时拒绝保存并提示具体原因', async ({ page }) => {
    // 探测涉及后端真实网络请求，放宽本用例超时。
    cleanupTest.setTimeout(15_000);
    // 显式关闭 E2E 跳过，让后端走真实探测（page 级设置覆盖 context 默认头）。
    await page.setExtraHTTPHeaders({
      'X-E2E-Test': 'true',
      'X-E2E-Embedding-Probe': 'real',
    });
    const model = `e2e-embedding-unreachable-${SUFFIX}`;
    await page.goto('/admin/embeddings');
    await page.locator('[data-testid="new-profile-button"]').click();
    await page.locator('[data-provider-key="custom"]').click();
    // 指向不存在的子路径：后端返回 404，探测会立即失败。
    await page.locator('[data-testid="base-url-input"]').fill('http://127.0.0.1:8000/health');
    await page.locator('[data-testid="api-key-input"]').fill('sk-embedding-e2e');
    await page.locator('[data-testid="models-input"]').fill(model);
    await page.locator('[data-testid="save-profile-button"]').click();

    // 列表页与弹窗都会展示同一条错误，取第一个可见即可。
    await expect(page.getByText(`模型 ${model} 校验失败`).first()).toBeVisible();
    await expect(page.locator('[data-testid="save-profile-button"]')).toBeVisible();
    await expect(rowWithModel(page, model)).toHaveCount(0);
  });
});
