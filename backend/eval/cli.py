"""评测命令行入口。

在 ``backend`` 目录执行::

    # 1. 创建独立评测库（可选；也可手动 createdb）
    python -m eval.cli init-db --postgres-db knowledge_eval

    # 2. 干跑：只校验数据集，不连库
    python -m eval.cli retrieve --format beir --dataset tests/fixtures/eval/tiny_beir --dry-run

    # 3. 检索层评测（默认 dense / bm25 / 混合）
    python -m eval.cli retrieve --format beir \
        --dataset /path/to/beir --strategies dense,bm25,dense+bm25 --k 10

    # 4. 真实 RAG 端到端评测（禁止 MockLLM）
    python -m eval.cli rag --dataset tests/fixtures/eval/tiny_golden.json --save-per-query

    # 5. 从 HuggingFace 导出 C-MTEB 数据集到 BEIR 目录
    python -m eval.cli prepare-hf --name C-MTEB/DuRetrieval --out /path/to/beir
"""
import argparse
import asyncio
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Sequence


def _add_db_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--postgres-db",
        default="docqa",
        help="评测数据库名（默认 docqa 业务库；评测语料以 source=eval 标记隔离）",
    )
    parser.add_argument("--postgres-host", default=None)
    parser.add_argument("--postgres-port", type=int, default=None)
    parser.add_argument("--postgres-user", default=None)
    parser.add_argument("--postgres-password", default=None)


def _add_embedding_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--embedding-provider",
        choices=["local", "http", "mock"],
        default=None,
        help="embedding provider；评测检索质量请用 local/http，mock 仅用于链路自检",
    )
    parser.add_argument("--embedding-model", default=None)
    parser.add_argument("--embedding-api-url", default=None)
    parser.add_argument("--embedding-dim", type=int, default=None)


