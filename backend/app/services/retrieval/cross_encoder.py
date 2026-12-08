"""Cross-encoder 重排器：本地专用重排模型，替代 LLM 重排。

默认模型 ``BAAI/bge-reranker-v2-m3``（中英多语言）。与 LLM 重排相比，
单次重排只是本地推理（无 token 计费、无网络往返），且评测链路可离线
复现——这是能量化「候选池 K 到底值多少」的前提。

模型在首次 :meth:`CrossEncoderReranker.rerank` 调用时 lazy 加载，与
``LocalSentenceTransformerProvider`` 保持一致（避免导入时下载）。
"""
import asyncio
import threading
from typing import TYPE_CHECKING, List, Optional

from app.core.config import get_settings
from app.services.retrieval import RetrievalHit

if TYPE_CHECKING:
    from sentence_transformers import CrossEncoder

DEFAULT_RERANKER_MODEL = "BAAI/bge-reranker-v2-m3"


class CrossEncoderReranker:
    """基于 sentence-transformers CrossEncoder 的重排器。

    ``rerank(query, hits)`` 与 :class:`LLMReranker` 同接口：按模型打分降序
    返回命中，不剔除任何候选（是否收口由管线的 ``final_top_n`` 负责）。
    模型推理失败时原样返回输入顺序，保证重排不是问答可用性的单点。
    """

    # 非 None 占位：阻止管线在重排前解析 LLM（与 PassThroughReranker 一致）。
    _llm = object()

    def __init__(self, model_name: Optional[str] = None) -> None:
        """注入可选模型名（单测或切换模型），缺省读 settings。"""
        self._model_name = (
            model_name or get_settings().retrieval_reranker_model
        )
        self._model = None
        self._load_lock = threading.Lock()

    @property
    def model_name(self) -> str:
        """当前配置的重排模型名（首次推理前可读）。"""
        return self._model_name

    def _ensure_model(self) -> "CrossEncoder":
        """Lazy 加载模型（线程安全、单例）。

        ``device="cpu"`` 强制 CPU：Apple Silicon 的 MPS 后端存在随机
        SIGSEGV（见 ``embedding/local.py`` 的说明），重排同样遵守该约束。
        """
        if self._model is not None:
            return self._model
        with self._load_lock:
            if self._model is None:
                from sentence_transformers import CrossEncoder

                self._model = CrossEncoder(self._model_name, device="cpu")
        return self._model

    def _score(self, query: str, contents: List[str]) -> List[float]:
        """同步推理：对 (query, content) 逐对打分。CPU 密集，须放线程池。"""
        model = self._ensure_model()
        scores = model.predict([(query, content) for content in contents])
        return [float(score) for score in scores]

    async def rerank(
        self, query: str, hits: List[RetrievalHit]
    ) -> List[RetrievalHit]:
        """按 cross-encoder 分数降序重排；单条或空列表直通。"""
        if len(hits) <= 1:
            return hits
        try:
            scores = await asyncio.get_event_loop().run_in_executor(
                None, self._score, query, [hit.content for hit in hits]
            )
        except Exception:  # noqa: BLE001 — 重排失败直通，不阻断问答
            return hits
        # Python sort 稳定：分数相同保留融合阶段的原顺序。
        ranked = sorted(zip(scores, hits), key=lambda pair: pair[0], reverse=True)
        result: List[RetrievalHit] = []
        for score, hit in ranked:
            hit.score = score
            result.append(hit)
        return result
