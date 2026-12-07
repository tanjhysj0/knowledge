"""HuggingFace 数据集导出：把 MTEB/BEIR 风格的公开数据集写成 BEIR 目录。

``datasets`` 是评测专用依赖（见 ``requirements-eval.txt``），因此本模块
只在 ``export_hf_dataset`` 内部延迟导入，纯归一化函数可直接单测。
"""
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from eval.datasets import (
    CorpusDoc,
    EvalDataset,
    EvalQuery,
    write_beir_dataset,
)

# HuggingFace/MTEB 数据集常见的字段命名（不同数据集大小写/连字符不一致）。
_ID_KEYS = ("_id", "id", "doc_id", "docid", "query_id", "query-id", "qid")
_QID_KEYS = ("query-id", "query_id", "qid", "queryId")
_DID_KEYS = ("corpus-id", "corpus_id", "corpusId", "docid", "doc_id")
_LIST_KEYS = (
    "corpus_ids",
    "corpus-ids",
    "corpus_id",
    "corpus-id",
    "doc_ids",
    "doc-ids",
    "doc_id",
    "relevant_docs",
    "relevant-docs",
)


def _first(row: Mapping[str, Any], keys: Sequence[str]) -> Any:
    for key in keys:
        if key in row and row[key] is not None:
            return row[key]
    return None


def _to_int(value: Any, default: int = 1) -> int:
    if value is None:
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def normalize_corpus_rows(rows: Iterable[Mapping[str, Any]]) -> List[CorpusDoc]:
    """把 HuggingFace corpus 行归一化为 :class:`CorpusDoc`。"""
    docs: List[CorpusDoc] = []
    for row in rows:
        doc_id = _first(row, _ID_KEYS)
        text = _first(row, ("text", "content", "passage"))
        if doc_id is None or text is None:
            raise ValueError(f"corpus 行缺少 id/text 字段: {sorted(row)}")
        title = _first(row, ("title", "title_text"))
        docs.append(
            CorpusDoc(id=str(doc_id), text=str(text), title=str(title or ""))
        )
    return docs


def normalize_query_rows(rows: Iterable[Mapping[str, Any]]) -> List[Tuple[str, str]]:
    """把 HuggingFace queries 行归一化为 ``[(query_id, text), ...]``。"""
    queries: List[Tuple[str, str]] = []
    for row in rows:
        query_id = _first(row, _ID_KEYS)
        text = _first(row, ("text", "query"))
        if query_id is None or text is None:
            raise ValueError(f"query 行缺少 id/text 字段: {sorted(row)}")
        queries.append((str(query_id), str(text)))
    return queries


def _iter_scored_docs(  # noqa: C901  兼容多种 qrels 结构，分支多不宜拆分
    row: Mapping[str, Any],
) -> Iterable[Tuple[str, int]]:
    """展开一行 qrels 里的 (doc_id, score)，兼容扁平与列表两种结构。"""
    flat_doc_id = _first(row, _DID_KEYS)
    if flat_doc_id is not None and not isinstance(
        flat_doc_id, (list, tuple, dict)
    ):
        flat_score = _first(row, ("score",))
        if isinstance(flat_score, (list, tuple)):
            for item in flat_score:
                yield str(flat_doc_id), _to_int(item, 1)
            return
        yield str(flat_doc_id), _to_int(flat_score, 1)
        return

    for key in _LIST_KEYS:
        value = row.get(key)
        if value is None:
            continue
        items = value if isinstance(value, (list, tuple)) else [value]
        scores = row.get("scores", row.get("score"))
        if not isinstance(scores, (list, tuple)):
            scores = [scores] if scores is not None else []
        for index, item in enumerate(items):
            if isinstance(item, dict):
                doc_id = _first(item, _DID_KEYS + ("_id", "id"))
                score = _first(item, ("score",))
                if score is None and index < len(scores):
                    score = scores[index]
            else:
                doc_id = item
                score = scores[index] if index < len(scores) else 1
            if doc_id is not None:
                yield str(doc_id), _to_int(score, 1)
        return

    # 某些导出把单个文档放在 corpus_id 且 score 为列表，兜底处理。
    flat_score = _first(row, ("scores", "score"))
    if flat_doc_id is not None and isinstance(flat_score, (list, tuple)):
        for item in flat_score:
            yield str(flat_doc_id), _to_int(item, 1)


def normalize_qrels_rows(
    rows: Iterable[Mapping[str, Any]],
) -> Dict[str, Dict[str, int]]:
    """把 HuggingFace qrels 行归一化为 ``{query_id: {doc_id: score}}``。"""
    qrels: Dict[str, Dict[str, int]] = {}
    for row in rows:
        query_id = _first(row, _QID_KEYS)
        if query_id is None:
            raise ValueError(f"qrels 行缺少 query id 字段: {sorted(row)}")
        query_id = str(query_id)
        for doc_id, score in _iter_scored_docs(row):
            if score <= 0:
                continue
            existing = qrels.setdefault(query_id, {}).get(doc_id, 0)
            qrels[query_id][doc_id] = max(existing, score)
    return qrels


