# RAG 质量与性能实测记录（2026-12-06）

## 1. 结论与范围

本次记录区分三类事实，避免把自动化测试、真实检索和历史端到端结果混为一谈：

1. 自动化回归已完成，最终完整 `make test` 通过。
2. 真实 SciFact 检索评测使用 `BAAI/bge-m3` 和独立 PostgreSQL 评测库，不使用 Mock embedding；因 Docker Infinity 服务故障，改用进程内同一模型，并对语料做了有记录的缩减。
3. 本次真实 RAG 端到端重跑因有效模型凭据不可用而取消；不使用 MockLLM，也不把历史小样本结果当成本次新结果。

本次仅建立可复现基线，不设置硬性质量或性能门槛，不计算会掩盖样本不足的“综合分”。

> 2026-12-07 起评测架构已变更：评测库合并入业务库 `docqa`、评测检索改走业务路径（按 `documents.embedding_profile_id` 解析模型）、配置失效时 fail-fast 停止，详见第 8 节。本节及第 2、4、7 节出现的 `knowledge_eval` 均为变更前的历史记录。

## 2. 实测环境

| 项目 | 配置 |
| --- | --- |
| 日期 | 2026-12-06（Asia/Shanghai） |
| 机器 | macOS arm64 |
| 主进程 | Python 3.14.6，OpenAI Python SDK 2.53.0 |
| TruLens 评审环境 | `backend/.venv-eval`，OpenAI Python SDK 1.109.1 |
| TruLens | 2.17.0；`trulens-providers-openai` 2.17.0 |
| Embedding | `BAAI/bge-m3`，1024 维；进程内 sentence-transformers（CPU），模型与缓存和 Infinity 容器一致 |
| PostgreSQL | `docqa-postgres`，pgvector/pg16，本机端口 55432，容器健康 |
| 检索评测库 | `knowledge_eval` |
| 模型配置来源库 | `docqa` |
| 检索策略 | `dense`、`bm25`、`dense+bm25` |
| 指标截断 | k=10 |
| 单 query 超时 | 30 秒 |
| 预热 | 每种策略 1 条；首次预热时延单列为冷启动 |

生产回答与 TruLens 评审已隔离：主进程沿用生产 OpenAI 2.x，评审子进程使用独立 OpenAI 1.x。模型密钥只通过子进程 stdin 传递，不写入命令行、报告或本文档。

## 3. 自动化测试结果

| 检查 | 结果 |
| --- | --- |
| 系统 Python 全部评测单测 | 83 passed，2 skipped |
| 隔离环境全部评测单测 | 86 passed；2 条 TruLens 上游弃用警告 |
| 真实 TruLens 子进程启动/关闭自检 | 通过；使用无效示例端点但未发起模型请求，SQLite 协议链路可初始化 |
| 后端完整 pytest（简洁输出） | 701 passed，2 skipped |
| 最终完整 `CI= make test`：后端 | 701 passed，2 skipped；app 语句覆盖率 88% |
| 最终完整 `CI= make test`：Playwright | 91 passed，Chromium，1 worker |
| `git diff --check` | 通过 |

第一次直接执行 `make test` 时，后端测试通过，但 Playwright 在启动阶段失败：运行环境注入了 `CI=true`，配置因此禁止复用已经监听 5173 端口的项目 Vite 进程。确认占用者确为本项目前端后，以 `CI=` 清空该环境变量重跑；单独 E2E 和最终完整 `make test` 均通过。这是本地运行环境差异，不是产品测试失败。

TruLens 测试出现 legacy/非 OTEL 模式和 `langchain-community` 弃用警告。真实子进程自检还会打印自定义绑定方法不可序列化提示；当前使用 `FeedbackMode.WITH_APP`，直接适配器评分测试与进程初始化均通过，不依赖 deferred 序列化。当前 2.17 的 `TruVirtual` 选择器仍依赖 legacy 模式，因此本次固定版本并保留警告记录；这些提示没有被当作评测失败或质量 0 分，后续升级 TruLens 时必须重新验证。

