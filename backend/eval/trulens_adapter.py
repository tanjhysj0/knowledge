"""TruLens 反馈评审与本地 SQLite 记录；不侵入生产 RAG 服务。"""
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from eval.rag_runner import QualityScores, RagQueryResult


class SubprocessTruLensJudge:
    """在隔离 Python 环境中评审，配置仅经 stdin 传递且不写命令行。"""

    def __init__(
        self,
        *,
        database_path: Path,
        runtime: Any,
        app_name: str = "rag-eval",
        python_executable: Optional[str] = None,
    ) -> None:
        executable = python_executable or os.environ.get(
            "TRULENS_JUDGE_PYTHON", sys.executable
        )
        env = dict(os.environ)
        env["TRULENS_OTEL_TRACING"] = "0"
        self._process = subprocess.Popen(
            [executable, "-m", "eval.trulens_worker"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            # TruLens 日志直接继承 stderr，避免 PIPE 缓冲区写满后阻塞。
            stderr=None,
            text=True,
            bufsize=1,
            env=env,
        )
        try:
            self._request(
                {
                    "type": "init",
                    "database_path": str(database_path),
                    "app_name": app_name,
                    "runtime": {
                        "provider_type": runtime.provider_type,
                        "base_url": runtime.base_url,
                        "model_name": runtime.model_name,
                        "api_key": runtime.api_key,
                    },
                },
                expected="ready",
            )
        except Exception:
            self.close()
            raise

    def _request(self, payload: Dict[str, Any], *, expected: str) -> Dict[str, Any]:
        process = self._process
        if process.stdin is None or process.stdout is None:
            raise RuntimeError("TruLens 评审子进程管道不可用")
        try:
            process.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            process.stdin.flush()
            line = process.stdout.readline()
        except (BrokenPipeError, OSError) as exc:
            raise RuntimeError("无法与 TruLens 评审子进程通信") from exc
        if not line:
            raise RuntimeError(
                f"TruLens 评审子进程已退出，状态码：{process.poll()}"
            )
        response = json.loads(line)
        if response.get("type") == "error":
            raise RuntimeError(f"TruLens 评审失败：{response.get('error')}")
        if response.get("type") != expected:
            raise RuntimeError("TruLens 评审子进程返回了未知协议消息")
        return response

    def evaluate(self, result: RagQueryResult) -> QualityScores:
        response = self._request(
            {"type": "evaluate", "result": result.to_dict()},
            expected="result",
        )
        quality = response["quality"]
        return QualityScores(
            answer_correctness=quality.get("answer_correctness"),
            groundedness=quality.get("groundedness"),
            answer_relevance=quality.get("answer_relevance"),
            errors=dict(quality.get("errors") or {}),
        )

    def close(self) -> None:
        """关闭协议管道并回收子进程，避免评测结束后残留。"""
        process = self._process
        if process.poll() is None and process.stdin is not None:
            try:
                process.stdin.write('{"type":"close"}\n')
                process.stdin.flush()
            except (BrokenPipeError, OSError):
                pass
        if process.stdin is not None:
            process.stdin.close()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(timeout=5)
        if process.stdout is not None:
            process.stdout.close()


class TruLensJudge:
    """用真实 OpenAI 兼容模型执行三项 TruLens 反馈评审。"""

    def __init__(
        self,
        *,
        database_path: Path,
        provider: Optional[Any] = None,
        app_name: str = "rag-eval",
    ) -> None:
        # TruVirtual 的记录选择器在 2.17 仍需 legacy 模式；版本已固定在评测依赖中。
        os.environ["TRULENS_OTEL_TRACING"] = "0"
        try:
            from trulens.apps.virtual import TruVirtual, VirtualApp, VirtualRecord
            from trulens.core import Metric, Select, TruSession
            from trulens.core.metric.metric import GroundednessConfigs
            from trulens.core.schema.feedback import FeedbackMode
        except ImportError as exc:
            raise RuntimeError(
                "缺少 TruLens 依赖，请先执行 make eval-install"
            ) from exc

        self._record_type = VirtualRecord
        self._groundedness_configs = GroundednessConfigs(
            use_sent_tokenize=True,
            filter_trivial_statements=False,
        )
        if provider is None:
            from trulens.providers.openai import OpenAI

            from app.services.runtime_config import get_runtime_model

            runtime = get_runtime_model()
            if not runtime.is_configured():
                raise RuntimeError("真实 LLM 未配置，无法执行 TruLens 评审")
            provider = OpenAI(
                model_engine=runtime.model_name,
                api_key=runtime.api_key,
                base_url=runtime.base_url or None,
            )
        self._provider = provider

        target = Path(database_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        session = TruSession(database_url=f"sqlite:///{target}")
        app = VirtualApp()
        retriever = Select.RecordCalls.retriever
        app[retriever] = "RAGService.aretrieve"
        self._context_call = retriever.get_context
        metrics = [
            Metric(
                implementation=self._answer_correctness,
                name="answer_correctness",
            ).on_output().on_input().on(Select.Record.meta.reference_answer),
            Metric(
                implementation=self._groundedness,
                name="groundedness",
            ).on(self._context_call.rets[:]).on_output(),
            Metric(
                implementation=self._answer_relevance,
                name="answer_relevance",
            ).on_input().on_output(),
        ]
        self._recorder = TruVirtual(
            app_name=app_name,
            app_version="v1",
            app=app,
            feedbacks=metrics,
            session=session,
            feedback_mode=FeedbackMode.WITH_APP,
        )

    def _answer_correctness(
        self, answer: str, question: str, reference: Optional[str]
    ):
        if reference is None:
            return None
        criteria = (
            "依据问题与参考答案判断候选回答的事实正确性，语义等价即可。\n"
            f"问题：{question}\n参考答案：{reference}"
        )
        return self._provider.correctness(answer, criteria=criteria)

    def _groundedness(self, context, answer: str):
        source = "\n\n".join(str(item) for item in context)
        return self._provider.groundedness_measure_with_cot_reasons(
            source,
            answer,
            groundedness_configs=self._groundedness_configs,
        )

    def _answer_relevance(self, question: str, answer: str):
        return self._provider.relevance(question, answer)

    def evaluate(self, result: RagQueryResult) -> QualityScores:
        """评审一条成功回答；单指标失败仅记录错误，不补零或中断。"""
        record = self._record_type(
            main_input=result.question,
            main_output=result.answer,
            calls={
                self._context_call: {
                    "args": [result.question],
                    "rets": list(result.contexts),
                }
            },
            meta={
                "query_id": result.query_id,
                "reference_answer": result.reference_answer,
                "timing_ms": result.to_dict()["timing_ms"],
            },
        )
        try:
            stored = self._recorder.add_record(record)
            stored.wait_for_feedback_results()
        except Exception as exc:  # noqa: BLE001 — 存储/调用失败按缺失评分处理
            return QualityScores(errors={"trulens": f"{type(exc).__name__}: {exc}"})

        values: Dict[str, float] = {}
        errors: Dict[str, str] = {}
        for future in stored.feedback_results or []:
            try:
                feedback = future.result()
                if feedback.result is not None:
                    values[feedback.name] = float(feedback.result)
                elif feedback.name != "answer_correctness" or result.reference_answer:
                    errors[feedback.name] = str(feedback.error or feedback.status)
            except Exception as exc:  # noqa: BLE001 — 保留其他指标结果
                errors["trulens"] = f"{type(exc).__name__}: {exc}"
        return QualityScores(
            answer_correctness=values.get("answer_correctness"),
            groundedness=values.get("groundedness"),
            answer_relevance=values.get("answer_relevance"),
            errors=errors,
        )
