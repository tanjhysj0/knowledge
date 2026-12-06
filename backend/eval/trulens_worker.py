"""在 TruLens 专用虚拟环境中运行的 JSON Lines 评审子进程。"""
import json
import sys
from typing import Any, Dict, TextIO


def _send(output: TextIO, payload: Dict[str, Any]) -> None:
    output.write(json.dumps(payload, ensure_ascii=False) + "\n")
    output.flush()


def _restore_result(payload: Dict[str, Any]):
    from eval.rag_runner import RagQueryResult

    timing = payload["timing_ms"]
    return RagQueryResult(
        query_id=payload["query_id"],
        question=payload["question"],
        answer=payload["answer"],
        reference_answer=payload.get("reference_answer"),
        contexts=list(payload.get("contexts") or []),
        sources=list(payload.get("sources") or []),
        total_ms=timing["total"],
        retrieval_ms=timing.get("retrieval"),
        generation_ms=timing.get("generation"),
        ttft_ms=timing.get("ttft"),
        success=payload["success"],
        timeout=payload.get("timeout", False),
        error=payload.get("error"),
    )


def main() -> None:
    """协议日志转往 stderr，stdout 只保留逐行 JSON 响应。"""
    protocol_output = sys.stdout
    sys.stdout = sys.stderr
    judge = None
    for line in sys.stdin:
        try:
            request = json.loads(line)
            request_type = request.get("type")
            if request_type == "close":
                break
            if request_type == "init":
                from app.services.runtime_config import (
                    RuntimeModelConfig,
                    set_runtime_model,
                )
                from eval.trulens_adapter import TruLensJudge

                set_runtime_model(RuntimeModelConfig(**request["runtime"]))
                judge = TruLensJudge(
                    database_path=request["database_path"],
                    app_name=request.get("app_name", "rag-eval"),
                )
                _send(protocol_output, {"type": "ready"})
            elif request_type == "evaluate":
                if judge is None:
                    raise RuntimeError("评审子进程尚未初始化")
                scores = judge.evaluate(_restore_result(request["result"]))
                _send(
                    protocol_output,
                    {"type": "result", "quality": scores.to_dict()},
                )
            else:
                raise ValueError(f"未知请求类型：{request_type!r}")
        except Exception as exc:  # noqa: BLE001 — 错误经协议返回主进程
            _send(
                protocol_output,
                {"type": "error", "error": f"{type(exc).__name__}: {exc}"},
            )


if __name__ == "__main__":
    main()
