/**
 * Playwright global setup: inject the ``X-E2E-Test`` header so every browser
 * context built during the E2E run carries the marker. The backend reads it
 * in ``app.services.llm.get_llm_provider`` and swaps in ``MockLLMProvider``,
 * so no test ever invokes the real LLM.
 *
 * #66 后续：preflight 无条件检查默认模型 api_key（chat.py 不再豁免 mock
 * 请求），因此空库环境（CI / 新机器）先创建一个带 key 的默认模型。
 * 已有任何配置时一律不动——测试绝不能清空或覆盖用户真实配置与密钥。
 */
import { ensureDefaultModelKey } from './cleanup';

export default async function globalSetup(): Promise<void> {
  await ensureDefaultModelKey();
}
