"""DetectiveQA 单本小说 → 现有评测数据集（golden JSON）转换。

设计要点：

- DetectiveQA 的正文段落带 ``[n]`` 编号前缀，标注里的 ``clue_position`` /
  ``answer_position`` 就是这些编号（1 起）。中文版存在跨行段落，必须按
  ``[n]`` 标记切段，不能按换行切；编号与序号不一致时直接报错，不猜测；
- 一个数据集只放一本小说：评测 CLI 用整个数据集的 document_ids 检索，
  混入多本书会变成「跨书找证据」，既不是论文口径也无法解释；
- ``retrieval`` 模式只把问题当 query（选项文本是干扰项，混进 query 会污染
  检索）；``rag`` 模式把选项和作答要求拼进 query，供多选题判定使用；
- qrels 取 ``clue_position``（>0，去掉推理步）并上 ``answer_position``，
  即「证据段落召回」口径。

用法（在 ``backend`` 目录）::

    python -m eval.detectiveqa --novel-id 117 --mode retrieval
    python -m eval.detectiveqa --novel-id 117 --mode rag
"""
import argparse
import json
import re
import ssl
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from eval.datasets import CorpusDoc, EvalDataset, EvalQuery, dataset_stats

HF_BASE = "https://huggingface.co/datasets/Phospheneser/DetectiveQA/resolve/main"
HF_TREE = "https://huggingface.co/api/datasets/Phospheneser/DetectiveQA/tree/main"

# 段落前缀：[123] 正文
_PARAGRAPH_RE = re.compile(r"^\[(\d+)\]\s*(.*)$")

_OPTION_LETTERS = ("A", "B", "C", "D")


def _ssl_context() -> ssl.SSLContext:
    """优先用 certifi 根证书，避免系统 Python 缺证书链导致下载失败。"""
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001 — 无 certifi 时退回默认上下文
        return ssl.create_default_context()


def _fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, context=_ssl_context(), timeout=60) as resp:
        return resp.read()


def _resolve_novel_file(novel_id: int, lang: str, cache_dir: Path) -> Path:
    """定位并缓存 ``novel_data_*/{id}-*.txt``（文件名含中文书名，需查树）。"""
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached = sorted(cache_dir.glob(f"{novel_id}-*.txt"))
    if cached:
        return cached[0]

    tree = json.loads(_fetch(f"{HF_TREE}/novel_data_{lang}").decode("utf-8"))
    matches = [
        item["path"]
        for item in tree
        if Path(item["path"]).name.startswith(f"{novel_id}-")
    ]
    if not matches:
        raise SystemExit(f"novel_data_{lang} 中找不到 novel_id={novel_id} 的正文")
    remote = matches[0]
    target = cache_dir / Path(remote).name
    target.write_bytes(_fetch(f"{HF_BASE}/{urllib.parse.quote(remote)}"))
    return target


def _resolve_anno_file(novel_id: int, lang: str, cache_dir: Path) -> Path:
    """优先人工标注；没有人工标注时退回 AI 辅助标注（记录来源）。"""
    cache_dir.mkdir(parents=True, exist_ok=True)
    for kind in ("human_anno", "AIsup_anno"):
        target = cache_dir / f"anno_{kind}_{novel_id}.json"
        if target.is_file():
            return target
        try:
            payload = _fetch(f"{HF_BASE}/anno_data_{lang}/{kind}/{novel_id}.json")
        except Exception:  # noqa: BLE001 — 该标注类型不存在时尝试下一种
            continue
        target.write_bytes(payload)
        return target
    raise SystemExit(f"找不到 novel_id={novel_id} 的标注文件（lang={lang}）")


def parse_paragraphs(raw: str) -> List[str]:
    """按 ``[n]`` 标记切段，返回去掉编号的正文；编号必须连续且从 1 开始。"""
    paragraphs: List[str] = []
    expected = 1
    for line in raw.splitlines():
        stripped = line.strip()
        match = _PARAGRAPH_RE.match(stripped)
        if match:
            number = int(match.group(1))
            if number != expected:
                raise ValueError(
                    f"段落编号不连续：期望 {expected}，实际 {number}"
                )
            expected += 1
            paragraphs.append(match.group(2).strip())
            continue
        # 编号段落的折行（中文版常见）：并入上一段。
        if paragraphs and stripped:
            paragraphs[-1] = f"{paragraphs[-1]} {stripped}"
    if not paragraphs:
        raise ValueError("未解析到任何段落")
    return paragraphs