def _has_any(columns: set[str], keys: Sequence[str]) -> bool:
    return any(key in columns for key in keys)


def _looks_like_corpus(columns: set[str], split_name: str) -> bool:
    return "corpus" in split_name or (
        _has_any(columns, _ID_KEYS) and "text" in columns and "title" in columns
    )


def _looks_like_queries(columns: set[str], split_name: str) -> bool:
    return "quer" in split_name or (
        _has_any(columns, _ID_KEYS)
        and ("text" in columns or "query" in columns)
    )


def _looks_like_qrels(columns: set[str], split_name: str) -> bool:
    if "qrels" in split_name or "relevant" in split_name:
        return True
    return _has_any(columns, _QID_KEYS) and (
        _has_any(columns, _DID_KEYS) or _has_any(columns, _LIST_KEYS)
    )


def _classify_split(columns: set[str], split_name: str) -> Optional[str]:
    """判定分片属于 corpus / queries / qrels。

    先按分片名强判，再用列名兜底：BEIR 的 ``queries`` 分片也可能带
    ``title`` 列，若只看列名会被误判成 corpus。
    """
    name = split_name.lower()
    if _looks_like_qrels(columns, split_name):
        return "qrels"
    if "quer" in name:
        return "queries"
    if "corpus" in name or "passage" in name:
        return "corpus"
    if _looks_like_corpus(columns, split_name):
        return "corpus"
    if _looks_like_queries(columns, split_name):
        return "queries"
    return None


def export_hf_dataset(  # noqa: C901  数据集加载与分片归类逻辑集中，拆分影响可读性
    dataset_name: str,
    out_dir: Path,
    config: Optional[str] = None,
    qrels_dataset_name: Optional[str] = None,
) -> EvalDataset:
    """从 HuggingFace 加载数据集并导出 BEIR 目录。

    适用于 MTEB/C-MTEB 风格的 ``corpus`` / ``queries`` / ``qrels``（或
    ``relevant_docs``）分片；无法识别时抛出带分片与列名的错误，提示用户
    手动导出为 BEIR 格式。

    兼容两种布局：

    * 分片式：一个 DatasetDict 内同时含 corpus/queries/qrels 分片；
    * 配置式：``corpus`` 与 ``queries`` 是两个独立 config，qrels 另存于
      ``<name>-qrels`` 数据集（BEIR 官方数据集即此形态，可用
      ``qrels_dataset_name`` 指定）。

    未指定 ``config`` 时会遍历该数据集的所有 config。
    """
    import datasets  # 延迟导入：只有 prepare-hf 命令需要

    corpus_rows: List[Mapping[str, Any]] = []
    query_rows: List[Mapping[str, Any]] = []
    qrels_rows: List[Mapping[str, Any]] = []
    split_info: List[str] = []

    def _collect(source: str, cfg: Optional[str]) -> None:
        """加载一个 config，并按分片列名归类到 corpus/query/qrels。"""
        loaded = datasets.load_dataset(source, cfg)
        if not hasattr(loaded, "keys"):
            raise ValueError(
                f"{source} 不是 DatasetDict，无法识别 corpus/queries/qrels 分片"
            )
        for split_name in loaded.keys():
            split = loaded[split_name]
            columns = set(split.column_names)
            split_info.append(f"{source}[{cfg}]/{split_name}: {sorted(columns)}")
            kind = _classify_split(columns, split_name)
            if kind is None:
                continue
            rows = list(split)
            if kind == "qrels":
                qrels_rows.extend(rows)
            elif kind == "corpus":
                corpus_rows.extend(rows)
            else:
                query_rows.extend(rows)

    configs: Sequence[Optional[str]] = [config]
    if config is None:
        try:
            detected = datasets.get_dataset_config_names(dataset_name)
        except Exception:  # noqa: BLE001 — 无 config 的数据集回落为单次加载
            detected = []
        configs = detected or [None]
    for cfg in configs:
        _collect(dataset_name, cfg)

    if qrels_dataset_name:
        try:
            qrels_configs = datasets.get_dataset_config_names(qrels_dataset_name)
        except Exception:  # noqa: BLE001 — 同上下载失败时按单次加载尝试
            qrels_configs = []
        for cfg in qrels_configs or [None]:
            _collect(qrels_dataset_name, cfg)

    if not corpus_rows or not query_rows or not qrels_rows:
        raise ValueError(
            "无法从 HuggingFace 数据集识别完整的 corpus/queries/qrels 分片；"
            f"可用分片与列：{'; '.join(split_info)}。"
            "请改用 BEIR 目录格式手动导出。"
        )

    corpus = normalize_corpus_rows(corpus_rows)
    queries = [
        (query_id, text) for query_id, text in normalize_query_rows(query_rows)
    ]
    qrels = normalize_qrels_rows(qrels_rows)
    eval_queries = [
        EvalQuery(id=query_id, text=text, relevant=qrels.get(query_id, {}))
        for query_id, text in queries
    ]
    dataset = EvalDataset(
        name=dataset_name, corpus=corpus, queries=eval_queries
    )
    dataset.validate()
    write_beir_dataset(dataset, out_dir)
    return dataset
