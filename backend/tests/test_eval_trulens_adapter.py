"""TruLens 本地适配器测试，使用离线 provider 验证记录与异常语义。"""
import importlib.util

import pytest

from eval.rag_runner import RagQueryResult
from eval.trulens_adapter import SubprocessTruLensJudge, TruLensJudge


class FakeProvider:
    def correctness(self, text, criteria=None, **kwargs):
        assert "林黛玉进贾府" in (criteria or "")
        return 0.75

    def groundedness_measure_with_cot_reasons(self, source, statement, **kwargs):
        config = kwargs["groundedness_configs"]
        assert config.filter_trivial_statements is False
        return 0.5, {"source": source}

    def relevance(self, prompt, response, **kwargs):
        if response == "触发评审失败":
            raise RuntimeError("judge unavailable")
        return 1.0


def _record(query_id="g1", answer="林黛玉"):
    return RagQueryResult(
        query_id=query_id,
        question="谁进贾府？",
        answer=answer,
        reference_answer="林黛玉进贾府。" if query_id == "g1" else None,
        contexts=["林黛玉进贾府，初见贾宝玉。"],
        sources=["doc_1"],
        total_ms=100,
        retrieval_ms=40,
        generation_ms=60,
        ttft_ms=50,
        success=True,
    )


@pytest.mark.skipif(
    importlib.util.find_spec("trulens") is None,
    reason="直接适配器测试需要隔离评测环境中的 TruLens",
)
def test_scores_are_normalized_and_persisted_without_zero_on_failure(tmp_path):
    judge = TruLensJudge(
        database_path=tmp_path / "trulens.sqlite",
        provider=FakeProvider(),
        app_name="offline-test",
    )

    scores = judge.evaluate(_record())
    missing_reference = judge.evaluate(_record(query_id="g2"))
    failed = judge.evaluate(_record(query_id="g3", answer="触发评审失败"))

    assert scores.answer_correctness == pytest.approx(0.75)
    assert scores.groundedness == pytest.approx(0.5)
    assert scores.answer_relevance == pytest.approx(1.0)
    assert missing_reference.answer_correctness is None
    assert failed.answer_relevance is None
    assert failed.answer_relevance != 0
    assert "answer_relevance" in failed.errors
    assert (tmp_path / "trulens.sqlite").is_file()


def test_subprocess_judge_uses_stdin_json_and_preserves_missing_scores(tmp_path):
    """评审进程通过 stdin 收密钥，密钥不得出现在命令行参数中。"""
    fake_worker = tmp_path / "fake_worker.py"
    fake_worker.write_text(
        """#!/usr/bin/env python3
import json
import sys

for line in sys.stdin:
    request = json.loads(line)
    if request["type"] == "init":
        assert request["runtime"]["api_key"] == "secret-key"
        assert all("secret-key" not in arg for arg in sys.argv)
        response = {"type": "ready"}
    elif request["type"] == "evaluate":
        assert request["result"]["query_id"] == "g1"
        response = {
            "type": "result",
            "quality": {
                "answer_correctness": None,
                "groundedness": 0.5,
                "answer_relevance": 1.0,
                "errors": {"answer_correctness": "缺少参考答案"},
            },
        }
    else:
        break
    print(json.dumps(response), flush=True)
""",
        encoding="utf-8",
    )
    fake_worker.chmod(0o755)
    runtime = type(
        "Runtime",
        (),
        {
            "provider_type": "openai",
            "model_name": "real-model",
            "api_key": "secret-key",
            "base_url": "https://example.invalid/v1",
        },
    )()
    judge = SubprocessTruLensJudge(
        database_path=tmp_path / "trulens.sqlite",
        app_name="offline-test",
        runtime=runtime,
        python_executable=str(fake_worker),
    )
    try:
        scores = judge.evaluate(_record())
    finally:
        judge.close()

    assert scores.answer_correctness is None
    assert scores.groundedness == pytest.approx(0.5)
    assert scores.answer_relevance == pytest.approx(1.0)
    assert scores.errors == {"answer_correctness": "缺少参考答案"}