def _load_annotation(path: Path, novel_id: int) -> Dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    entries = payload if isinstance(payload, list) else [payload]
    for entry in entries:
        if int(entry.get("novel_id", -1)) == novel_id:
            return entry
    raise ValueError(f"标注文件中没有 novel_id={novel_id}: {path}")


def _query_text(question: str, options: Dict[str, str], lang: str) -> str:
    """rag 模式：问题 + 选项 + 只输出字母的指令。"""
    lines = [question.strip(), "", "Options:"]
    for letter in _OPTION_LETTERS:
        lines.append(f"{letter}. {str(options.get(letter, '')).strip()}")
    lines.append("")
    if lang == "zh":
        lines.append("请只回答正确选项的字母（A/B/C/D），不要输出其他内容。")
    else:
        lines.append(
            "Answer with the letter of the correct option (A/B/C/D) only, "
            "no other text."
        )
    return "\n".join(lines)


def chunk_paragraphs(
    paragraphs: List[str], chunk_chars: int
) -> Tuple[List[str], Dict[int, int]]:
    """把相邻段落顺序合并成约 ``chunk_chars`` 字的块。

    返回 ``(块文本列表, {1-based 段落号: 0-based 块序号})``。用于把评测粒度
    从「一段一文档」对齐到线上 500 字 chunk，同时保留证据段落到块的映射。
    """
    chunks: List[str] = []
    para_to_chunk: Dict[int, int] = {}
    buffer: List[str] = []
    size = 0
    for index, text in enumerate(paragraphs, start=1):
        buffer.append(text)
        size += len(text)
        para_to_chunk[index] = len(chunks)
        if size >= chunk_chars:
            chunks.append("\n".join(buffer))
            buffer, size = [], 0
    if buffer:
        chunks.append("\n".join(buffer))
    return chunks, para_to_chunk


def build_dataset(
    novel_id: int,
    lang: str,
    paragraphs: List[str],
    annotation: Dict[str, Any],
    *,
    mode: str,
    chunk_chars: int = 0,
) -> EvalDataset:
    """组装 EvalDataset：语料=段落（或合并块），qrels=证据段落对应文档。

    ``chunk_chars>0`` 时按相邻段落合并成块，qrels 同步映射到块 id。
    """
    if chunk_chars > 0:
        texts, para_to_chunk = chunk_paragraphs(paragraphs, chunk_chars)
        corpus = [
            CorpusDoc(id=f"{novel_id}-c{i}", text=text, title=f"novel-{novel_id}")
            for i, text in enumerate(texts, start=1)
        ]

        def doc_id(position: int) -> str:
            # 越界位置返回不存在的 id，沿用原有的 corpus_ids 过滤逻辑。
            chunk = para_to_chunk.get(position)
            suffix = f"c{chunk + 1}" if chunk is not None else f"missing-{position}"
            return f"{novel_id}-{suffix}"

    else:
        corpus = [
            CorpusDoc(id=f"{novel_id}-p{index}", text=text, title=f"novel-{novel_id}")
            for index, text in enumerate(paragraphs, start=1)
        ]

        def doc_id(position: int) -> str:
            return f"{novel_id}-p{position}"

    corpus_ids = {doc.id for doc in corpus}

    queries: List[EvalQuery] = []
    skipped = 0
    for order, item in enumerate(annotation.get("questions", []), start=1):
        positions = {int(value) for value in item.get("clue_position", []) if int(value) > 0}
        answer_position = item.get("answer_position")
        if answer_position is not None and int(answer_position) > 0:
            positions.add(int(answer_position))
        relevant = {doc_id(value) for value in positions}
        relevant &= corpus_ids
        if not relevant:
            skipped += 1
            continue

        answer_letter = str(item.get("answer", "")).strip().upper()
        option_text = str(item.get("options", {}).get(answer_letter, "")).strip()
        question = str(item.get("question", "")).strip()
        text = (
            question
            if mode == "retrieval"
            else _query_text(question, item.get("options", {}), lang)
        )
        queries.append(
            EvalQuery(
                id=f"{novel_id}-q{order}",
                text=text,
                relevant={doc_id: 1 for doc_id in sorted(relevant)},
                reference_answer=f"{answer_letter}. {option_text}",
            )
        )

    if skipped:
        print(f"警告：{skipped} 条问题没有任何有效证据标注，已跳过")
    dataset = EvalDataset(
        name=f"detectiveqa-{novel_id}-{lang}-{mode}",
        corpus=corpus,
        queries=queries,
    )
    dataset.validate()
    return dataset


