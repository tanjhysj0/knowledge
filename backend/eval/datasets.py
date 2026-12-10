"""评测数据集加载：BEIR 目录、golden JSON，以及统一的 EvalDataset 结构。"""
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

# BEIR 标准文件名与 qrels 候选路径（按优先级）。
_CORPUS_FILE = "corpus.jsonl"
_QUERIES_FILE = "queries.jsonl"
_QRELS_CANDIDATES = (
    "qrels/test.tsv",
    "qrels/dev.tsv",
    "qrels/train.tsv",
    "qrels.tsv",
)


@dataclass(frozen=True)
class CorpusDoc:
    """评测语料中的一条 passage。

    #89：``granularity`` 用于区分粒度（paragraph/scene/summary）。
    """

    id: str
    text: str
    title: str = ""
    granularity: str = "scene"


@dataclass(frozen=True)
class EvalQuery:
    """评测 query 及其相关文档标注。

    ``scope`` 为可选的检索范围（corpus 外部 id 列表）：非空时该 query 只在
    这些文档内检索。用于「一个数据集装多本书，每题只在自己那本书里找证据」
    的场景（如 DetectiveQA），避免跨书干扰。
    """

    id: str
    text: str
    relevant: Dict[str, int] = field(default_factory=dict)
    reference_answer: Optional[str] = None
    scope: List[str] = field(default_factory=list)


@dataclass
class EvalDataset:
    """一次评测使用的完整数据集。"""

    name: str
    corpus: List[CorpusDoc]
    queries: List[EvalQuery]

    @property
    def corpus_count(self) -> int:
        return len(self.corpus)

    @property
    def query_count(self) -> int:
        return len(self.queries)

    @property
    def queries_with_qrels(self) -> int:
        return len(self.qrels())

    @property
    def qrels_count(self) -> int:
        return sum(len(relevant) for relevant in self.qrels().values())

    def qrels(self) -> Dict[str, Dict[str, int]]:
        """只保留正相关度；零相关度是非相关标注，不进入指标计算。"""
        result: Dict[str, Dict[str, int]] = {}
        for query in self.queries:
            relevant = {
                doc_id: int(score)
                for doc_id, score in query.relevant.items()
                if int(score) > 0
            }
            if relevant:
                result[query.id] = relevant
        return result

    def validate(self) -> None:  # noqa: C901  数据完整性校验分支多，拆分影响可读性
        """数据完整性校验：id 唯一、qrels 不引用不存在的文档/query。"""
        if not self.corpus:
            raise ValueError("数据集 corpus 为空")
        if not self.queries:
            raise ValueError("数据集 queries 为空")

        corpus_ids = [doc.id for doc in self.corpus]
        if len(corpus_ids) != len(set(corpus_ids)):
            raise ValueError("corpus 中存在重复 id")
        corpus_id_set = set(corpus_ids)

        query_ids = [query.id for query in self.queries]
        if len(query_ids) != len(set(query_ids)):
            raise ValueError("queries 中存在重复 id")

        for query in self.queries:
            if not query.text.strip():
                raise ValueError(f"query {query.id!r} 的文本为空")
            for doc_id in query.scope:
                if doc_id not in corpus_id_set:
                    raise ValueError(
                        f"scope 引用了不存在的文档: {doc_id}（query={query.id}）"
                    )
            for doc_id, score in query.relevant.items():
                if doc_id not in corpus_id_set:
                    raise ValueError(
                        f"qrels 引用了不存在的文档: {doc_id}（query={query.id}）"
                    )
                if int(score) < 0:
                    raise ValueError(
                        f"qrels 相关度不能为负数: {doc_id}={score}（query={query.id}）"
                    )


