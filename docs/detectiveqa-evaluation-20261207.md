# DetectiveQA 接入与调优实测记录（始于 2026-12-07）

> **本文档是持续追加的历史追踪记录，不是一次性报告。**
>
> - 每次新的评测 / 调优在文末追加新章节（编号递增），**已写入的历史数字一律不修改**；若后续结论推翻了前面某条判断，在新章节里明确标注「推翻第 N 节结论」，并保留原章节。
> - 头部索引表只追加行，便于快速定位版本与对应章节。
> - 所有指标均来自该章节记录的实测运行，不补算、不估算；报告产物目录写在对应章节里可复核。

## 版本索引

| 版本 | 日期 | 章节 | 内容 | 关键结论 |
| --- | --- | --- | --- | --- |
| v1 | 2026-12-07 | 第 1~9 节 | 数据集接入、15 本 / 104 题基线与复现命令 | dense 明显优于 bm25（R@10 0.092 vs 0.040），top-5 预算下 80% 题目无证据进上下文 |
| v2 | 2026-12-08 | 第 10 节 | P0–P2 检索参数与融合调整的分段实测 | 只有 bm25 降权真正提分（hit@10 0.298→0.375）；预算放到 20 段后 hit@20=0.442；邻域扩展被数据否决 |
| v3 | 2026-12-08 | 第 11 节 | 评测补上重排环节 + 接入 cross-encoder 的三组 A/B | 重排把首位命中题从 6 道提到 19 道（MRR 翻倍）；候选池 20→50 再提召回；CPU 推理延迟是落地瓶颈 |

## 1. 目的与结论