## 4. 本次 SciFact 检索实测

### 4.1 数据集与口径

公开数据集：BEIR SciFact。

- 完整语料：5183 条 passage；本次在 Silicon 上以 CPU 编码，全量重建约需 2.5 小时以上，因此使用缩减语料。
- 缩减语料 `scifact-sample400`：包含 20 条 query 的全部 19 个唯一相关文档，加固定随机种子（20261206）抽取的负样本，共 400 条 passage。
- 正式 query：20 条，先过滤为正 qrels，再取前 20 条。
- 20 条 query 均有相关标注，共 22 条正 qrels，平均每条 1.10 个相关文档。
- 检索范围仅限本次 manifest 对应的评测文档，不扫描业务库。
- Recall、Precision、MRR、nDCG 均按 k=10 计算；qrels 仅认可 `score > 0`。
- 每个策略串行执行；超时按超时上限计入总时延，失败不补成质量 0 分。
- P50/P95/P99 是这 20 条 query 的样本统计，不代表大规模生产流量。
- 缩减语料显著少于全量，干扰项更少，指标通常偏乐观；只能在同一缩减集内比较策略，不能与官方 SciFact 全量榜单对比。

### 4.2 实测结果

报告生成时间：2026-12-06T10:59:21Z；配置 `scope=manifest`、`retrieval_top_k=10`、`fused_top_n=10`、`warmup=1`、`batch_size=32`。

