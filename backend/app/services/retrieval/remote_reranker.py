"""远程文本重排器：适配通用、阿里云与 Voyage 协议，失败保留候选原序。"""
import logging
from dataclasses import replace
from typing import List

import httpx

from app.services.retrieval import RetrievalHit

logger = logging.getLogger(__name__)

_ALIYUN_RERANK_BASE_URL = "https://dashscope.aliyuncs.com/compatible-api/v1"
_VOYAGE_RERANK_BASE_URL = "https://api.voyageai.com/v1"


class RemoteReranker:
    """调用远程重排接口，并把相关性分数写回检索命中。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout: float = 15.0,
    ) -> None:
        """保存远程端点、密钥、模型与有界请求超时。"""
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    @property
    def _is_voyage(self) -> bool:
        return self.base_url == _VOYAGE_RERANK_BASE_URL

    @property
    def _endpoint(self) -> str:
        path = "/reranks" if self.base_url == _ALIYUN_RERANK_BASE_URL else "/rerank"
        return f"{self.base_url}{path}"

    async def rank(self, query: str, documents: List[str]) -> list[tuple[int, float]]:
        """请求远程排序并返回 ``(原文档索引, 相关性分数)``，异常交由调用方处理。"""
        payload = {
            "model": self.model,
            "query": query,
            "documents": documents,
        }
        if self._is_voyage:
            payload["top_k"] = len(documents)
        else:
            payload["top_n"] = len(documents)
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(
                self._endpoint,
                headers={"Authorization": f"Bearer {self.api_key}"},
                json=payload,
            )
            response.raise_for_status()
            data = response.json()
        if not isinstance(data, dict):
            raise ValueError("重排接口响应不是对象")
        results = data.get("data" if self._is_voyage else "results")
        if not isinstance(results, list) or not results:
            raise ValueError("重排接口未返回有效结果")

        ranked: list[tuple[int, float]] = []
        seen: set[int] = set()
        for item in results:
            if not isinstance(item, dict):
                continue
            index = item.get("index")
            score = item.get("relevance_score")
            if (
                not isinstance(index, int)
                or isinstance(index, bool)
                or not 0 <= index < len(documents)
                or index in seen
                or not isinstance(score, (int, float))
                or isinstance(score, bool)
            ):
                continue
            seen.add(index)
            ranked.append((index, float(score)))
        if not ranked:
            raise ValueError("重排接口结果缺少有效索引或相关性分数")
        return sorted(ranked, key=lambda item: item[1], reverse=True)

    async def rerank(
        self, query: str, hits: List[RetrievalHit]
    ) -> List[RetrievalHit]:
        """重排候选；网络、协议或响应异常时原样返回，不阻断问答。"""
        if len(hits) <= 1:
            return hits
        try:
            ranked = await self.rank(query, [hit.content for hit in hits])
        except Exception as exc:  # noqa: BLE001 — 远程重排失败必须原序直通
            logger.warning("远程重排失败，保留候选原序: %s", exc)
            return hits

        ordered: list[RetrievalHit] = []
        seen: set[int] = set()
        for index, score in ranked:
            if index in seen:
                continue
            seen.add(index)
            ordered.append(replace(hits[index], score=score))
        # 即使上游只返回部分结果也不丢候选，未返回项按原顺序补齐。
        ordered.extend(hit for index, hit in enumerate(hits) if index not in seen)
        return ordered