def write_dataset(dataset: EvalDataset, out_path: Path) -> None:
    """写成 golden JSON（与 eval.datasets.load_golden_dataset 对齐）。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    queries = []
    for query in dataset.queries:
        row = {
            "id": query.id,
            "text": query.text,
            "relevant_ids": sorted(query.relevant),
            "reference_answer": query.reference_answer,
        }
        # 多书数据集每题只在自己那本里检索；单书不必写，保持输出精简。
        if query.scope:
            row["scope_ids"] = list(query.scope)
        queries.append(row)
    payload = {
        "name": dataset.name,
        "corpus": [
            {"id": doc.id, "text": doc.text, "title": doc.title} for doc in dataset.corpus
        ],
        "queries": queries,
    }
    out_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _load_book(novel_id: int, lang: str, cache_dir: Path) -> Tuple[List[str], dict]:
    """下载并解析一本书：返回（段落列表，标注 entry）。"""
    anno_path = _resolve_anno_file(novel_id, lang, cache_dir)
    novel_path = _resolve_novel_file(novel_id, lang, cache_dir)
    paragraphs = parse_paragraphs(novel_path.read_text(encoding="utf-8"))
    annotation = _load_annotation(anno_path, novel_id)
    declared = annotation.get("num_paragraphs")
    if declared is not None and int(declared) != len(paragraphs):
        print(
            f"警告：{novel_id} 标注声明 {declared} 段，实际解析 {len(paragraphs)} 段"
            "（以实际段落数校验证据位置）"
        )
    return paragraphs, annotation


def _select_human_novels(lang: str, target: int, cache_dir: Path) -> List[int]:
    """按题量从多到少挑人工标注小说，直到累计题数达到 ``target``。"""
    tree = json.loads(_fetch(f"{HF_TREE}/anno_data_{lang}/human_anno").decode("utf-8"))
    novel_ids = sorted(int(Path(item["path"]).stem) for item in tree)
    if not novel_ids:
        raise SystemExit(f"anno_data_{lang}/human_anno 为空")

    counts: Dict[int, int] = {}
    for novel_id in novel_ids:
        anno_path = _resolve_anno_file(novel_id, lang, cache_dir)
        try:
            annotation = _load_annotation(anno_path, novel_id)
        except ValueError:
            # 上游数据缺陷：个别文件内容与文件名不一致（如 zh/149.json 实为 117），
            # 跳过并告警，不把重复标注当独立小说计入。
            print(f"警告：{anno_path.name} 内没有 novel_id={novel_id}，已跳过")
            continue
        counts[novel_id] = len(annotation.get("questions", []))

    selected: List[int] = []
    total = 0
    for novel_id, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        selected.append(novel_id)
        total += count
        if total >= target:
            break
    print(f"人工标注可选 {len(counts)} 本 / {sum(counts.values())} 题；"
          f"选中 {len(selected)} 本 / {total} 题，达到目标 {target}")
    return selected


def build_multi_dataset(
    lang: str,
    books: List[Tuple[int, List[str], Dict[str, Any]]],
    *,
    mode: str,
    chunk_chars: int = 0,
) -> EvalDataset:
    """多本小说合成一个数据集；每题 scope 限定在自己那本书的文档内。"""
    corpus: List[CorpusDoc] = []
    queries: List[EvalQuery] = []
    for novel_id, paragraphs, annotation in books:
        single = build_dataset(
            novel_id, lang, paragraphs, annotation, mode=mode, chunk_chars=chunk_chars
        )
        corpus.extend(single.corpus)
        book_ids = [doc.id for doc in single.corpus]
        for query in single.queries:
            queries.append(
                EvalQuery(
                    id=query.id,
                    text=query.text,
                    relevant=query.relevant,
                    reference_answer=query.reference_answer,
                    scope=book_ids,
                )
            )
        print(f"  {novel_id}: 文档 {len(single.corpus)} 题 {len(single.queries)}")

    suffix = f"-chunk{chunk_chars}" if chunk_chars > 0 else ""
    dataset = EvalDataset(
        name=f"detectiveqa-{lang}-{mode}-{len(books)}books{suffix}",
        corpus=corpus,
        queries=queries,
    )
    dataset.validate()
    return dataset


def _default_multi_out(lang: str, mode: str, book_count: int, chunk_chars: int = 0) -> Path:
    """多书数据集的默认输出路径。"""
    suffix = f"-chunk{chunk_chars}" if chunk_chars > 0 else ""
    return Path(
        f"eval_work/public-datasets/detectiveqa-{lang}-{mode}-{book_count}books{suffix}.json"
    )


def _default_out(novel_id: int, lang: str, mode: str) -> Path:
    return Path(
        f"eval_work/public-datasets/detectiveqa-{novel_id}-{lang}-{mode}.json"
    )


def main(argv: Optional[List[str]] = None) -> None:
    parser = argparse.ArgumentParser(description="DetectiveQA → golden 数据集")
    parser.add_argument("--novel-id", type=int, default=None, help="单本小说编号")
    parser.add_argument(
        "--novel-ids", default=None, help="多本小说编号，逗号分隔（如 203,198,209）"
    )
    parser.add_argument(
        "--target-questions",
        type=int,
        default=None,
        help="从人工标注小说中按题量挑选，直到累计达到该题数",
    )
    parser.add_argument("--lang", choices=["en", "zh"], default="en")
    parser.add_argument(
        "--mode",
        choices=["retrieval", "rag"],
        default="retrieval",
        help="retrieval=只用问题文本；rag=问题+选项+作答指令",
    )
    parser.add_argument("--cache-dir", default=None, help="原始文件缓存目录")
    parser.add_argument(
        "--chunk-chars",
        type=int,
        default=0,
        help="相邻段落合并成约 N 字的块（对齐线上 chunk 粒度）；0=保持段落级",
    )
    parser.add_argument("--out", default=None, help="输出 golden JSON 路径")
    args = parser.parse_args(argv)

    cache_dir = Path(
        args.cache_dir or f"eval_work/public-datasets/detectiveqa-raw-{args.lang}"
    )

    explicit_ids = [
        int(value) for value in (args.novel_ids or "").split(",") if value.strip()
    ]
    multi = bool(explicit_ids) or args.target_questions is not None

    if multi:
        selected = explicit_ids or _select_human_novels(
            args.lang, args.target_questions, cache_dir
        )
        books = [
            (novel_id, *_load_book(novel_id, args.lang, cache_dir))
            for novel_id in selected
        ]
        dataset = build_multi_dataset(
            args.lang, books, mode=args.mode, chunk_chars=args.chunk_chars
        )
        out_path = (
            Path(args.out)
            if args.out
            else _default_multi_out(
                args.lang, args.mode, len(books), args.chunk_chars
            )
        )
    else:
        novel_id = args.novel_id if args.novel_id is not None else 117
        paragraphs, annotation = _load_book(novel_id, args.lang, cache_dir)
        dataset = build_dataset(
            novel_id,
            args.lang,
            paragraphs,
            annotation,
            mode=args.mode,
            chunk_chars=args.chunk_chars,
        )
        out_path = (
            Path(args.out) if args.out else _default_out(novel_id, args.lang, args.mode)
        )

    write_dataset(dataset, out_path)

    stats = dataset_stats(dataset)
    print(f"数据集: {stats['name']}")
    print(f"  段落语料: {stats['corpus_count']}")
    print(f"  问题数:   {stats['query_count']}")
    print(f"  有证据标注: {stats['queries_with_qrels']}")
    print(f"  证据段落总数: {stats['qrels_count']}")
    print(f"  平均证据数: {stats['avg_relevant_per_query']:.2f}")
    print(f"输出: {out_path}")


if __name__ == "__main__":
    main()
