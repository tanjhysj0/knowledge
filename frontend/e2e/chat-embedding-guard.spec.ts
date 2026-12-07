import { expect, request as apiRequest } from '@playwright/test';
import { test as cleanupTest, BACKEND_BASE } from './helpers/cleanup';

/**
 * 存量小说（未记录词嵌入模型）进入对话时必须被阻止：
 * 顶部提示先重建索引，输入框与发送按钮禁用。
 *
 * 真实索引成功后会写回 embedding_model，因此用例改写文档列表响应来
 * 模拟存量数据（embedding_model 为 null）。
 */

interface MultipartValue {
  name: string;
  mimeType: string;
  buffer: Buffer;
}

async function uploadViaApi(
  filename: string,
  content: string,
  title: string
): Promise<void> {
  const ctx = await apiRequest.newContext({ baseURL: BACKEND_BASE });
  const multipart: { [key: string]: string | MultipartValue } = {
    file: { name: filename, mimeType: 'text/plain', buffer: Buffer.from(content) },
    title,
  };
  const res = await ctx.post('/api/documents/upload', { multipart });
  expect(res.ok()).toBeTruthy();
  await ctx.dispose();
}

/** 按文件名轮询获取后端持久化后的文档 id（上传含异步索引）。 */
async function waitDocId(filename: string): Promise<number> {
  for (let i = 0; i < 20; i++) {
    const ctx = await apiRequest.newContext({ baseURL: BACKEND_BASE });
    try {
      const res = await ctx.get('/api/documents?page=1&page_size=1000&all_statuses=true');
      expect(res.ok()).toBeTruthy();
      const body = (await res.json()) as {
        items: Array<{ id: number; filename: string }>;
      };
      const found = body.items.find((d) => d.filename === filename);
      if (found) return found.id;
    } finally {
      await ctx.dispose();
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error(`文档 ${filename} 上传后未出现`);
}

/** 轮询等待文档索引完成（ChatPage 默认只拉取 ready 小说）。 */
async function waitDocReady(id: number): Promise<void> {
  for (let i = 0; i < 40; i++) {
    const ctx = await apiRequest.newContext({ baseURL: BACKEND_BASE });
    try {
      const res = await ctx.get(`/api/documents/${id}`);
      if (res.ok()) {
        const doc = (await res.json()) as { status: string };
        if (doc.status === 'ready') return;
        if (doc.status === 'failed') throw new Error(`文档 ${id} 索引失败`);
      }
    } finally {
      await ctx.dispose();
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error(`文档 ${id} 未在预期时间内完成索引`);
}

/** 删除标题匹配的会话（进入 /chat?doc= 会自动新建一条）。 */
async function deleteConversationsByTitle(
  page: import('@playwright/test').Page,
  title: string
): Promise<void> {
  const res = await page.request.get('/api/conversations');
  if (!res.ok()) return;
  const list = (await res.json()) as Array<{ id: number; title: string | null }>;
  for (const c of list) {
    if (c.title === title) {
      await page.request.delete(`/api/conversations/${c.id}`).catch(() => {});
    }
  }
}

cleanupTest.describe('未记录词嵌入模型 - 阻止对话', () => {
  cleanupTest.beforeEach(async () => {
    cleanupTest.setTimeout(45_000);
  });

  cleanupTest(
    '小说未记录模型时提示重建索引并禁用输入',
    async ({ page, uploadedDocs }) => {
      const title = `待重建小说-${Date.now()}`;
      const filename = `embedding-guard-${Date.now()}.txt`;
      await uploadViaApi(filename, `novel body for ${filename}`, title);
      const docId = await waitDocId(filename);
      await uploadedDocs.track(filename);
      await waitDocReady(docId);

      // 模拟存量数据：文档列表里该小说未记录词嵌入模型。
      await page.route('**/api/documents**', async (route) => {
        const request = route.request();
        if (
          request.method() !== 'GET' ||
          !request.url().includes('page_size=100')
        ) {
          return route.continue();
        }
        const response = await route.fetch();
        const body = (await response.json()) as {
          items: Array<{ id: number; embedding_model: string | null }>;
        };
        body.items = body.items.map((item) =>
          item.id === docId ? { ...item, embedding_model: null } : item
        );
        await route.fulfill({ response, json: body });
      });

      try {
        await page.goto(`/chat?doc=${docId}`);

        const banner = page.getByTestId('embedding-not-ready-banner');
        await expect(banner).toBeVisible({ timeout: 10_000 });
        await expect(banner).toContainText('重建索引');

        await expect(page.locator('.input-area textarea')).toBeDisabled();
        await expect(page.locator('.input-area button')).toBeDisabled();
        await expect(page.getByTestId('embedding-not-ready-link')).toHaveAttribute(
          'href',
          '/admin'
        );
      } finally {
        await deleteConversationsByTitle(page, title);
      }
    }
  );
});
