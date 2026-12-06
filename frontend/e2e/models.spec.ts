import { expect } from '@playwright/test';
import { test as cleanupTest } from './helpers/cleanup';

// 测试内模型名带时间戳前缀，避免与快照恢复的记录撞名。
const SUFFIX = `${Date.now()}-${Math.floor(Math.random() * 10000)}`;
// profile-row 用模型名子串定位行（模型名全局唯一，避免名称列子串歧义）。
const rowWithModel = (page: import('@playwright/test').Page, model: string) =>
  page.locator('[data-testid="profile-row"]').filter({ hasText: model });

cleanupTest.describe.configure({ mode: 'serial', timeout: 20_000 });
cleanupTest.describe('模型配置页（对齐 Euler ModelProfiles）', () => {
  cleanupTest.beforeEach(async ({ modelsGuard }) => {
    // modelsGuard 在 spec 结束时清空测试新增记录并恢复快照；
    // 注入即可，即使本用例不直接使用。
    void modelsGuard;
    // 每个用例前把列表恢复为干净基线：仅保留快照中已有的记录。
    await modelsGuard.restore();
  });

  cleanupTest('应展示模型设置标题、列表表格与新建按钮', async ({ page }) => {
    await page.goto('/settings');
    await page.waitForSelector('h2');

    await expect(page.locator('h2')).toContainText('模型设置');
    await expect(page.locator('[data-testid="new-profile-button"]')).toBeVisible();
    // 基线（globalSetup 保证）至少有一条默认配置，表格应可见。
    await expect(page.locator('[data-testid="profile-row"]').first()).toBeVisible();
  });

  cleanupTest('自定义服务商：聚焦拉取模型列表后可选择并创建', async ({ page }) => {
    const modelName = `e2e-custom-${SUFFIX}`;
    // 聚焦模型输入框会触发 POST /api/model-profiles/models，mock 远程列表。
    await page.route('**/api/model-profiles/models', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ models: [modelName, 'gpt-4o-mini'] }),
      });
    });

    await page.goto('/settings');
    await page.waitForSelector('h2');

    await page.locator('[data-testid="new-profile-button"]').click();
    await expect(page.locator('[data-testid="provider-card"]').first()).toBeVisible();
    // 选「自定义模型」进入表单。
    await page.locator('[data-testid="provider-card"][data-provider-key="custom"]').click();
    await expect(page.locator('[data-testid="models-input"]')).toBeVisible();

    await page.locator('[data-testid="base-url-input"]').fill('https://api.custom-e2e.example.com/v1');
    await page.locator('[data-testid="api-key-input"]').fill('sk-e2e');
    // 聚焦触发拉取，候选项出现后点击选择。
    await page.locator('[data-testid="models-input"]').focus();
    const suggestion = page.locator('button', { hasText: modelName });
    await expect(suggestion).toBeVisible({ timeout: 5_000 });
    await suggestion.click();

    await page.locator('[data-testid="save-profile-button"]').click();

    // 新建成功无 toast，以列表行出现为断言。
    await expect(rowWithModel(page, modelName)).toBeVisible({ timeout: 5_000 });
  });

  cleanupTest('内置服务商（DeepSeek）：Base URL 预填，回车输入模型后可创建', async ({ page }) => {
    const modelName = `e2e-deepseek-${SUFFIX}`;
    await page.goto('/settings');
    await page.waitForSelector('h2');

    await page.locator('[data-testid="new-profile-button"]').click();
    await page.locator('[data-testid="provider-card"][data-provider-key="deepseek"]').click();
    await expect(page.locator('[data-testid="models-input"]')).toBeVisible();
    // 内置服务商的 Base URL 不可编辑，不应出现自定义 Base URL 输入框。
    await expect(page.locator('[data-testid="base-url-input"]')).toHaveCount(0);

    await page.locator('[data-testid="api-key-input"]').fill('sk-e2e');
    // 直接键入模型 ID 后回车（不依赖网络拉取）。
    const modelsInput = page.locator('[data-testid="models-input"]');
    await modelsInput.fill(modelName);
    await modelsInput.press('Enter');
    await page.locator('[data-testid="save-profile-button"]').click();

    await expect(rowWithModel(page, modelName)).toBeVisible({ timeout: 5_000 });
  });

  cleanupTest('编辑既有配置应更新模型列表', async ({ page }) => {
    const modelName = `e2e-edit-${SUFFIX}`;
    const editedName = `${modelName}-v2`;
    await page.goto('/settings');
    await page.waitForSelector('h2');

    // 先建一条自定义配置。
    await page.locator('[data-testid="new-profile-button"]').click();
    await page.locator('[data-testid="provider-card"][data-provider-key="custom"]').click();
    await page.locator('[data-testid="base-url-input"]').fill('https://api.edit-e2e.example.com/v1');
    await page.locator('[data-testid="api-key-input"]').fill('sk-e2e');
    const modelsInput = page.locator('[data-testid="models-input"]');
    await modelsInput.fill(modelName);
    await modelsInput.press('Enter');
    await page.locator('[data-testid="save-profile-button"]').click();
    await expect(rowWithModel(page, modelName)).toBeVisible({ timeout: 5_000 });

    // 编辑：在原模型基础上追加一个模型后保存。
    const row = rowWithModel(page, modelName);
    await row.locator('button:has-text("编辑")').click();
    await expect(page.locator('[data-testid="models-input"]')).toBeVisible();
    const editInput = page.locator('[data-testid="models-input"]');
    await editInput.fill(editedName);
    await editInput.press('Enter');
    await page.locator('[data-testid="save-profile-button"]').click();

    await expect(rowWithModel(page, editedName)).toBeVisible({ timeout: 5_000 });
  });

  cleanupTest('设默认应移动默认标记', async ({ page }) => {
    const first = `e2e-setdefault-a-${SUFFIX}`;
    const second = `e2e-setdefault-b-${SUFFIX}`;
    await page.goto('/settings');
    await page.waitForSelector('h2');

    const createCustom = async (model: string) => {
      await page.locator('[data-testid="new-profile-button"]').click();
      await page.locator('[data-testid="provider-card"][data-provider-key="custom"]').click();
      await page.locator('[data-testid="base-url-input"]').fill(`https://api.${model}.example.com/v1`);
      await page.locator('[data-testid="api-key-input"]').fill('sk-e2e');
      const input = page.locator('[data-testid="models-input"]');
      await input.fill(model);
      await input.press('Enter');
      await page.locator('[data-testid="save-profile-button"]').click();
      await expect(rowWithModel(page, model)).toBeVisible({ timeout: 5_000 });
    };

    // 基线已有默认配置，故新建两条均为非默认。
    await createCustom(first);
    await createCustom(second);

    // 对第二条设默认。
    await rowWithModel(page, second).locator('button:has-text("设默认")').click();

    // 默认标记应移到第二条，第一条回到「设默认」按钮态。
    await expect(rowWithModel(page, second).locator('text=默认')).toBeVisible();
    await expect(rowWithModel(page, first).locator('button:has-text("设默认")')).toBeVisible();
  });

  cleanupTest('删除非默认配置应从列表移除', async ({ page }) => {
    const target = `e2e-delete-${SUFFIX}`;
    await page.goto('/settings');
    await page.waitForSelector('h2');

    await page.locator('[data-testid="new-profile-button"]').click();
    await page.locator('[data-testid="provider-card"][data-provider-key="custom"]').click();
    await page.locator('[data-testid="base-url-input"]').fill('https://api.delete-e2e.example.com/v1');
    await page.locator('[data-testid="api-key-input"]').fill('sk-e2e');
    const input = page.locator('[data-testid="models-input"]');
    await input.fill(target);
    await input.press('Enter');
    await page.locator('[data-testid="save-profile-button"]').click();
    await expect(rowWithModel(page, target)).toBeVisible({ timeout: 5_000 });

    // 删除非默认记录（接受 confirm）。
    page.once('dialog', (dialog) => void dialog.accept());
    await rowWithModel(page, target).locator('button:has-text("删除")').click();

    await expect(rowWithModel(page, target)).toHaveCount(0, { timeout: 5_000 });
  });

  cleanupTest('列表为空时展示空态提示', async ({ page, request }) => {
    // 清空全部配置（非默认先行，最后删默认），回到未配置状态。
    const listRes = await request.get('/api/model-profiles');
    const current = await listRes.json();
    const nonDefaultFirst = [
      ...current.filter((m: { is_default: boolean }) => !m.is_default),
      ...current.filter((m: { is_default: boolean }) => m.is_default),
    ];
    for (const profile of nonDefaultFirst) {
      await request.delete(`/api/model-profiles/${profile.id}`);
    }

    await page.goto('/settings');
    await page.waitForSelector('h2');

    await expect(page.locator('text=暂无模型配置')).toBeVisible();
  });
});