def _add_embedding_profile_args(parser: argparse.ArgumentParser) -> None:
    """复用业务库里的「词嵌入配置」（与线上检索同一份配置）。"""
    parser.add_argument(
        "--embedding-profile",
        default=None,
        metavar="ID|default",
        help="复用数据库中的词嵌入配置：default 用默认配置，或传配置 id；"
        "不传则沿用 settings 决定的全局 provider",
    )
    parser.add_argument(
        "--embedding-config-db",
        default="docqa",
        help="词嵌入配置所在的业务库名（默认 docqa，只读）",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m eval.cli",
        description="RAG 检索层与真实端到端质量/时延评测",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    retrieve = sub.add_parser("retrieve", help="加载数据集并跑检索层评测")
    retrieve.add_argument("--format", choices=["beir", "golden"], default="beir")
    retrieve.add_argument("--dataset", required=True, help="BEIR 目录或 golden JSON 文件")
    retrieve.add_argument("--name", default=None, help="覆盖数据集名")
    retrieve.add_argument("--qrels-split", default=None, help="指定 qrels 分片名")
    retrieve.add_argument(
        "--strategies",
        default="dense,bm25,dense+bm25",
        help="逗号分隔的策略组合；用 + 表示混合，如 dense,bm25,dense+bm25",
    )
    retrieve.add_argument("--k", type=int, default=10)
    retrieve.add_argument("--retrieval-top-k", type=int, default=None)
    retrieve.add_argument("--fused-top-n", type=int, default=None)
    retrieve.add_argument("--final-top-n", type=int, default=None)
    retrieve.add_argument(
        "--rerank",
        choices=["none", "llm", "cross-encoder", "remote"],
        default="none",
        help="重排方式：none=直通（默认，历史口径）；llm=LLM 重排；"
        "cross-encoder=本地专用重排模型（可离线评测）；"
        "remote=数据库默认远程重排配置",
    )
    retrieve.add_argument(
        "--planner",
        choices=["static", "llm", "rules"],
        default="static",
        help="查询规划：static=原问题单查询（默认，历史口径）；"
        "llm=真实 QueryPlanner（需数据库默认模型配置）；"
        "rules=规则化正交维度分解（#88，零 LLM 调用）",
    )
    retrieve.add_argument(
        "--evidence-loop",
        choices=["off", "on"],
        default="off",
        help="证据循环：off=不补充检索（默认，历史口径）；"
        "on=真实 EvidenceAgent 循环（需数据库默认模型配置）",
    )
    retrieve.add_argument(
        "--diversity",
        choices=["off", "on"],
        default="off",
        help="重排后是否按 MMR 去冗余（#87）：off=直接截断（默认）；"
        "on=按相关度与多样性折中重选",
    )
    retrieve.add_argument(
        "--diversity-lambda",
        type=float,
        default=0.7,
        help="MMR 相关度/多样性权衡，1.0 等价纯相关度（默认 0.7）",
    )
    retrieve.add_argument(
        "--query-timeout-sec",
        type=float,
        default=30.0,
        help="单 query 超时上限；超时按该上限计入时延分布",
    )
    retrieve.add_argument(
        "--warmup",
        type=int,
        default=1,
        help="每种策略预热 query 数；首次预热作为冷启动单列",
    )
    retrieve.add_argument(
        "--with-qrels-only",
        action="store_true",
        help="只保留有相关标注的 query，并在 --limit-queries 之前过滤",
    )
    retrieve.add_argument("--limit-queries", type=int, default=None)
    retrieve.add_argument(
        "--scope",
        choices=["manifest", "all"],
        default="manifest",
        help=(
            "检索范围：manifest=只检索本次评测文档；"
            "all=检索业务库中所有评测语料（source=eval，不含用户文档）"
        ),
    )
    retrieve.add_argument("--work-dir", default=None)
    retrieve.add_argument("--output", default=None)
    retrieve.add_argument("--batch-size", type=int, default=32)
    retrieve.add_argument(
        "--no-reset",
        action="store_true",
        help="复用已有 manifest，不重建索引",
    )
    retrieve.add_argument(
        "--dry-run", action="store_true", help="只校验数据集并打印统计，不连库"
    )
    retrieve.add_argument(
        "--save-per-query", action="store_true", help="在 JSON 中保存逐 query 排序"
    )
    _add_db_args(retrieve)
    _add_embedding_args(retrieve)
    _add_embedding_profile_args(retrieve)

    rag = sub.add_parser("rag", help="真实 RAGService 流式端到端质量与时延评测")
    rag.add_argument("--format", choices=["golden"], default="golden")
    rag.add_argument("--dataset", required=True, help="含 reference_answer 的 golden JSON")
    rag.add_argument("--name", default=None)
    rag.add_argument("--top-k", type=int, default=5)
    rag.add_argument("--limit-queries", type=int, default=None)
    rag.add_argument("--query-timeout-sec", type=float, default=120.0)
    rag.add_argument("--warmup", type=int, default=1)
    rag.add_argument(
        "--llm-config-db",
        default="docqa",
        help="只读加载默认真实模型配置的业务库名",
    )
    rag.add_argument("--work-dir", default=None)
    rag.add_argument("--output", default=None)
    rag.add_argument("--batch-size", type=int, default=32)
    rag.add_argument("--no-reset", action="store_true")
    rag.add_argument("--save-per-query", action="store_true")
    _add_db_args(rag)
    _add_embedding_args(rag)
    _add_embedding_profile_args(rag)

    prepare = sub.add_parser(
        "prepare-hf", help="从 HuggingFace 数据集导出 BEIR 目录"
    )
    prepare.add_argument("--name", required=True, help="HuggingFace 数据集名")
    prepare.add_argument("--config", default=None, help="数据集 config 名")
    prepare.add_argument(
        "--qrels-name",
        default=None,
        help="独立的 qrels 数据集名（如 BeIR/scifact-qrels）；不传则从主数据集内找",
    )
    prepare.add_argument("--out", required=True, help="输出 BEIR 目录")

    init_db = sub.add_parser(
        "init-db", help="创建目标数据库（已存在则跳过；表结构由应用启动时迁移）"
    )
    _add_db_args(init_db)
    return parser


def _set_env(args: argparse.Namespace) -> None:
    """在导入 app 模块前设置环境变量（settings 在 import 时缓存）。"""
    # 评测默认关闭 SQL echo，避免报告被 SQLAlchemy 日志淹没；
    # 需要排查 SQL 时可在外部显式设置 APP_ENV=development。
    os.environ.setdefault("APP_ENV", "production")
    env_map = {
        "POSTGRES_DB": args.postgres_db,
        "POSTGRES_HOST": args.postgres_host,
        "POSTGRES_PORT": args.postgres_port,
        "POSTGRES_USER": args.postgres_user,
        "POSTGRES_PASSWORD": args.postgres_password,
        "EMBEDDING_PROVIDER": args.embedding_provider,
        "EMBEDDING_MODEL": args.embedding_model,
        "EMBEDDING_API_URL": args.embedding_api_url,
        "EMBEDDING_DIM": args.embedding_dim,
    }
    for key, value in env_map.items():
        if value is not None:
            os.environ[key] = str(value)


def _parse_strategy_sets(raw: str) -> List[List[str]]:
    """``dense,bm25,dense+bm25`` → ``[["dense"], ["bm25"], ["dense","bm25"]]``。"""
    groups: List[List[str]] = []
    for part in raw.split(","):
        names = [name.strip() for name in part.split("+") if name.strip()]
        if not names:
            continue
        groups.append(list(dict.fromkeys(names)))
    if not groups:
        raise SystemExit("至少需要一个检索策略")
    return groups


def _print_stats(stats: dict) -> None:
    print(f"数据集: {stats['name']}")
    print(f"  corpus passages: {stats['corpus_count']}")
    print(f"  queries:         {stats['query_count']}")
    print(f"  有 qrels 的 query: {stats['queries_with_qrels']}")
    print(f"  qrels 条目:      {stats['qrels_count']}")
    print(f"  平均相关文档数:  {stats['avg_relevant_per_query']:.2f}")


async def _load_embedding_profile(args: argparse.Namespace):
    """读取业务库中的词嵌入配置，返回 ``(provider, 模型名, 配置 id)``。

    ``--embedding-profile default`` 表示使用默认配置；库里没有默认配置时
    直接停止，避免用 settings 里的全局模型冒充线上模型。配置不可用（密钥
    失效、端点报错、维度不一致）同样停止，不降级。
    """
    target = (getattr(args, "embedding_profile", None) or "").strip()
    if not target:
        return None, None, None

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from app.core.config import get_settings
    from app.models.embedding_profile import EmbeddingProfile
    from app.services import embedding_profile as profile_service

    settings = get_settings()
    source_url = (
        f"postgresql+asyncpg://{settings.postgres_user}:"
        f"{settings.postgres_password}@{settings.postgres_host}:"
        f"{settings.postgres_port}/{args.embedding_config_db}"
    )
    engine = create_async_engine(source_url)
    try:
        async with AsyncSession(engine) as db:
            if target == "default":
                result = await db.execute(
                    select(EmbeddingProfile).where(
                        EmbeddingProfile.is_default.is_(True)
                    )
                )
                row = result.scalars().first()
                if row is None:
                    raise SystemExit(
                        "数据库中没有任何默认词嵌入配置，已停止评测："
                        "请先在模型管理中把一条词嵌入配置设为默认"
                    )
            else:
                row = await profile_service.get_profile_row(db, target)
                if row is None:
                    raise SystemExit(f"词嵌入配置 {target} 不存在，已停止评测")
            dim = await profile_service.probe_profile_dimension(db, row.id)
            provider = await profile_service.build_index_provider(db, row, dim=dim)
            return provider, row.model or "", row.id
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 — 配置不可用必须停止，不能静默降级
        raise SystemExit(
            f"加载词嵌入配置 {target!r} 失败，已停止评测: {exc}"
        ) from exc
    finally:
        await engine.dispose()


async def _resolve_scope_document_ids(
    scope: str, ingest
) -> Optional[List[int]]:
    """按 --scope 决定检索范围的文档 id 列表。

    - manifest：只检索本次评测写入的文档；
    - all：检索业务库中所有评测语料（source=eval），绝不包含用户文档。
    """
    if scope == "manifest":
        return ingest.document_ids
    from sqlalchemy import select

    from app.core.database import get_session_maker
    from app.models.document import DOCUMENT_SOURCE_EVAL, Document

    session_maker = get_session_maker()
    async with session_maker() as db:
        result = await db.execute(
            select(Document.id).where(Document.source == DOCUMENT_SOURCE_EVAL)
        )
        return [int(row) for row in result.scalars().all()]


async def _load_default_model_profile() -> Optional[dict]:
    """读取业务库默认模型配置并解密密钥；无默认配置返回 ``None``。"""
    from sqlalchemy import select

    from app.core.database import get_session_maker
    from app.models.model_profile import ModelProfile
    from app.services import secret_store

    session_maker = get_session_maker()
    async with session_maker() as db:
        result = await db.execute(
            select(ModelProfile).where(ModelProfile.is_default.is_(True))
        )
        profile = result.scalars().first()
        if profile is None:
            return None
        api_key = await secret_store.get_secret(db, profile.secret_ref)
    return {
        "name": profile.name,
        "base_url": profile.base_url,
        "model": profile.model,
        "api_key": api_key or "",
    }


async def _preflight_llm() -> None:
    """用当前运行时模型做一次最小调用，确认评测真的走到了 LLM。"""
    from app.services.llm import get_llm_provider

    await asyncio.wait_for(
        get_llm_provider(None).chat(
            messages=[{"role": "user", "content": "只回复两个字：可用"}],
            temperature=0.0,
        ),
        timeout=60,
    )


async def _ensure_llm_ready() -> None:
    """加载数据库默认模型并探活；缺失或不可用直接终止，避免静默退化。"""
    profile = await _load_default_model_profile()
    if profile is None:
        raise SystemExit(
            "--planner llm / --evidence-loop on 需要数据库中的默认模型配置"
        )
    if not profile.get("api_key"):
        raise SystemExit("默认模型配置缺少可用密钥，无法评测 LLM 环节")

    from app.services.runtime_config import RuntimeModelConfig, set_runtime_model

    set_runtime_model(
        RuntimeModelConfig(
            provider_type="openai",
            base_url=profile.get("base_url") or "",
            model_name=profile.get("model") or "",
            api_key=profile["api_key"],
        )
    )
    print(
        f"评测 LLM 配置: name={profile.get('name')} "
        f"base_url={profile.get('base_url')} model={profile.get('model')}"
    )
    try:
        await _preflight_llm()
    except Exception as exc:  # noqa: BLE001 — 探活失败必须终止评测
        raise SystemExit(f"默认模型配置探活失败，评测无法继续: {exc}") from exc


async def _load_reranker(kind: str):
    """按评测参数构造重排器；远程缺配置时停止，避免误跑成无重排。"""
    if kind == "llm":
        from app.services.retrieval.reranker import LLMReranker

        return LLMReranker()
    if kind == "cross-encoder":
        from app.services.retrieval.cross_encoder import CrossEncoderReranker

        return CrossEncoderReranker()
    if kind != "remote":
        return None

    from app.core.database import get_session_maker
    from app.services.rerank_profile import build_default_reranker

    session_maker = get_session_maker()
    async with session_maker() as db:
        reranker = await build_default_reranker(db)
    if reranker is None:
        raise SystemExit("--rerank remote 需要数据库中的默认远程重排配置")
    print(f"远程重排配置: base_url={reranker.base_url} model={reranker.model}")
    return reranker


async def _run_retrieve(args: argparse.Namespace) -> None:
    from app.core.config import get_settings
    from app.services.retrieval.embedding_plan import (
        EmbeddingProfileResolutionError,
    )
    from eval.datasets import EvalDataset, dataset_stats, load_eval_dataset
    from eval.ingest import dataset_slug, ingest_dataset
    from eval.report import (
        EvalReport,
        print_summary,
        write_report,
        write_trec_runs,
    )
    from eval.runner import evaluate_dataset

    dataset = load_eval_dataset(
        args.format, Path(args.dataset), name=args.name, qrels_split=args.qrels_split
    )
    if args.with_qrels_only:
        positive_qrels = dataset.qrels()
        dataset = EvalDataset(
            name=dataset.name,
            corpus=dataset.corpus,
            queries=[query for query in dataset.queries if query.id in positive_qrels],
        )
        dataset.validate()
    if args.limit_queries:
        if args.limit_queries <= 0:
            raise SystemExit("--limit-queries 必须为正整数")
        dataset = EvalDataset(
            name=dataset.name,
            corpus=dataset.corpus,
            queries=dataset.queries[: args.limit_queries],
        )
        dataset.validate()

    stats = dataset_stats(dataset)
    _print_stats(stats)
    strategy_sets = _parse_strategy_sets(args.strategies)
    print(f"策略组合: {', '.join('+'.join(group) for group in strategy_sets)}")
    print(f"指标截断 k: {args.k}")

    if args.dry_run:
        print("dry-run：数据集校验通过，未连接数据库、未执行检索。")
        return

    settings = get_settings()
    provider, profile_model, profile_id = await _load_embedding_profile(args)
    if settings.embedding_provider == "mock" and provider is None:
        print("警告：embedding_provider=mock 只适合链路自检，检索指标没有参考价值。")
    if provider is not None:
        print(
            f"词嵌入配置: id={profile_id} model={provider.model_name} "
            f"dim={provider.dim}（来自库 {args.embedding_config_db}）"
        )
    effective_provider = settings.embedding_provider if provider is None else "http"
    effective_model = settings.embedding_model if provider is None else profile_model
    print(
        f"评测环境: db={settings.postgres_db} "
        f"embedding={effective_provider}/{effective_model} "
        f"dim={provider.dim if provider is not None else settings.embedding_dim}"
    )

    work_dir = Path(
        args.work_dir or f"eval_work/{dataset_slug(dataset.name)}"
    )
    ingest = await ingest_dataset(
        dataset,
        work_dir,
        batch_size=args.batch_size,
        reset=not args.no_reset,
        dataset_format=args.format,
        provider=provider,
        embedding_profile_id=profile_id,
    )
    print(
        f"评测语料就绪: corpus={ingest.corpus_count} "
        f"documents={len(ingest.document_ids)} "
        f"耗时={ingest.elapsed_sec:.2f}s manifest={ingest.manifest_path}"
    )

    document_ids = await _resolve_scope_document_ids(args.scope, ingest)
    reranker = await _load_reranker(args.rerank)
    # 规划/证据循环都要真实 LLM；先探活再跑，避免整批静默退化。
    evidence_loop = args.evidence_loop == "on"
    planner = None
    if args.planner == "llm" or evidence_loop:
        await _ensure_llm_ready()
    if args.planner == "llm":
        from app.services.retrieval.planner import QueryPlanner

        planner = QueryPlanner()
    elif args.planner == "rules":
        from app.services.retrieval.rule_planner import RulePlanner

        planner = RulePlanner()
    try:
        results = await evaluate_dataset(
            dataset,
            ingest.document_to_external,
            document_ids,
            strategy_sets,
            args.k,
            reranker=reranker,
            planner=planner,
            evidence_loop=evidence_loop,
            diversity_lambda=(
                args.diversity_lambda if args.diversity == "on" else None
            ),
            retrieval_top_k=args.retrieval_top_k,
            fused_top_n=args.fused_top_n,
            final_top_n=args.final_top_n,
            timeout_sec=args.query_timeout_sec,
            warmup=args.warmup,
        )
    except EmbeddingProfileResolutionError as exc:
        # 配置失效：建索引与检索模型已不一致，停止评测并给出明确错误。
        print(f"错误: {exc}", file=sys.stderr)
        print(
            "评测语料的向量是用某个 embedding_profile 建的，但检索时该配置已"
            "不存在或不可用。请恢复配置或用 --no-reset=false 重建索引后重试。",
            file=sys.stderr,
        )
        raise SystemExit(2) from exc

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = Path(
        args.output or f"eval-results/{dataset_slug(dataset.name)}-{timestamp}"
    )
    report = EvalReport(
        dataset=dataset.name,
        corpus_count=dataset.corpus_count,
        query_count=dataset.query_count,
        evaluated_query_count=stats["queries_with_qrels"],
        k=args.k,
        embedding_provider=effective_provider,
        embedding_model=effective_model,
        db_name=settings.postgres_db,
        strategies=results,
        config={
            "format": args.format,
            "scope": args.scope,
            "strategies": args.strategies,
            "retrieval_top_k": args.retrieval_top_k or args.k,
            "fused_top_n": args.fused_top_n or args.k,
            "final_top_n": args.final_top_n or settings.retrieval_final_top_n,
            "rerank": args.rerank,
            "planner": args.planner,
            "evidence_loop": args.evidence_loop,
            "diversity": args.diversity,
            "diversity_lambda": args.diversity_lambda,
            "query_timeout_sec": args.query_timeout_sec,
            "warmup": args.warmup,
            "limit_queries": args.limit_queries,
            "with_qrels_only": args.with_qrels_only,
            "batch_size": args.batch_size,
            "embedding_profile_id": profile_id,
        },
    )
    write_report(report, out_dir, save_per_query=args.save_per_query)
    write_trec_runs(report, out_dir)
    print_summary(report)
    print(f"报告目录: {out_dir}")


async def _load_real_llm(args: argparse.Namespace):
    """从指定业务库只读加载默认模型，并拒绝任何 Mock provider。"""
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from app.core.config import get_settings
    from app.services.llm import (
        get_llm_provider,
        is_llm_configured,
        reset_providers,
    )
    from app.services.model_profile import sync_runtime_from_db
    from eval.rag_runner import ensure_real_llm_provider

    settings = get_settings()
    source_url = (
        f"postgresql+asyncpg://{settings.postgres_user}:"
        f"{settings.postgres_password}@{settings.postgres_host}:"
        f"{settings.postgres_port}/{args.llm_config_db}"
    )
    engine = create_async_engine(source_url)
    try:
        async with AsyncSession(engine) as session:
            await sync_runtime_from_db(session)
    except Exception as exc:  # noqa: BLE001 — 模型配置错误应整批失败
        raise SystemExit(
            f"无法从库 {args.llm_config_db!r} 加载真实模型配置: {exc}"
        ) from exc
    finally:
        await engine.dispose()

    reset_providers()
    configured, reason = is_llm_configured()
    if not configured:
        raise SystemExit(f"真实 LLM 未配置：{reason}")
    provider = get_llm_provider()
    ensure_real_llm_provider(provider)
    from app.services.runtime_config import get_runtime_model

    return get_runtime_model()


async def _run_rag(args: argparse.Namespace) -> None:
    from app.core.config import get_settings
    from app.services.rag import RAGService
    from eval.datasets import EvalDataset, dataset_stats, load_eval_dataset
    from eval.ingest import dataset_slug, ingest_dataset
    from eval.rag_runner import evaluate_rag_dataset
    from eval.report import RagEvalReport, print_summary, write_report
    from eval.trulens_adapter import SubprocessTruLensJudge

    dataset = load_eval_dataset(args.format, Path(args.dataset), name=args.name)
    if args.limit_queries:
        if args.limit_queries <= 0:
            raise SystemExit("--limit-queries 必须为正整数")
        dataset = EvalDataset(
            name=dataset.name,
            corpus=dataset.corpus,
            queries=dataset.queries[: args.limit_queries],
        )
        dataset.validate()
    if args.top_k <= 0:
        raise SystemExit("--top-k 必须为正整数")
    _print_stats(dataset_stats(dataset))

    runtime = await _load_real_llm(args)
    print(f"真实回答/评审模型: {runtime.provider_type}/{runtime.model_name}")
    settings = get_settings()
    # 与 retrieve 一致：指定词嵌入配置时用它建索引，并把配置 id 写进文档，
    # 检索阶段才能按同一配置解析模型，避免建索引与检索用错模型。
    provider, profile_model, profile_id = await _load_embedding_profile(args)
    work_dir = Path(args.work_dir or f"eval_work/{dataset_slug(dataset.name)}")
    ingest = await ingest_dataset(
        dataset,
        work_dir,
        batch_size=args.batch_size,
        reset=not args.no_reset,
        dataset_format=args.format,
        provider=provider,
        embedding_profile_id=profile_id,
    )
    print(
        f"评测语料就绪: corpus={ingest.corpus_count} "
        f"documents={len(ingest.document_ids)}"
    )

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = Path(args.output or f"eval-results/{dataset_slug(dataset.name)}-rag-{timestamp}")
    try:
        judge = SubprocessTruLensJudge(
            database_path=out_dir / "trulens.sqlite",
            app_name=dataset_slug(dataset.name),
            runtime=runtime,
        )
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc

    started = time.perf_counter()
    try:
        run = await evaluate_rag_dataset(
            dataset,
            document_ids=ingest.document_ids,
            service_factory=RAGService,
            judge=judge,
            top_k=args.top_k,
            timeout_sec=args.query_timeout_sec,
            warmup=args.warmup,
            external_to_document=ingest.external_to_document,
        )
    finally:
        judge.close()
    elapsed = time.perf_counter() - started
    report = RagEvalReport(
        dataset=dataset.name,
        corpus_count=dataset.corpus_count,
        query_count=dataset.query_count,
        top_k=args.top_k,
        embedding_provider="http" if provider is not None else settings.embedding_provider,
        embedding_model=profile_model or settings.embedding_model,
        db_name=settings.postgres_db,
        llm_model=runtime.model_name,
        judge_model=runtime.model_name,
        run=run,
        config={
            "format": args.format,
            "query_timeout_sec": args.query_timeout_sec,
            "warmup": args.warmup,
            "limit_queries": args.limit_queries,
            "no_reset": args.no_reset,
            "llm_config_db": args.llm_config_db,
            "strategies": "all_enabled",
            "retrieval_fused_top_n": settings.retrieval_fused_top_n,
            "evidence_max_iterations": settings.evidence_max_iterations,
            "run_elapsed_sec": elapsed,
            "trulens_db": str(out_dir / "trulens.sqlite"),
            "mock_llm": False,
            "embedding_profile_id": profile_id or "",
        },
    )
    write_report(report, out_dir, save_per_query=args.save_per_query)
    print_summary(report)
    print(f"报告目录: {out_dir}")


async def _run_init_db(args: argparse.Namespace) -> None:
    import asyncpg

    from app.core.config import get_settings

    # 未显式传参时沿用 .env/settings 的连接信息，避免回落到 localhost:5432。
    settings = get_settings()
    db_name = args.postgres_db or settings.postgres_db
    if not re.fullmatch(r"[A-Za-z0-9_\-]+", db_name or ""):
        raise SystemExit(f"非法数据库名: {db_name!r}")

    connect_kwargs = {"database": "postgres"}
    connect_kwargs["host"] = args.postgres_host or settings.postgres_host
    connect_kwargs["port"] = args.postgres_port or settings.postgres_port
    connect_kwargs["user"] = args.postgres_user or settings.postgres_user
    if args.postgres_password or settings.postgres_password:
        connect_kwargs["password"] = (
            args.postgres_password or settings.postgres_password
        )

    conn = await asyncpg.connect(**connect_kwargs)
    try:
        exists = await conn.fetchval(
            "SELECT 1 FROM pg_database WHERE datname = $1", db_name
        )
        if exists:
            print(f"数据库 {db_name} 已存在")
        else:
            await conn.execute(f'CREATE DATABASE "{db_name}"')
            print(f"已创建数据库 {db_name}")
    finally:
        await conn.close()


def _run_prepare_hf(args: argparse.Namespace) -> None:
    from eval.hf import export_hf_dataset

    try:
        dataset = export_hf_dataset(
            args.name,
            Path(args.out),
            config=args.config,
            qrels_dataset_name=args.qrels_name,
        )
    except ImportError as exc:
        raise SystemExit(
            "缺少 datasets 依赖，请先执行 make eval-install 或 pip install datasets"
        ) from exc
    print(
        f"已导出 {dataset.name}: corpus={dataset.corpus_count} "
        f"queries={dataset.query_count} → {args.out}"
    )


def main(argv: Optional[Sequence[str]] = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command in {"retrieve", "rag"}:
        _set_env(args)
    if args.command == "retrieve":
        asyncio.run(_run_retrieve(args))
    elif args.command == "rag":
        asyncio.run(_run_rag(args))
    elif args.command == "init-db":
        asyncio.run(_run_init_db(args))
    elif args.command == "prepare-hf":
        _run_prepare_hf(args)


if __name__ == "__main__":
    main()
