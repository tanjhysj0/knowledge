"""评测报告输出：控制台汇总、JSON、Markdown 与 TREC run 文件。"""
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from eval.rag_runner import RagRunResult
from eval.runner import StrategyRun
from eval.timing import summarize_latency


@dataclass
class EvalReport:
    """一次检索评测的完整报告。"""

    dataset: str
    corpus_count: int
    query_count: int
    evaluated_query_count: int
    k: int
    embedding_provider: str
    embedding_model: str
    db_name: str
    strategies: Dict[str, StrategyRun]
    config: Dict[str, Any] = field(default_factory=dict)
    generated_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def to_dict(self, save_per_query: bool = False) -> Dict[str, Any]:
        strategies: Dict[str, Any] = {}
        for name, run in self.strategies.items():
            payload: Dict[str, Any] = {
                "strategies": run.strategies,
                "metrics": run.summary.to_dict(),
                "latency": run.latency.to_dict(),
                "reliability": run.reliability.to_dict(),
                "cold_start_ms": run.cold_start_ms,
                "elapsed_sec": run.elapsed_sec,
                "unmapped": run.unmapped,
            }
            if save_per_query:
                payload["per_query"] = {
                    query_id: [
                        {"doc_id": doc_id, "score": score}
                        for doc_id, score in ranked
                    ]
                    for query_id, ranked in run.ranked.items()
                }
                payload["measurements"] = {
                    query_id: record.to_dict()
                    for query_id, record in run.records.items()
                }
            strategies[name] = payload
        return {
            "schema_version": 2,
            "dataset": self.dataset,
            "corpus_count": self.corpus_count,
            "query_count": self.query_count,
            "evaluated_query_count": self.evaluated_query_count,
            "k": self.k,
            "embedding_provider": self.embedding_provider,
            "embedding_model": self.embedding_model,
            "db_name": self.db_name,
            "strategies": strategies,
            "config": self.config,
            "generated_at": self.generated_at,
        }

    def to_markdown(self) -> str:
        lines = [
            f"# RAG 检索评测：{self.dataset}",
            "",
            f"- 语料 passage 数：{self.corpus_count}",
            f"- query 总数：{self.query_count}",
            f"- 有 qrels 的 query 数：{self.evaluated_query_count}",
            f"- 指标截断 k：{self.k}",
            f"- Embedding：{self.embedding_provider} / {self.embedding_model}",
            f"- 评测库：{self.db_name}",
            f"- 生成时间：{self.generated_at}",
            "",
            "| 策略 | Recall@k | Precision@k | MRR@k | nDCG@k | P50(ms) | P95(ms) | "
            "P99(ms) | max(ms) | 成功率 | 超时率 | 空结果率 | 冷启动(ms) | 未映射 | 总耗时(s) |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | "
            "---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for name, run in self.strategies.items():
            metrics = run.summary
            latency = run.latency
            reliability = run.reliability
            cold_start = (
                f"{run.cold_start_ms:.1f}"
                if run.cold_start_ms is not None
                else "-"
            )
            lines.append(
                f"| {name} | {metrics.recall:.4f} | {metrics.precision:.4f} "
                f"| {metrics.mrr:.4f} | {metrics.ndcg:.4f} "
                f"| {latency.p50_ms:.1f} | {latency.p95_ms:.1f} "
                f"| {latency.p99_ms:.1f} | {latency.max_ms:.1f} "
                f"| {reliability.success_rate:.1%} "
                f"| {reliability.timeout_rate:.1%} "
                f"| {reliability.empty_rate:.1%} | {cold_start} "
                f"| {run.unmapped} | {run.elapsed_sec:.2f} |"
            )
        lines.append("")
        return "\n".join(lines)


@dataclass
class RagEvalReport:
    """真实端到端 RAG 的质量、分阶段时延与可靠性报告。"""

    dataset: str
    corpus_count: int
    query_count: int
    top_k: int
    embedding_provider: str
    embedding_model: str
    db_name: str
    llm_model: str
    judge_model: str
    run: RagRunResult
    config: Dict[str, Any] = field(default_factory=dict)
    generated_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def to_dict(self, save_per_query: bool = False) -> Dict[str, Any]:
        records = list(self.run.records.values())
        payload: Dict[str, Any] = {
            "schema_version": 2,
            "evaluation_type": "rag_end_to_end",
            "dataset": self.dataset,
            "corpus_count": self.corpus_count,
            "query_count": self.query_count,
            "reference_answer_count": sum(
                1 for record in records if record.reference_answer
            ),
            "top_k": self.top_k,
            "embedding_provider": self.embedding_provider,
            "embedding_model": self.embedding_model,
            "db_name": self.db_name,
            "llm_model": self.llm_model,
            "judge_model": self.judge_model,
            "quality": self.run.quality.to_dict(),
            "latency": {
                "total": self.run.latency.to_dict(),
                "ttft": summarize_latency(
                    record.ttft_ms for record in records if record.ttft_ms is not None
                ).to_dict(),
                "retrieval": summarize_latency(
                    record.retrieval_ms
                    for record in records
                    if record.retrieval_ms is not None
                ).to_dict(),
                "generation": summarize_latency(
                    record.generation_ms
                    for record in records
                    if record.generation_ms is not None
                ).to_dict(),
            },
            "reliability": self.run.reliability.to_dict(),
            "cold_start_ms": self.run.cold_start_ms,
            "config": self.config,
            "generated_at": self.generated_at,
        }
        if save_per_query:
            payload["per_query"] = {
                query_id: record.to_dict()
                for query_id, record in self.run.records.items()
            }
        return payload

    def to_markdown(self) -> str:
        quality = self.run.quality
        reliability = self.run.reliability
        lines = [
            f"# RAG 端到端评测：{self.dataset}",
            "",
            f"- 语料 passage 数：{self.corpus_count}",
            f"- 正式 query 数：{self.query_count}",
            f"- 参考答案数：{sum(1 for row in self.run.records.values() if row.reference_answer)}",
            f"- top_k：{self.top_k}",
            f"- Embedding：{self.embedding_provider} / {self.embedding_model}",
            f"- 回答模型：{self.llm_model}",
            f"- 评审模型：{self.judge_model}",
            f"- 评测库：{self.db_name}",
            "",
            "| 质量指标 | 均值 | 有效评分样本数 |",
            "| --- | ---: | ---: |",
        ]
        for label, summary in (
            ("回答正确性", quality.answer_correctness),
            ("Groundedness", quality.groundedness),
            ("回答相关性", quality.answer_relevance),
        ):
            lines.append(
                f"| {label} | {_optional_number(summary.mean, 4)} "
                f"| {summary.sample_count} |"
            )
        lines.extend(
            [
                "",
                "| 阶段 | 样本数 | P50(ms) | P95(ms) | P99(ms) | max(ms) |",
                "| --- | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        stages = self.to_dict()["latency"]
        for label, key in (
            ("总时延", "total"),
            ("首 Token（TTFT）", "ttft"),
            ("检索", "retrieval"),
            ("生成", "generation"),
        ):
            summary = stages[key]
            lines.append(
                f"| {label} | {summary['sample_count']} "
                f"| {_optional_number(summary['p50_ms'])} "
                f"| {_optional_number(summary['p95_ms'])} "
                f"| {_optional_number(summary['p99_ms'])} "
                f"| {_optional_number(summary['max_ms'])} |"
            )
        lines.extend(
            [
                "",
                f"- 成功率：{reliability.success_rate:.1%}",
                f"- 超时率：{reliability.timeout_rate:.1%}",
                f"- 空回答率：{reliability.empty_rate:.1%}",
                f"- 冷启动：{_optional_number(self.run.cold_start_ms)} ms",
                "- 评审失败或缺少参考答案的评分不参与均值，不按 0 分处理。",
                "- 离线评审耗时不计入用户请求时延；无首 Token 的请求不进入 TTFT 分布。",
                "",
            ]
        )
        return "\n".join(lines)


def _optional_number(value: Optional[float], digits: int = 1) -> str:
    return f"{value:.{digits}f}" if value is not None else "-"


def _slug(name: str) -> str:
    slug = re.sub(r"[^\w\-]+", "-", name.strip().lower(), flags=re.UNICODE)
    return re.sub(r"-{2,}", "-", slug).strip("-") or "strategy"


def write_report(
    report: EvalReport | RagEvalReport,
    out_dir: Path,
    *,
    save_per_query: bool = False,
) -> Path:
    """写检索或端到端 ``report.json`` 与 ``report.md``，返回输出目录。"""
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    (target / "report.json").write_text(
        json.dumps(
            report.to_dict(save_per_query=save_per_query),
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (target / "report.md").write_text(report.to_markdown(), encoding="utf-8")
    return target


def write_trec_runs(report: EvalReport, out_dir: Path) -> Dict[str, Path]:
    """为每个策略组合写 TREC run 文件，供 ir_measures/trec_eval 复核。"""
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    paths: Dict[str, Path] = {}
    for name, run in report.strategies.items():
        path = target / f"{_slug(name)}.trec"
        lines = []
        for query_id, ranked in run.ranked.items():
            for rank, (doc_id, score) in enumerate(ranked, start=1):
                lines.append(
                    f"{query_id} Q0 {doc_id} {rank} {score:.6f} {name}"
                )
        path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        paths[name] = path
    return paths


def print_summary(report: EvalReport | RagEvalReport) -> None:
    """把 Markdown 汇总打印到终端。"""
    print(report.to_markdown())