| 策略 | Recall@10 | Precision@10 | MRR@10 | nDCG@10 | P50(ms) | P95(ms) | P99(ms) | max(ms) | 成功率 | 超时率 | 空结果率 | 冷启动(ms) | 未映射 | 总耗时(s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| dense | 0.9000 | 0.1000 | 0.7917 | 0.8250 | 103.9 | 121.8 | 151.3 | 158.6 | 100.0% | 0.0% | 0.0% | 14355.8 | 0 | 16.51 |
| bm25 | 0.9000 | 0.1000 | 0.8375 | 0.8456 | 28.3 | 32.3 | 37.8 | 39.1 | 100.0% | 0.0% | 0.0% | 345.4 | 0 | 0.92 |
| dense+bm25 | 0.9500 | 0.1050 | 0.8667 | 0.8382 | 123.0 | 142.3 | 163.7 | 169.1 | 100.0% | 0.0% | 0.0% | 118.4 | 0 | 2.61 |

可观察到的现象：

- 混合检索在 Recall@10 上最高（0.95），MRR@10 也最高（0.8667）；nDCG@10 略低于纯 BM25（0.8382 对 0.8456）。
- 纯 BM25 的中位时延最低（28.3 ms），混合检索因额外融合与 dense 查询编码约为 123.0 ms；dense 的冷启动 14355.8 ms 主要来自预热时首次加载/推理。
- 三个策略均为 20/20 成功，无超时、无空结果、无未映射文档。

原始报告：

- [JSON 报告](../backend/eval-results/scifact-sample400-20261206/report.json)
- [Markdown 报告](../backend/eval-results/scifact-sample400-20261206/report.md)
- TREC run 文件：`backend/eval-results/scifact-sample400-20261206/{dense,bm25,dense-bm25}.trec`

### 4.3 故障、超时与清理记录

- 此前全量 300 query 尝试在 1800 秒外层超时退出，无最终报告，不作为基线。
- 后续 20 query 全量语料尝试在 600 秒外层超时退出，当时仅写入 1157 条向量/BM25 记录，无最终报告。
- 之后全量语料重跑时 Docker Infinity（`docqa-embedding`，镜像 0.0.75）在批量 embedding 中断开连接：宿主健康端点被重置，容器内 7997 端口 `connection refused`，进程卡在预热阶段持续占用约 375% CPU；`docker restart` 与 `docker compose up --force-recreate` 后现象不变。
- 为让进程内 bge-m3 独占 CPU，已在实测前 `docker stop docqa-embedding`（停止时被 SIGKILL，退出码 137，印证其已无响应）。需要恢复时执行 `docker compose up -d embedding` 或 `make start`；恢复后应先人工验证 `/health` 再使用。
- 未完成的尝试在独立评测库中留下 SciFact 文档，已按 `eval://scifact/` 路径限定并复用评测清理函数删除，未触碰业务库或其他评测数据集；最后一次失败运行的残留由入库失败清理自动回收。
- 进程内 bge-m3 实测 16 条 passage 约 29.5 秒（1.85 秒/条）；400 条语料建索引实测 328 秒，向量与 BM25 各 400 条。
- 指标计算依赖 `ir_measures`，它只装在 `backend/.venv-eval`；系统 Python 建完索引后直接算指标会报 `ModuleNotFoundError: No module named 'ir_measures'`。因此最终指标在隔离评测解释器中复用 manifest 计算；检索层不调用 LLM，使用该环境不会引入回答模型的 SDK 版本差异。

复现命令（在 `backend` 目录；先建索引，再复用索引计算指标）：

```bash
# 1) 建索引（系统 Python 或隔离环境均可）
timeout 1200 env PYTHONUNBUFFERED=1 python3 -m eval.cli retrieve \
  --format beir \
  --dataset ../eval_work/public-datasets/scifact-sample400 \
  --with-qrels-only \
  --embedding-provider local --embedding-model BAAI/bge-m3 \
  --k 10 --query-timeout-sec 30 --warmup 1 --save-per-query \
  --output eval-results/scifact-sample400-20261206

# 2) 复用已有 manifest，在装有 ir_measures 的环境计算指标
timeout 1200 env PYTHONUNBUFFERED=1 .venv-eval/bin/python -m eval.cli retrieve \
  --format beir \
  --dataset ../eval_work/public-datasets/scifact-sample400 \
  --with-qrels-only --no-reset \
  --embedding-provider local --embedding-model BAAI/bge-m3 \
  --k 10 --query-timeout-sec 30 --warmup 1 --save-per-query \
  --output eval-results/scifact-sample400-20261206
```

缩减语料由以下规则生成（相关文档全保留，负样本固定种子抽样至 400 条）：

```bash
python3 - <<'PY'
import json, random
from pathlib import Path
from eval.datasets import load_eval_dataset

source = Path("../eval_work/public-datasets/scifact")
target = Path("../eval_work/public-datasets/scifact-sample400")
target.mkdir(parents=True, exist_ok=True)
(target / "qrels").mkdir(exist_ok=True)

dataset = load_eval_dataset("beir", source)
positive = dataset.qrels()
eligible = [q for q in dataset.queries if q.id in positive][:20]
relevant = {doc_id for q in eligible for doc_id in q.relevant}
negatives = [d.id for d in dataset.corpus if d.id not in relevant]
random.Random(20261206).shuffle(negatives)
keep = set(relevant) | set(negatives[: 400 - len(relevant)])

with (target / "corpus.jsonl").open("w", encoding="utf-8") as fh:
    for doc in dataset.corpus:
        if doc.id in keep:
            fh.write(json.dumps({"_id": doc.id, "text": doc.text, "title": ""}, ensure_ascii=False) + "\n")
with (target / "queries.jsonl").open("w", encoding="utf-8") as fh:
    for q in eligible:
        fh.write(json.dumps({"_id": q.id, "text": q.text}, ensure_ascii=False) + "\n")
query_ids = {q.id for q in eligible}
rows = []
with (source / "qrels" / "test.tsv").open(encoding="utf-8") as fh:
    fh.readline()
    for line in fh:
        parts = line.split()
        if len(parts) >= 3 and parts[0] in query_ids and parts[1] in keep and int(parts[2]) > 0:
            rows.append(f"{parts[0]}\t{parts[1]}\t{int(parts[2])}")
with (target / "qrels" / "test.tsv").open("w", encoding="utf-8") as fh:
    fh.write("query-id\tcorpus-id\tscore\n")
    fh.write("\n".join(rows) + "\n")
PY
```

## 5. 真实 RAG 端到端状态

### 5.1 本次未重跑的原因

完整 E2E 套件会重建模型配置；本次测试后默认配置为 `E2E 默认 · DeepSeek / deepseek-chat`，使用测试占位 Key。现有 `OPENAI_API_KEY` 对官方 OpenAI 端点的实际最小请求返回 401，不能用于真实评测。用户确认暂时无法恢复有效真实模型配置，因此本次不执行会产生虚假成功或无效质量分的端到端运行。

这不是用 Mock 绕过：`MockLLMProvider` 在正式 RAG 评测入口中被明确拒绝；本次没有新增端到端成功率、时延或质量结论。

### 5.2 历史小样本，仅作链路参考

此前 `tiny-golden-rag-20261206-validated` 已用真实 `deepseek-flash` 跑通过 2 条语料、2 条 query 的自定义 tiny golden：回答正确性、Groundedness、回答相关性均为 1.0000，成功率为 100%。该结果生成于 2026-12-06 04:47 UTC，样本极小且生成时延属于修正前口径，只用于证明链路曾跑通，不属于本次重跑结果，也不与本次检索指标合并。

历史原始文件：

- [历史 JSON 报告](../backend/eval-results/tiny-golden-rag-20261206-validated/report.json)
- [历史 Markdown 报告](../backend/eval-results/tiny-golden-rag-20261206-validated/report.md)
- 历史 TruLens SQLite：`backend/eval-results/tiny-golden-rag-20261206-validated/trulens.sqlite`

恢复有效模型后，在 `backend` 目录执行以下命令即可重新评测；真实回答由系统 Python 运行，TruLens 评审在隔离子进程中运行：

```bash
timeout 600 env \
  SSL_CERT_FILE="$(python3 -c 'import certifi; print(certifi.where())')" \
  NLTK_DATA=.venv-eval/nltk_data \
  TRULENS_JUDGE_PYTHON=.venv-eval/bin/python \
  python3 -m eval.cli rag \
  --dataset tests/fixtures/eval/tiny_golden.json \
  --no-reset --top-k 5 --query-timeout-sec 120 --warmup 1 \
  --save-per-query \
  --output eval-results/tiny-golden-rag-20261206-rerun
```

## 6. 结果使用限制

- 20 条 query 与 400 条缩减语料只用于小规模基线与回归对比，不能外推到完整 SciFact 300 条 query / 5183 条语料，更不能代表其他领域；缩减语料的干扰项更少，指标通常比全量偏乐观。
- 本次报告不设硬门槛；后续比较必须使用相同语料（含相同负样本抽样）、query、embedding、数据库和 k。
- 时延包含本地 Docker/CPU、网络和模型服务状态影响，不能直接当作生产容量承诺。
- 质量评分失败或缺参考答案时保留 `null` 和错误信息，不补 0；有效评分样本数必须与均值一起阅读。
- 本次没有新的真实端到端质量结果，因此不能据此声称生成质量已提升。

## 7. 小说小规模检索实测（2026-12-07）

### 7.1 背景与变更

用户将向量模型切换为「线上」（阿里云百炼兼容模式），不再使用本地 Infinity 容器中的 `BAAI/bge-m3`。线上检索链路按数据库 `embedding_profiles` 中每条文档的 `embedding_profile_id` 选择模型（建索引见 [documents.py](../backend/app/services/documents.py)、检索 query 向量见 [embedding_plan.py](../backend/app/services/retrieval/embedding_plan.py)），评测 CLI 原先只读取 `.env` 中的全局 provider，会与线上模型不一致。

为此给评测 CLI 增加 `--embedding-profile`：

- `default` 读取 `docqa` 库中 `is_default=true` 的词嵌入配置，解密其 API Key，用同一模型建索引与生成 query 向量；
- 没有默认配置、Key 失效或端点报错时直接停止，不降级成其他模型；
- manifest 记录 `embedding_profile_id`，换配置会拒绝复用旧索引，避免用错模型的旧向量冒充。

> 记录一次阻塞：首次尝试时默认配置「阿里云 3 / text-embedding-v4」的 Key 只有 13 字符，DashScope 返回 401；按上述规则评测在预检阶段停止。用户随后删除无效配置并把可用的「阿里云 / qwen3.7-text-embedding」设为默认，本次实测即基于该默认配置。

### 7.2 数据集

公有领域英文小说，BEIR 格式，目录 `backend/eval_work/public-datasets/novel-smoke-20261207`：

| 小说 | 来源 | 正文字符 | chunks |
| --- | --- | ---: | ---: |
| Pride and Prejudice | Gutenberg #1342 | 728,713 | 2,005 |
| Frankenstein | Gutenberg #84 | 419,336 | 1,162 |

- 切块用 `app.services.chunker.TextChunker(500, 50)`，共 3167 条 passage。
- 24 条 query（每本 12 条），由真实 `deepseek-flash` 基于单条 chunk 生成，该 chunk 记为唯一正相关文档。
- **qrels 为 LLM 合成**：每条 query 只有 1 个相关文档，且 query 与正样本源自同一段落，任务难度低于真实用户提问，指标偏乐观，仅用于小规模回归，不能与公开榜单对比。
- 数据集元信息见 [metadata.json](../backend/eval_work/public-datasets/novel-smoke-20261207/metadata.json)。

### 7.3 环境

| 项目 | 配置 |
| --- | --- |
| 日期 | 2026-12-07（Asia/Shanghai） |
| Embedding | 默认词嵌入配置「阿里云 / qwen3.7-text-embedding」，1024 维，DashScope 兼容模式 `https://dashscope.aliyuncs.com/compatible-mode/v1` |
| 评测库 | `knowledge_eval`（vector 列 `vector(1024)`，与模型维度一致） |
| 检索策略 | `dense`、`bm25`、`dense+bm25` |
| 指标截断 | k=10 |
| 单 query 超时 | 60 秒 |
| 预热 | 每种策略 1 条；首次预热单列冷启动 |
| 执行解释器 | `backend/.venv-eval`（含 `ir_measures`） |

复现命令（在 `backend` 目录）：

```bash
timeout 1800 .venv-eval/bin/python -m eval.cli retrieve \
  --format beir \
  --dataset eval_work/public-datasets/novel-smoke-20261207 \
  --embedding-profile default \
  --strategies dense,bm25,dense+bm25 \
  --k 10 --warmup 1 --query-timeout-sec 60 \
  --with-qrels-only --save-per-query \
  --output eval-results/novel-smoke-20261207
```

### 7.4 实测结果

报告生成时间：2026-12-07T10:13:41Z。建索引 3167 条 passage 耗时 304.72 秒（约 0.096 秒/条），相比 12-06 进程内 bge-m3 的 ~1.85 秒/条快约一个数量级。

| 策略 | Recall@10 | Precision@10 | MRR@10 | nDCG@10 | P50(ms) | P95(ms) | P99(ms) | max(ms) | 成功率 | 超时率 | 空结果率 | 冷启动(ms) | 总耗时(s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| dense | 0.8750 | 0.0875 | 0.7500 | 0.7812 | 273.9 | 360.4 | 366.2 | 366.6 | 100.0% | 0.0% | 0.0% | 240.4 | 7.06 |
| bm25 | 1.0000 | 0.1000 | 0.9101 | 0.9313 | 83.3 | 230.1 | 344.0 | 370.8 | 100.0% | 0.0% | 0.0% | 104.3 | 2.58 |
| dense+bm25 | 1.0000 | 0.1000 | 0.8833 | 0.8963 | 294.0 | 409.2 | 430.3 | 433.3 | 100.0% | 0.0% | 0.0% | 479.5 | 7.84 |

可观察到的现象：

- 24 条 query 中，纯 dense 有 3 条未把正样本排进 top10（Recall@10=0.875），BM25 与混合检索均全部命中。
- BM25 在该合成集上 MRR/nDCG 最高，说明这些基于段落实体提问的 query 词面匹配很强；dense 与混合的 MRR 略低，但仍有 0.75/0.88。
- 时延：BM25 中位 83ms 最低，dense 274ms（含远端 embedding 网络往返），混合 294ms；三策略无超时、无空结果、无未映射文档。

原始报告：

- [JSON 报告](../backend/eval-results/novel-smoke-20261207/report.json)（含逐 query 排序）
- [Markdown 报告](../backend/eval-results/novel-smoke-20261207/report.md)
- TREC run 文件：`backend/eval-results/novel-smoke-20261207/{dense,bm25,dense-bm25}.trec`

### 7.5 本次限制

- 仅 24 条 query、1 相关文档/query，且 query 由 LLM 从正样本段落生成，任务偏易，不能代表真实小说问答质量，也不能与 NovelQA 等榜单对比。
- 默认模型是 `qwen3.7-text-embedding`（非此前的 text-embedding-v4）；线上不同文档可能用不同 profile 建索引，跨模型向量不兼容，检索时按文档的 `embedding_profile_id` 分组编码已由 [embedding_plan.py](../backend/app/services/retrieval/embedding_plan.py) 处理，本次评测只使用单一配置。
- 未执行真实 RAG 端到端评测（回答生成 + TruLens 评审）；本节只覆盖检索层。
- 时延受远端 DashScope 服务与本地网络状态影响，不是生产容量承诺。

## 8. 评测架构变更：合并入业务库 + 模型一致性保证（2026-12-07）

### 8.1 背景

此前评测使用独立库 `knowledge_eval`，并通过注入固定 provider（`_fixed_plan`）生成 query 向量，**绕过了业务代码路径**。其后果：

- 评测文档在评测库中 `embedding_profile_id` 为空，评测检索不读取 `documents.embedding_profile_id`，无法验证「建索引与检索用同一模型」这条核心保证；
- 评测库的 `embedding_profiles` 为空（业务配置在 `docqa`），形成覆盖盲区，配置失效也不会暴露。

### 8.2 变更内容

1. **废弃独立评测库**：`knowledge_eval` 已删除；评测直接入库业务库 `docqa`，CLI `--postgres-db` 默认值改为 `docqa`，并移除了「库名需含 eval」的过时守卫（`--allow-non-eval-db` flag 一并删除）。
2. **`documents.source` 隔离**：新增 `source` 列（`VARCHAR(20) NOT NULL DEFAULT 'user'`，带索引），由 `init_db()` 内联迁移 `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` 补齐，存量行回填为 `user`：
   - 业务上传/重建的文档写 `source='user'`；
   - 评测入库的文档写 `source='eval'`，并写入 `embedding_profile_id` 与 `embedding_model`。
3. **前台隔离**：`list_documents`（列表与计数）与聊天检索的 `_filter_ready_document_ids` 均过滤 `source='user'`。评测文档不会出现在书架，也不会被用户会话检索到——即使前端误传评测文档 id，也会被二次过滤。
4. **评测检索走业务路径**：去掉固定 provider 注入，评测 dense 检索调用 `resolve_query_embedding_plan(document_ids)`，按每条文档存储的 `embedding_profile_id` 解析模型并分组编码 query 向量，与建索引时一致；同模型余弦探针 ≈1.0。
5. **配置失效立即停止（strict fail-fast）**：评测以 `strict=True` 调用计划解析；当某文档的 profile 不存在或不可用时，抛 `EmbeddingProfileResolutionError`，`run_queries` 在通用异常捕获前重新抛出，CLI 捕获后打印明确错误并以退出码 2 终止整次评测。不会静默降级到其他模型，也不会用错模型的旧向量冒充结果。非 strict（业务在线路径）仍保留「跳过 + BM25 兜底」，避免单个失效 profile 拖垮整个会话。
6. **评测清理只动 `source='eval'`**：`delete_eval_documents` 先用 `id IN (...) AND source='eval'` 确认待删 id 确属评测文档，再删除对应行与向量，避免误删业务数据、防止 manifest 损坏。

> 低优先级遗留：`_vector_dim()` 目前读全局 provider 的维度（1024），当前所有 profile 均为 1024 维所以结果正确，但维度的真值来源应是各 profile 本身；未在本次修改。

### 8.3 端到端验证（2026-12-07）

在业务库 `docqa` 上用 `tests/fixtures/eval/tiny_beir` 实跑 `--embedding-profile default`：

- 入库 3 篇文档，`source='eval'` 且 `embedding_profile_id` 均为默认配置 `bdecf2e4`（阿里云 qwen3.7-text-embedding，1024 维），`embedding_model` 同步写入；业务文档（id 147/712，`source='user'`）数量与字段均不受影响；
- dense 检索 Recall@10=1.0，证明 query 向量与建索引向量来自同一模型；
- 篡改其中一篇评测文档的 `embedding_profile_id` 为不存在的 UUID 后重跑 `--no-reset`，评测在检索阶段停止，退出码 2，stderr 给出「配置已不存在或不可用」提示，未生成报告；恢复后正常；
- 验证完成后按 `source='eval'` 清理了验证语料，业务库恢复为仅含业务文档。

回归：`CI= make test` 全绿（后端 pytest 770 passed / 2 skipped；Playwright 105 passed）。新增单测覆盖 `source` 字段写入、strict 抛错行为与 CLI 退出码。

### 8.4 全部评测命令实测（2026-12-07）

迁移后逐条跑通 `Makefile` 里的 5 个评测目标，期间修复 3 个真实缺陷：

| 目标 | 结果 |
| --- | --- |
| `make eval-smoke` | 94 passed；tiny_beir dry-run 校验通过 |
| `make eval-retrieval` | novel-smoke 3167 chunks 入库 `docqa`，建索引 334 秒；三策略指标见下 |
| `make eval-rag` | 真实 `deepseek-flash`，2 条 query 全部成功，质量三项 1.0000 |
| `make eval-db` | 通过（修复端口回落问题后） |
| `make eval-prepare-hf` | `BeIR/scifact` 导出 5183 corpus / 1109 queries |

检索指标（`eval-results/novel-smoke-20261207-docqa`）：

| 策略 | Recall@10 | MRR@10 | nDCG@10 | P50(ms) |
| --- | ---: | ---: | ---: | ---: |
| dense | 0.8750 | 0.7500 | 0.7812 | 278.7 |
| bm25 | 1.0000 | 0.9101 | 0.9313 | 88.5 |
| dense+bm25 | 1.0000 | 0.8833 | 0.8963 | 293.6 |

三项指标与 7.4 节在 `knowledge_eval` 上的历史结果**逐位一致**，说明换库不改变检索行为。

RAG 端到端（`eval-results/tiny-golden-rag-docqa-20261207`）：回答正确性 / Groundedness / 回答相关性均为 1.0000（各有 2 个有效样本），成功率 100%，总时延 P50 5746 ms、检索 P50 4894 ms、生成 P50 852 ms。样本极小，仅证明链路可用。

本轮修复的缺陷：

1. **`rag` 子命令缺 `--embedding-profile`**：此前 RAG 评测建索引时不写 `embedding_profile_id`，评测文档的 profile 为空，检索无法解析同款模型。现与 `retrieve` 对齐，支持指定配置并写入文档与报告。
2. **`init-db` 忽略 `.env` 连接信息**：未显式传参时回落到 `localhost:5432`，而容器映射在 55432，命令直接失败。现未传参时取 `settings` 值。
3. **`prepare-hf` 不支持 BEIR 官方布局**：`BeIR/scifact` 是 `corpus`/`queries` 两个 config 加独立 `BeIR/scifact-qrels` 数据集，旧实现只加载单个 config 且 `queries` 分片因带 `title` 列被误判成 corpus。现按分片名优先分类，并新增 `--qrels-name` 指定独立 qrels 数据集。

回归：`CI= make test` 全绿（后端 776 passed / 2 skipped，Playwright 105 passed）。
