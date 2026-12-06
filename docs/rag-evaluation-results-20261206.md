# RAG 质量与性能实测记录（2026-12-06）

## 1. 结论与范围

本次记录区分三类事实，避免把自动化测试、真实检索和历史端到端结果混为一谈：

1. 自动化回归已完成，最终完整 `make test` 通过。
2. 真实 SciFact 检索评测使用 `BAAI/bge-m3` 和独立 PostgreSQL 评测库，不使用 Mock embedding；因 Docker Infinity 服务故障，改用进程内同一模型，并对语料做了有记录的缩减。
3. 本次真实 RAG 端到端重跑因有效模型凭据不可用而取消；不使用 MockLLM，也不把历史小样本结果当成本次新结果。

本次仅建立可复现基线，不设置硬性质量或性能门槛，不计算会掩盖样本不足的“综合分”。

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