def dataset_stats(dataset: EvalDataset) -> Dict[str, Any]:
    """数据集摘要，供 CLI 干跑与报告展示。"""
    with_qrels = dataset.queries_with_qrels
    qrels_count = dataset.qrels_count
    return {
        "name": dataset.name,
        "corpus_count": dataset.corpus_count,
        "query_count": dataset.query_count,
        "queries_with_qrels": with_qrels,
        "qrels_count": qrels_count,
        "avg_relevant_per_query": (qrels_count / with_qrels) if with_qrels else 0.0,
    }


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.is_file():
        raise ValueError(f"缺少数据文件: {path}")
    rows: List[Dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line_no, raw in enumerate(handle, start=1):
            line = raw.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{line_no} JSON 解析失败: {exc}") from exc
            if not isinstance(row, dict):
                raise ValueError(f"{path}:{line_no} 不是 JSON 对象")
            rows.append(row)
    return rows


def _first_value(row: Dict[str, Any], keys: Sequence[str]) -> Optional[Any]:
    for key in keys:
        value = row.get(key)
        if value is not None and value != "":
            return value
    return None


def _row_id(row: Dict[str, Any], keys: Sequence[str], *, kind: str) -> str:
    value = _first_value(row, keys)
    if value is None:
        raise ValueError(f"{kind} 缺少 id 字段（可用字段：{sorted(row)}）")
    return str(value)


def _row_text(row: Dict[str, Any], keys: Sequence[str], *, kind: str) -> str:
    value = _first_value(row, keys)
    if value is None:
        raise ValueError(f"{kind} 缺少 text 字段（可用字段：{sorted(row)}）")
    return str(value)


def _find_qrels_file(dataset_dir: Path, qrels_split: Optional[str]) -> Path:
    candidates: List[Path] = []
    if qrels_split:
        candidates.extend(
            [
                dataset_dir / "qrels" / f"{qrels_split}.tsv",
                dataset_dir / "qrels" / f"{qrels_split}.txt",
            ]
        )
    candidates.extend(dataset_dir / candidate for candidate in _QRELS_CANDIDATES)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise ValueError(
        f"未找到 qrels 文件（需要 qrels/test.tsv 或 qrels.tsv）: {dataset_dir}"
    )


def _read_qrels(path: Path) -> Dict[str, Dict[str, int]]:
    """解析 qrels TSV；兼容 3 列（BEIR）与 4 列（TREC）格式。"""
    qrels: Dict[str, Dict[str, int]] = {}
    first_data_line = True
    with path.open("r", encoding="utf-8") as handle:
        for line_no, raw in enumerate(handle, start=1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 3:
                parts = line.split()
            if len(parts) < 3:
                raise ValueError(f"{path}:{line_no} qrels 列数不足: {line!r}")

            # 表头：query-id / qid 等（允许前面有空行或注释行）。
            if first_data_line:
                first_data_line = False
                if "query" in parts[0].lower():
                    continue

            if len(parts) >= 4:
                query_id, doc_id, score_text = parts[0], parts[2], parts[3]
            else:
                query_id, doc_id, score_text = parts[0], parts[1], parts[2]

            try:
                score = int(float(score_text))
            except ValueError as exc:
                raise ValueError(
                    f"{path}:{line_no} 相关度不是数字: {score_text!r}"
                ) from exc
            if score <= 0:
                continue
            qrels.setdefault(query_id, {})[doc_id] = max(
                qrels.get(query_id, {}).get(doc_id, 0), score
            )
    return qrels


def load_beir_dataset(
    dataset_dir: Path,
    name: Optional[str] = None,
    qrels_split: Optional[str] = None,
) -> EvalDataset:
    """加载 BEIR 目录格式：corpus.jsonl / queries.jsonl / qrels/*.tsv。"""
    root = Path(dataset_dir)
    if not root.is_dir():
        raise ValueError(f"数据集目录不存在: {root}")

    corpus = [
        CorpusDoc(
            id=_row_id(row, ("_id", "id", "doc_id", "docid"), kind="corpus"),
            text=_row_text(row, ("text", "content", "passage"), kind="corpus"),
            title=str(_first_value(row, ("title", "title_text")) or ""),
        )
        for row in _read_jsonl(root / _CORPUS_FILE)
    ]

    query_rows = _read_jsonl(root / _QUERIES_FILE)
    qrels = _read_qrels(_find_qrels_file(root, qrels_split))

    queries = []
    query_ids = set()
    for row in query_rows:
        query_id = _row_id(
            row, ("_id", "id", "query_id", "query-id", "qid"), kind="query"
        )
        query_ids.add(query_id)
        queries.append(
            EvalQuery(
                id=query_id,
                text=_row_text(row, ("text", "query"), kind="query"),
                relevant=qrels.get(query_id, {}),
            )
        )

    unknown_qrels_queries = set(qrels) - query_ids
    if unknown_qrels_queries:
        sample = sorted(unknown_qrels_queries)[:5]
        raise ValueError(f"qrels 引用了不存在的 query: {sample}")

    dataset = EvalDataset(name=name or root.name, corpus=corpus, queries=queries)
    dataset.validate()
    return dataset


def _read_scope(row: Dict[str, Any], query_id: str) -> List[str]:
    """读取可选的 ``scope_ids``：该 query 的检索范围（corpus 外部 id）。"""
    raw = row.get("scope_ids")
    if raw is None or raw == []:
        return []
    if not isinstance(raw, (list, tuple)):
        raise ValueError(f"scope_ids 必须是数组: query={query_id}")
    return [str(doc_id) for doc_id in raw]


def load_golden_dataset(path: Path, name: Optional[str] = None) -> EvalDataset:
    """加载自建小说 golden set（单个 JSON 文件）。

    期望结构::

        {
          "name": "novel-golden",
          "corpus": [{"id": "n1", "text": "..."}],
          "queries": [
            {"id": "q1", "text": "...", "relevant_ids": ["n1"]}
          ]
        }

    query 可选 ``scope_ids``：非空时该 query 只在这些文档内检索（多书数据集
    按书限定范围），缺省表示使用整次评测的检索范围。
    """
    target = Path(path)
    if not target.is_file():
        raise ValueError(f"golden 数据集文件不存在: {target}")
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"golden 数据集 JSON 解析失败: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("golden 数据集顶层必须是 JSON 对象")

    corpus_rows = payload.get("corpus") or []
    query_rows = payload.get("queries") or []
    corpus = [
        CorpusDoc(
            id=_row_id(row, ("id", "_id", "doc_id"), kind="corpus"),
            text=_row_text(row, ("text", "content"), kind="corpus"),
            title=str(_first_value(row, ("title", "title_text")) or ""),
            # #89：多粒度索引——从 corpus 条目读取粒度（默认 scene）。
            granularity=str(row.get("granularity", "scene")),
        )
        for row in corpus_rows
    ]

    queries: List[EvalQuery] = []
    for row in query_rows:
        query_id = _row_id(row, ("id", "_id", "query_id"), kind="query")
        relevant_ids = row.get("relevant_ids")
        relevant_map = row.get("relevant")
        if relevant_ids is not None:
            if not isinstance(relevant_ids, (list, tuple)):
                raise ValueError(f"relevant_ids 必须是数组: query={query_id}")
            relevant = {str(doc_id): 1 for doc_id in relevant_ids}
        elif isinstance(relevant_map, dict):
            relevant = {str(k): int(v) for k, v in relevant_map.items()}
        elif isinstance(relevant_map, (list, tuple)):
            relevant = {str(doc_id): 1 for doc_id in relevant_map}
        else:
            relevant = {}
        queries.append(
            EvalQuery(
                id=query_id,
                text=_row_text(row, ("text", "query"), kind="query"),
                relevant=relevant,
                reference_answer=(
                    str(row["reference_answer"])
                    if row.get("reference_answer")
                    else None
                ),
                scope=_read_scope(row, query_id),
            )
        )

    dataset = EvalDataset(
        name=name or str(payload.get("name") or target.stem),
        corpus=corpus,
        queries=queries,
    )
    dataset.validate()
    return dataset


def load_eval_dataset(
    dataset_format: str,
    path: Path,
    name: Optional[str] = None,
    qrels_split: Optional[str] = None,
) -> EvalDataset:
    """按格式分发加载：``beir`` 或 ``golden``。"""
    fmt = dataset_format.lower()
    if fmt == "beir":
        return load_beir_dataset(path, name=name, qrels_split=qrels_split)
    if fmt == "golden":
        return load_golden_dataset(path, name=name)
    raise ValueError(f"不支持的评测数据格式: {dataset_format}")


def write_beir_dataset(dataset: EvalDataset, out_dir: Path) -> None:
    """把 EvalDataset 写成 BEIR 目录（供 HuggingFace 导出复用）。"""
    root = Path(out_dir)
    root.mkdir(parents=True, exist_ok=True)

    corpus_lines = [
        json.dumps(
            {"_id": doc.id, "text": doc.text, "title": doc.title},
            ensure_ascii=False,
        )
        for doc in dataset.corpus
    ]
    (root / _CORPUS_FILE).write_text(
        "\n".join(corpus_lines) + ("\n" if corpus_lines else ""),
        encoding="utf-8",
    )

    query_lines = [
        json.dumps({"_id": query.id, "text": query.text}, ensure_ascii=False)
        for query in dataset.queries
    ]
    (root / _QUERIES_FILE).write_text(
        "\n".join(query_lines) + ("\n" if query_lines else ""),
        encoding="utf-8",
    )

    qrels_dir = root / "qrels"
    qrels_dir.mkdir(parents=True, exist_ok=True)
    qrels_lines = ["query-id\tcorpus-id\tscore"]
    for query in dataset.queries:
        for doc_id, score in query.relevant.items():
            if int(score) > 0:
                qrels_lines.append(f"{query.id}\t{doc_id}\t{int(score)}")
    (qrels_dir / "test.tsv").write_text(
        "\n".join(qrels_lines) + "\n", encoding="utf-8"
    )
