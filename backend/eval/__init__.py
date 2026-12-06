"""RAG 检索层公开数据集评测。

本包只用于离线评测，不进入 API 运行时路径。核心约定：

- 评测语料以 passage 为单位，一条 passage = 一条 ``documents`` 记录 =
  一个 chunk，外部 id 与数据库 ``document_id`` 的映射写入 manifest；
- 评测库通过 ``POSTGRES_DB`` 指向独立数据库，避免污染业务数据；
- 检索复用 :class:`app.services.retrieval.pipeline.HybridRetrievalPipeline`，
  注入静态 planner / 直通 reranker / 空 agent，不产生任何 LLM 调用。
"""
