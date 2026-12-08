import { expect } from '@playwright/test';
import { test as cleanupTest } from './helpers/cleanup';

const SUFFIX = `${Date.now()}-${Math.floor(Math.random() * 10000)}`;
const rowWithModel = (page: import('@playwright/test').Page, model: string) =>
  page.locator('[data-testid="profile-row"]').filter({ hasText: model });

cleanupTest.describe.configure({ mode: 'serial', timeout: 20_000 });
cleanupTest.describe('重排模型配置管理', () => {
  cleanupTest.beforeEach(async ({ rerankModelsGuard }) => {
    // 测试后只清理新增重排配置，并恢复原有默认项。
    void rerankModelsGuard;
  });

  cleanupTest('管理端应展示重排模型菜单并进入独立配置页', async ({ page }) => {
    await page.goto('/admin');
    await page.locator('.admin-menu-item', { hasText: '重排模型设置' }).click();

    await expect(page).toHaveURL(/\/admin\/rerank$/);
    await expect(page.locator('h2')).toContainText('重排模型设置');
    await expect(page.locator('[data-testid="new-profile-button"]')).toContainText(
      '新建重排配置',
    );
    await expect(
      page.locator('.admin-menu-item', { hasText: '重排模型设置' }),
    ).toHaveClass(/active/);
  });

  cleanupTest('只展示官方支持文本重排的服务商且不显示 Coding Plan', async ({ page }) => {
    await page.goto('/admin/rerank');
    await page.locator('[data-testid="new-profile-button"]').click();

    const supported = [
      'custom',
      'bigmodel',
      'aliyun',
      'siliconflow',
      'openrouter',
      'ppio',
      'moark',
      'cohere',
      'jina',
      'voyage',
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

  cleanupTest('不填 API Key 也能展开官方重排模型候选', async ({ page }) => {
    await page.goto('/admin/rerank');
    await page.locator('[data-testid="new-profile-button"]').click();
    await page.locator('[data-provider-key="siliconflow"]').click();

    await expect(page.locator('[data-testid="api-key-input"]')).toHaveValue('');
    await page.locator('[data-testid="models-input"]').focus();

    await expect(
      page.locator('button', { hasText: 'Qwen/Qwen3-Reranker-0.6B' }),
    ).toBeVisible();
  });

  cleanupTest('硅基流动先选品牌再单选官方重排模型并设为默认', async ({ page }) => {
    const model = 'Qwen/Qwen3-Reranker-0.6B';
    await page.goto('/admin/rerank');
    await page.locator('[data-testid="new-profile-button"]').click();
    await page.locator('[data-provider-key="siliconflow"]').click();
    await page.locator('[data-testid="api-key-input"]').fill('sk-rerank-e2e');

    await page.locator('[data-testid="models-input"]').focus();
    await expect(page.locator('button', { hasText: model })).toBeVisible();
    await expect(page.locator('button', { hasText: 'BAAI/bge-m3' })).toHaveCount(0);
    await expect(page.locator('button', { hasText: 'deepseek-chat' })).toHaveCount(0);
    await page.locator('button', { hasText: model }).click();
    await expect(page.locator('[data-testid="models-input"]')).toHaveValue(model);
    await expect(page.locator('[data-testid="set-default-checkbox"]')).toBeChecked();

    const saveResponse = page.waitForResponse(
      (response) =>
        response.url().includes('/api/rerank-profiles') &&
        response.request().method() === 'POST',
    );
    await page.locator('[data-testid="save-profile-button"]').click();
    expect((await saveResponse).ok()).toBeTruthy();

    await expect(rowWithModel(page, model).first()).toBeVisible();
    await expect(
      rowWithModel(page, model).first().getByText('默认', { exact: true }),
    ).toBeVisible();
  });

  cleanupTest('Cohere 只提供重排模型候选', async ({ page }) => {
    await page.goto('/admin/rerank');
    await page.locator('[data-testid="new-profile-button"]').click();
    await page.locator('[data-provider-key="cohere"]').click();
    await page.locator('[data-testid="api-key-input"]').fill('sk-cohere-e2e');
    await page.locator('[data-testid="models-input"]').focus();

    await expect(page.locator('button', { hasText: 'rerank-v3.5' })).toBeVisible();
    await expect(page.locator('button', { hasText: 'command-a' })).toHaveCount(0);
    await expect(page.locator('button', { hasText: 'embed-v4.0' })).toHaveCount(0);
  });

  cleanupTest('自定义端点可手工输入单个重排模型', async ({ page }) => {
    const model = `e2e-rerank-${SUFFIX}`;
    await page.goto('/admin/rerank');
    await page.locator('[data-testid="new-profile-button"]').click();
    await page.locator('[data-provider-key="custom"]').click();
    await page
      .locator('[data-testid="base-url-input"]')
      .fill('https://rerank-e2e.example.com/v1');
    await page.locator('[data-testid="api-key-input"]').fill('sk-rerank-e2e');
    await page.locator('[data-testid="models-input"]').fill(model);
    await page.locator('[data-testid="save-profile-button"]').click();

    await expect(rowWithModel(page, model)).toBeVisible();
  });
});