把公开推理问答数据集 [DetectiveQA](https://huggingface.co/datasets/Phospheneser/DetectiveQA) 接入本仓库的离线评测框架，作为后续检索 / RAG 算法改善的参考基线。本记录只陈述本次实测事实，不含端到端问答准确率（默认模型凭据为占位值，未跑通 LLM 调用）。

核心结论：

1. **可以接入**，且接入成本低：数据集自带段落级证据位置标注（`clue_position` / `answer_position`），qrels 可直接由标注推导，无需额外人工标注。
2. **必须给评测框架加「每题限定检索范围」能力**：一个数据集装多本书时，若不限定每题只在自己那本书里检索，会变成跨 15 本书找证据，指标无意义。本次已在 `EvalQuery.scope` 上实现。
3. **当前检索系统在这类任务上瓶颈明确**：题面是全书级推理问句，与正文几乎无词面重合。dense 语义检索明显优于 bm25，但 top-10 里 65/104 题零命中；召回随 k 放大持续上升（dense R@10=0.092 → R@100=0.272），说明证据能被识别、只是排序靠后——线上默认 `retrieval_top_k=5` + `RETRIEVAL_SCORE_THRESHOLD=0.5` 是当前主要损耗点。

## 2. 实测环境

| 项目 | 配置 |
| --- | --- |
| 日期 | 2026-12-07（Asia/Shanghai） |
| 评测库 | PostgreSQL `docqa`（`docqa-postgres`，pgvector/pg16，本机 55432） |
| Embedding | `qwen3.7-text-embedding`，1024 维，HTTP 远端（配置 id `bdecf2e4-...`，来自库 `docqa`） |
| 评测环境 | `backend/.venv-eval` |
| 检索策略 | `dense`、`bm25`、`dense+bm25` |
| 单 query 超时 | 60 秒；预热 1 条 |
| 建索引耗时 | 41,493 段落 / 2,632.93 秒（约 44 分钟，含远端 embedding 调用） |

## 3. 数据集与口径

### 3.1 数据集概况（实测统计，非论文转述）

- 来源：HuggingFace `Phospheneser/DetectiveQA`，公开免登录；标注 apache-2.0，正文为受版权保护作品的译本/机翻，仅限本地学术非商业用途。
- 规模：62 本小说，中英双语**完全对应**（逐本题数一致，共 23 本人工标注 / 149 题；含 AI 辅助标注合计 62 本 / 434 题，去重后按每本一套算）。
- 单本体量：英文中位 37.7 万字符、中文中位约 13.4 万字；段落 1,776~5,367，中位 2,670；每本 5~10 题，中位 7 题。

### 3.2 本次评测子集

按「人工标注、题量从多到少」挑选，累计达到 100 题即停，**最终 15 本 / 104 题 / 41,493 段落语料 / 662 条证据标注**，平均每题 6.37 个证据段：

| 小说 | 题数 | 段落数 |
| --- | ---: | ---: |
| 203 牙医谋杀案 | 10 | 2,504 |
| 198 ABC谋杀案 | 9 | 2,998 |
| 209 | 8 | 2,989 |
| 27 / 118 / 137 / 241 / 252 | 各 7 | 2,938 / 2,884 / 2,734 / 3,271 / 2,714 |
| 121 / 124 / 126 / 128 / 134 / 136 / 140 | 各 6 | 2,586 / 3,276 / 2,339 / 2,218 / 2,958 / 2,819 / 2,265 |

### 3.3 数据口径与对齐方式

- **语料粒度 = 段落**：按正文 `[n]` 标记切分（中文有跨行段落，按换行切会错位；英文恰好一行一段）。一个段落 = 一个 document = 一个 chunk，不做二次切块，因此检索粒度与标注粒度一一对应。
- **qrels**：`clue_position`（去掉 `-1` 推理步）∪ `answer_position`，1-based 段落号 → corpus id `{novel_id}-p{段落号}`。
- **检索范围**：每条 query 带 `scope_ids` = 该书全部段落 id，检索时只在该书范围内搜索，避免跨书干扰。
- **query 形态**：本次为 `retrieval` 模式（只用问题文本）。另有 `rag` 模式（问题 + 选项 + 只答字母指令）尚未实测，需先把默认模型换成有效配置。

## 4. 框架接入改造

为支持「多书数据集、每题按书限定范围」，对评测框架做了最小改动：

| 文件 | 改动 |
| --- | --- |
| [backend/eval/datasets.py](../backend/eval/datasets.py) | `EvalQuery` 新增 `scope` 字段；golden 加载器解析 `scope_ids`；`validate()` 校验 scope 引用的文档必须存在 |
| [backend/eval/runner.py](../backend/eval/runner.py) | `run_queries` 按每条 query 的 scope 收窄 `document_ids` |
| [backend/eval/rag_runner.py](../backend/eval/rag_runner.py) | RAG 端到端同样按题限定范围，`evaluate_rag_dataset` 新增 `external_to_document` 参数 |
| [backend/eval/cli.py](../backend/eval/cli.py) | 把 `external_to_document` 透传给 RAG 评测 |
| [backend/eval/detectiveqa.py](../backend/eval/detectiveqa.py) | 新增转换器：`--novel-ids` / `--target-questions`（自动按题量挑人工标注小说）、多书合并并给每题写 `scope_ids` |

新增 3 条单测覆盖 scope 解析、非法 scope 报错、检索范围收窄；`tests/test_eval_datasets.py`、`test_eval_runner.py`、`test_eval_rag_runner.py` 共 46 passed。

## 5. 实测结果

两次运行共用同一索引：`k=10` 与 `k=100`（后者用 `--no-reset` 复用索引，不重复建索引）。报告产物：

- `backend/eval-results/detectiveqa-zh-15books-20261207/`（k=10，含逐 query 排序）
- `backend/eval-results/detectiveqa-zh-15books-k100-20261207/`（k=100）

### 5.1 召回曲线（由 k=100 逐 query 排序重算）

| 策略 | R@10 | R@20 | R@50 | R@100 | MRR@100 | top-10 零命中 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| **dense** | **0.0917** | 0.1119 | 0.1952 | 0.2718 | 0.1373 | 65 / 104 |
| bm25 | 0.0399 | 0.0695 | 0.1466 | 0.2389 | 0.0596 | 87 / 104 |
| dense+bm25 | 0.0679 | 0.1086 | 0.1981 | 0.2749 | 0.1154 | 73 / 104 |

k=10 报告的延迟：dense P50=304 ms / P95=379 ms；bm25 P50=58 ms；混合 P50=311 ms。三种策略成功率均 100%、未映射 0、超时 0。

### 5.2 逐书 dense Recall@50（高 → 低）

| 小说 | 题数 | dense R@50 |
| --- | ---: | ---: |
| 128 | 6 | 0.267 |
| 203 | 10 | 0.243 |
| 140 | 6 | 0.242 |
| 209 | 8 | 0.236 |
| 137 | 7 | 0.233 |
| 27 | 7 | 0.206 |
| 134 | 6 | 0.206 |
| 198 | 9 | 0.205 |
| 121 | 6 | 0.200 |
| 126 | 6 | 0.199 |
| 124 | 6 | 0.189 |
| 136 | 6 | 0.158 |
| 241 | 7 | 0.147 |
| 252 | 7 | 0.140 |
| 118 | 7 | 0.042 |

## 6. 数据质量发现

1. **中英双语逐本题数完全一致**（23 本 / 149 题）。英文正文与题目均为机翻，存在 `Polo`/`Poirot` 这类翻译噪声；中文是原始标注语言，优先用中文。
2. **上游数据缺陷**：`anno_data_zh/human_anno/149.json` 内容实际是 117 号书的标注（重复）。转换器会告警并跳过，不把它当独立小说计数。注意 `num_paragraphs` 在 142、151 两本书的 human 与 AI 标注间也不一致，对齐以实际解析段落数为准，不做硬校验。
3. **118 号书全策略低分是真难题，不是数据 bug**：核对了它的 qrels 与正文，证据段落与题目对齐正确（如问「罗萨琳有过农场生活」，证据段是「牧场的小母牛」「讲起农场里的事」）。它低分是因为题面措辞与正文词面零重合，纯语义也排不进前面——这正是该数据集区分「词法检索无效」的典型样本。

## 7. 分析

- **dense 显著优于 bm25，且优势随 k 放大**：题面是改写过的推理问句，和正文无词面重合，bm25 在 87/104 题的 top-10 里完全捞不到证据。这印证了该数据集是「语义密集型」任务，词法检索基本失效。
- **混合反而不如纯 dense**：R@100 与 dense 持平（0.275），但 R@10 / MRR 更低，说明 bm25 在这里是噪声，稀释了 dense 的好排序。当前 `app/services/retrieval` 的融合权重在这种语料上需要重新调。
- **召回随 k 增长快**：dense R@10=0.092 → R@100=0.272，涨近 3 倍。证据段能被语义模型「识别」，只是排序靠后。线上默认 `retrieval_top_k=5` + `RETRIEVAL_SCORE_THRESHOLD=0.5` 会把这些已识别的证据再砍掉一截，是当前端到端准确率的首要损耗点。
- **评测粒度比线上更苛刻**：本记录按「一段 = 一文档」评测（平均 ~143 字符），线上是 500 字 chunk。同等 top_k 下，更细的粒度会进一步降低命中率，所以这些数字是「段落级压力上限」，不能直接等价为线上 RAG 的表现。

## 8. 复现命令

在 `backend` 目录下执行：

```bash
# 1) 生成数据集（自动按题量挑中文人工标注小说，累计达 100 题；首次会下载正文与标注，缓存到 eval_work/）
python3 -m eval.detectiveqa --lang zh --mode retrieval --target-questions 100

# 2) 建索引并跑 k=10 检索评测（约 44 分钟，含远端 embedding）
.venv-eval/bin/python -m eval.cli retrieve --format golden \
  --dataset eval_work/public-datasets/detectiveqa-zh-retrieval-15books.json \
  --embedding-profile default --strategies dense,bm25,dense+bm25 \
  --k 10 --warmup 1 --query-timeout-sec 60 --save-per-query \
  --output eval-results/detectiveqa-zh-15books-20261207

# 3) 复用索引跑 k=100（不重复建索引，1~2 分钟）
.venv-eval/bin/python -m eval.cli retrieve --format golden \
  --dataset eval_work/public-datasets/detectiveqa-zh-retrieval-15books.json \
  --embedding-profile default --strategies dense,bm25,dense+bm25 \
  --k 100 --no-reset --warmup 1 --query-timeout-sec 60 --save-per-query \
  --output eval-results/detectiveqa-zh-15books-k100-20261207
```

`detectiveqa.py` 用法补充：

- 单本：`python3 -m eval.detectiveqa --novel-id 117 --lang zh`
- 指定书：`--novel-ids 203,198,209`
- 换 query 形态：`--mode rag`（问题 + 选项 + 只答字母指令），用于端到端问答准确率评测

## 9. 后续改善参考（待办）

按预期收益排序：

1. **对齐线上 chunk 粒度重评**：把相邻段落合并成 500 字块，再把证据段落映射到块，看召回回升幅度——判断瓶颈是「检索粒度」还是「架构」。
2. **放宽 top_k / 阈值跑端到端**：把 `top_k` 调到 20、关闭 0.5 分数阈值，跑 104 道选择题准确率，区分「检索不够」还是「拿到证据但答不对」。前提：先把默认模型配置换成有效凭据（当前是占位 Key，会 401）。
3. **融合策略重调**：在该语料上验证 bm25 是否应降权或改为「dense 召回不足时才补充」。
4. **证据循环 / 图检索对比**：该数据集的「分散证据 + 多跳」特征，正好用来验证 `app/services/retrieval` 下 graph 与 evidence 循环是否比纯 dense 有增益。
5. **扩大样本**：用全部 23 本人工标注（149 题）或 62 本全量（434 题）重跑，降低单本噪声。全量建索引约 4~5 小时。

## 10. 参数与融合改动实测（2026-12-08）

按第 9 节的待办 2、3 落地了 P0–P2 三处改动，逐项实测。所有对比使用同一索引（`--no-reset`）、同一 15 本 / 104 题数据集、`dense+bm25` 策略组合，唯一变量为下表「配置」。

### 10.1 改动清单

| 阶段 | 改动 | 文件 |
| --- | --- | --- |
| P0 | `retrieval_top_k` 5→20、`retrieval_fused_top_n` 5→20 | [config.py](../backend/app/core/config.py) |
| P1 | 新增 `retrieval_bm25_weight=0.5`，RRF 融合时 bm25 降权 | [config.py](../backend/app/core/config.py)、[pipeline.py](../backend/app/services/retrieval/pipeline.py) |
| P2 | 新增 `retrieval_final_top_n=10`，重排后收口进证据包条数（召回池与上下文条数解耦） | 同上 + [runner.py](../backend/eval/runner.py)、[cli.py](../backend/eval/cli.py)（评测支持 `--final-top-n`） |

### 10.2 分段归因（k=10 口径，同一截断预算）

| 阶段 | 配置 | hit@10 | Recall@10 | MRR@10 | nDCG@10 |
| --- | --- | ---: | ---: | ---: | ---: |
| 原始 | top10/fused10/bm25=1.0 | 0.298 | 0.0679 | 0.1154 | 0.0483 |
| P0 | top20/fused20/bm25=1.0 | 0.298 | 0.0679 | 0.0938 | 0.0483 |
| P1 | +bm25=0.5 | **0.375** | **0.0917** | **0.1248** | **0.0726** |
| P2 | +final=10 | 0.375 | 0.0917 | 0.1248 | 0.0726 |

- **P0 单独无收益，MRR 甚至下降**（0.1154→0.0938）：召回池从 10 扩到 20 后，bm25 的更多噪声候选进入 RRF 前列，而重排缺位无法把它们筛掉。P0 的价值是给 P1/P2 提供候选池，不是自身提分。
- **P1 是唯一带来指标提升的改动**：hit@10 +7.7pp（+26%）、Recall@10 +35%、MRR +26%、nDCG@10 +50%。降权后混合策略的前 10 完全对齐纯 dense（0.0917/0.1248），bm25 只在 dense 缺位时补充。
- **P2 指标零变化**：`final_top_n=10` 与 k=10 同口径，截断不改变前 10；其收益是把进 prompt 的条数从 20 收口到 10（token 减半），同时保留 20 条召回池供重排筛选。

### 10.3 上下文预算与命中率

| 预算 | 配置 | hit@k | Recall@k | MRR@k |
| --- | --- | ---: | ---: | ---: |
| 5 段 | 原始 top5/fused5/bm25=1.0 | 0.144 | 0.0282 | 0.0798 |
| 5 段 | 最终 top20/fused20/bm25=0.5/final10 | **0.202** | **0.0395** | **0.1014** |
| 10 段 | 最终 | 0.375 | 0.0917 | 0.1248 |
| 20 段 | 最终（final=20） | **0.442** | 0.1119 | 0.1290 |

同 5 段预算下：hit@5 +40%、Recall@5 +40%、MRR +27%。预算从 5 段放到 20 段后 hit 从 0.144 到 0.442（3.1 倍），这是本数据集上最大的单一项收益。

延迟：dense 主导的 P50 稳定在 300~320 ms；P95 由 462 ms 升至 534~554 ms（每路召回深度 5→20、融合候选变多），仍在可接受范围。

### 10.4 被数据否决的方案：邻域扩展

原计划「命中段落 ±W 邻域」在同预算下并不成立。按「固定上下文预算、邻域去重后填满」模拟：

| 预算 | W=0 | W=±1 | W=±2 |
| --- | ---: | ---: | ---: |
| 10 段 | **0.375** | 0.298 | 0.288 |
| 20 段 | 0.442 | **0.471** | 0.423 |
| 30 段 | **0.519** | 0.548 | 0.490 |

固定预算下扩展会牺牲位置多样性（证据跨度中位 696 段，以分散为主），仅 20/30 段预算 + ±1 有 +3pp 微增益。**结论：不做检索后邻域扩展**；若要覆盖「跨段叙述被切断」的问题，应改索引粒度为块（第 9 节待办 1），而不是在检索后拼邻域。

### 10.5 验证

- 全量后端单测：781 passed，2 skipped
- `ruff check app eval tests`：All checks passed
- 评测产物：`backend/eval-results/p0-baseline-k5-20261208/`、`p0-only-k10-20261208/`、`p1-only-k10-20261208/`、`p2-final10-k10-20261208/`、`final-k5-20261208/`、`p1-bm25weight-k20-20261208/`

### 10.6 与第 9 节待办的关系

| 第 9 节待办 | 状态 |
| --- | --- |
| 1. 对齐线上 chunk 粒度（块化）重评 | 未做 |
| 2. 放宽 top_k / 阈值跑端到端 | 检索侧已完成（top_k 5→20）；端到端仍未跑（模型凭据仍为占位） |
| 3. 融合策略重调 | 已完成（bm25 降权 0.5） |
| 4. 证据循环 / 图检索对比 | 未做 |
| 5. 扩大样本（23 本 / 62 本） | 未做 |

## 11. 重排环节接入与 cross-encoder A/B（2026-12-08）

### 11.1 背景：原评测链路不含重排

- `eval.cli retrieve` 使用 `PassThroughReranker`，指标只反映召回质量；`eval.cli rag` 虽走真实 LLM 重排，但只产 TruLens 答案分，且需要有效模型 Key。
- 本次让检索评测支持注入重排器（`--rerank {none,llm,cross-encoder}`），并新增本地 cross-encoder 实现，使重排收益可离线量化。

### 11.2 改动清单

| 改动 | 文件 |
| --- | --- |
| `build_eval_pipeline` / `evaluate_dataset` 支持注入 `reranker`（缺省仍直通，历史口径不变） | [runner.py](../backend/eval/runner.py) |
| 新增 `--rerank {none,llm,cross-encoder}`，报告 config 记录该字段 | [cli.py](../backend/eval/cli.py) |
| 新增 `CrossEncoderReranker`：lazy 加载、强制 CPU、异常直通、与 LLM 重排同接口 | [cross_encoder.py](../backend/app/services/retrieval/cross_encoder.py) |
| 新增配置 `retrieval_reranker_model=BAAI/bge-reranker-v2-m3` | [config.py](../backend/app/core/config.py) |
| 新增 10 条单测（4 条链路 + 6 条重排器行为） | [test_eval_rerank.py](../backend/tests/test_eval_rerank.py)、[test_cross_encoder_reranker.py](../backend/tests/test_cross_encoder_reranker.py) |

### 11.3 三组 A/B 结果

同一索引、同一 104 题、`dense+bm25`、`k=10`、`final_top_n=10`，唯一变量为候选池与重排方式。

| 组 | 候选池 | 重排 | hit@10 | R@10 | MRR@10 | nDCG@10 | top3 命中题 | 首位命中题 | 平均首位次 | P50 |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A | 20 | 无 | 0.375 | 0.0917 | 0.1248 | 0.0726 | 14/104 | 6/104 | 5.08 | 306 ms |
| B | 20 | cross-encoder | 0.365 | 0.0938 | 0.2212 | 0.1041 | 27/104 | 17/104 | 3.00 | 4490 ms |
| C | 50 | cross-encoder | **0.442** | **0.1134** | **0.2556** | **0.1216** | **31/104** | **19/104** | 3.26 | 9242 ms |

- **B vs A（只加重排）**：召回基本不变（hit@10 0.375→0.365），但 MRR +77%、首位命中 6→17、top3 命中 14→27。重排的价值是**把已有证据排到最前**，不是创造召回——对 RAG 这比召回率更值钱。
- **C vs B（候选池 20→50）**：hit@10 +7.7pp、R@10 +21%、MRR +16%。扩池的收益在重排把序排准之后才真正兑现。
- **C vs A（总体）**：R@10 +24%、MRR +105%、nDCG +68%、首位命中 6→19（3.2 倍）、top3 命中 14→31（2.2 倍）。

### 11.4 代价与落地判断

CPU（Apple Silicon，强制 CPU 规避 MPS 崩溃）实测：2 对推理 0.23 s，20 条候选约 4.5 s/题，50 条候选约 9.2 s/题，P99 达 26.7 s。**该延迟不能进线上对话路径**。

| 方案 | 适用 | 说明 |
| --- | --- | --- |
| cross-encoder 本地 CPU | **仅评测/离线** | 本次用法；用于确定候选池 K 与重排收益，不进线上 |
| cross-encoder GPU | 线上可选 | 需 GPU 资源，未验证 |
| 重排 API（如 DashScope gte-rerank） | 线上可选 | 无本地算力负担，按次计费，未验证 |
| 维持 LLM 重排 | 不推荐 | 当前默认模型为占位 Key，会静默直通；且候选池上限受 prompt 长度约束 |

**当前结论：方向已被数据证实（重排 + 扩池有效），但线上启用前必须先解决推理成本。** 代码已具备能力，默认配置未改（`--rerank` 默认 `none`，线上仍走原 LLM 重排路径）。

### 11.5 验证与产物

- 全量后端单测 791 passed / 2 skipped；`ruff check app eval tests` 全通过
- 评测产物：`backend/eval-results/ce-k20-k10-20261208/`、`ce-k50-k10-20261208/`（含逐 query 排序与延迟分布）
