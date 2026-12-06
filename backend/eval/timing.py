"""评测时延与可靠性统计；只处理已完成的单次请求记录。"""
import math
from dataclasses import dataclass
from typing import Dict, Iterable, Optional, Protocol


class TimedRecord(Protocol):
    """可靠性汇总所需的单请求字段。"""

    success: bool
    timeout: bool
    empty: bool


@dataclass(frozen=True)
class LatencySummary:
    """一组正式请求的毫秒时延分布；空样本的分位数为 ``None``。"""

    sample_count: int
    p50_ms: Optional[float]
    p95_ms: Optional[float]
    p99_ms: Optional[float]
    max_ms: Optional[float]

    def to_dict(self) -> Dict[str, Optional[float] | int]:
        return {
            "sample_count": self.sample_count,
            "p50_ms": self.p50_ms,
            "p95_ms": self.p95_ms,
            "p99_ms": self.p99_ms,
            "max_ms": self.max_ms,
        }


@dataclass(frozen=True)
class ReliabilitySummary:
    """同一批正式请求的成功率、超时率与空结果率。"""

    sample_count: int
    success_count: int
    timeout_count: int
    empty_count: int
    success_rate: float
    timeout_rate: float
    empty_rate: float

    def to_dict(self) -> Dict[str, float | int]:
        return {
            "sample_count": self.sample_count,
            "success_count": self.success_count,
            "timeout_count": self.timeout_count,
            "empty_count": self.empty_count,
            "success_rate": self.success_rate,
            "timeout_rate": self.timeout_rate,
            "empty_rate": self.empty_rate,
        }


def _percentile(sorted_values: list[float], percentile: float) -> float:
    """按线性插值计算分位数，避免评测报告依赖 numpy。"""
    position = (len(sorted_values) - 1) * percentile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return sorted_values[lower]
    weight = position - lower
    return sorted_values[lower] * (1 - weight) + sorted_values[upper] * weight


def summarize_latency(values_ms: Iterable[float]) -> LatencySummary:
    """统计 P50/P95/P99/max，输入包含失败与超时请求。"""
    values = sorted(float(value) for value in values_ms)
    if not values:
        return LatencySummary(
            sample_count=0, p50_ms=None, p95_ms=None, p99_ms=None, max_ms=None
        )
    return LatencySummary(
        sample_count=len(values),
        p50_ms=_percentile(values, 0.50),
        p95_ms=_percentile(values, 0.95),
        p99_ms=_percentile(values, 0.99),
        max_ms=values[-1],
    )


def aggregate_reliability(records: Iterable[TimedRecord]) -> ReliabilitySummary:
    """空结果与请求失败独立计数；空结果不自动视为请求失败。"""
    items = list(records)
    count = len(items)
    success_count = sum(1 for item in items if item.success)
    timeout_count = sum(1 for item in items if item.timeout)
    empty_count = sum(1 for item in items if item.empty)
    denominator = count or 1
    return ReliabilitySummary(
        sample_count=count,
        success_count=success_count,
        timeout_count=timeout_count,
        empty_count=empty_count,
        success_rate=success_count / denominator if count else 0.0,
        timeout_rate=timeout_count / denominator if count else 0.0,
        empty_rate=empty_count / denominator if count else 0.0,
    )
