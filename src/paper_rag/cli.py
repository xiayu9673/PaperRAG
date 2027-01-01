"""Command-line interface for managing the dual academic RAG knowledge bases."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from paper_rag import __version__, sync_jobs, source_roles
from paper_rag.config import add_mounted_primary_project, load_config, validate_project_name
from paper_rag.feedback import InputProblem, explain
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.platform_utils import ensure_utf8_console
from paper_rag.sync_locks import MUTATION_BUSY


def _load_cli_config(config_arg: str | None):
    """Load config for CLI commands, rejecting an explicitly specified missing `--config` path."""
    if config_arg is not None:
        cfg_path = Path(config_arg).expanduser()
        if not cfg_path.exists() or not cfg_path.is_file():
            raise InputProblem("指定的配置文件不存在。请检查文件位置后再试。")
    return load_config(config_arg)


def _cmd_warmup(args: argparse.Namespace) -> int:
    if args.hf_mirror:
        os.environ["HF_ENDPOINT"] = args.hf_mirror
    cfg = _load_cli_config(args.config)
    cfg.ensure_directories()
    engine = DualKnowledgeEngine(cfg)
    try:
        print(f"正在加载/预热本地离线向量模型: {cfg.embedding.model_name}")
        dim = engine.embedder.warmup()  # type: ignore[attr-defined]
        print(f"向量模型预热成功！维度: {dim}")
        if not args.skip_reranker:
            print(f"正在加载/预热本地离线重排器: {cfg.reranker.model_name}")
            engine.reranker.warmup()  # type: ignore[attr-defined]
            print("重排器预热成功！")
        print("已准备的检索模型可离线使用。云端识别和在线模型服务仍需联网。")
        return 0
    finally:
        engine.close()


def _cmd_sync(args: argparse.Namespace) -> int:
    cfg = _load_cli_config(args.config)
    engine = DualKnowledgeEngine(cfg)
    try:
        output = sync_jobs.submit(
            engine, source="cli", kb=args.kb, project=args.project, force_reindex=args.force,
            background=args.background, request_id=args.request_id, retry_task_id=args.retry_task_id,
        )
        print(json.dumps(output, ensure_ascii=False, indent=2))
        if not args.background and any(report.get("errors") for report in output.values()):
            print("部分资料未同步。请核对失败的文件，再重新同步。", file=sys.stderr)
            return 1
        return 0
    finally:
        engine.close()


def _cmd_search(args: argparse.Namespace) -> int:
    cfg = _load_cli_config(args.config)
    engine = DualKnowledgeEngine(cfg)
    safe_top_k = max(1, min(int(args.top_k), 50))
    try:
        if args.kb == "theory":
            hits = engine.search_theory(
                query=args.query,
                top_k=safe_top_k,
                topic=args.sub_kb or args.topic,
                doc_filter=args.doc_filter,
                mode=args.mode,
                exact_phrase=args.exact,
                rerank=args.rerank,
            )
        else:
            hits = engine.search_primary(
                draft_scope=args.draft_scope,
                query=args.query,
                project=args.project,
                sub_kb=args.sub_kb,
                top_k=safe_top_k,
                doc_filter=args.doc_filter,
                mode=args.mode,
                exact_phrase=args.exact,
                rerank=args.rerank,
            )
        if not hits:
            print("未命中任何片段。")
            return 0
        for i, h in enumerate(hits, start=1):
            scope = f"topic={h.topic}" if args.kb == "theory" else f"project={h.project}"
            if h.draft_basis:
                scope += " · " + source_roles.LABELS[h.draft_basis] + "，请另核原始证据"
            rr = f" rerank={h.rerank_score:.3f}" if h.rerank_score is not None else ""
            print(
                f"[{i}] {h.title} ({h.relative_path}) | doc_id={h.doc_id} chunk=#{h.chunk_index} "
                f"| {scope} | {h.location} |{rr} rrf={h.score:.4f} vec={h.vector_score}"
            )
            preview = h.content.replace("\n", " ")[:180]
            print(f"    {preview}...")
        return 0
    finally:
        engine.close()


def _cmd_status(args: argparse.Namespace) -> int:
    cfg = _load_cli_config(args.config)
    engine = DualKnowledgeEngine(cfg)
    try:
        if args.task_id is not None or args.request_id is not None:
            result = sync_jobs.query(engine, task_id=args.task_id, request_id=args.request_id)
        else:
            result = dict(engine.status(), version=__version__, sync_tasks=sync_jobs.recent(engine, limit=5))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    finally:
        engine.close()


def _cmd_mount_primary(args: argparse.Namespace) -> int:
    cfg = _load_cli_config(args.config)

    with sync_jobs.project_mutation(cfg, args.project_name) as owns:
        if not owns:
            raise InputProblem(MUTATION_BUSY)
        target = add_mounted_primary_project(
            cfg.config_path, args.project_name, Path(args.directory)
        )
    print(f"已将一手资料项目 '{args.project_name}' 只读挂载至: {target}")
    print(f"配置文件已更新: {cfg.config_path}")
    if args.sync:
        engine = DualKnowledgeEngine(_load_cli_config(args.config))
        try:
            rep = sync_jobs.submit(engine, kb="primary", project=args.project_name, source="cli")["primary"]
            print(json.dumps(rep, ensure_ascii=False, indent=2))
            if rep["errors"]:
                print("文件夹已挂载，部分资料未同步。请检查相关文件后重新同步。", file=sys.stderr)
                return 1
        finally:
            engine.close()
    else:
        print(f"接下来可运行 `paper-rag sync --kb primary --project {args.project_name}` 或在对话中同步。")
    return 0


def _cmd_seed_templates(args: argparse.Namespace) -> int:
    clean_project = validate_project_name(args.project)
    cfg = _load_cli_config(args.config)
    engine = DualKnowledgeEngine(cfg)
    try:
        with sync_jobs.project_mutation(cfg, clean_project, templates=True) as owns:
            if not owns:
                raise InputProblem(MUTATION_BUSY)
            t_created = engine.seed_theory_templates()
            p_created = engine.seed_primary_project_templates(clean_project, preserve_existing=True)
        print(
            json.dumps(
                {
                    "theory_created": t_created,
                    "primary_project": clean_project,
                    "primary_created": p_created,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    finally:
        engine.close()


def _cmd_mcp_check(args: argparse.Namespace) -> int:
    import anyio
    from paper_rag.mcp_check import diagnose

    result = anyio.run(diagnose, args.config, args.mode, args.symptom)
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else result["copy_text"])
    return 0 if result["passed"] else 1


def _cmd_studio(args: argparse.Namespace) -> int:
    from paper_rag.web_server import create_app
    import uvicorn

    cfg = _load_cli_config(args.config)
    app = create_app(config=cfg)
    print(f"Paper RAG Studio 运行中：http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="paper-rag",
        description="双库学术论文 RAG 管理工具（理论文献库 + 按项目分区一手资料库）",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="指定 config.toml 路径（默认读取 PAPER_RAG_CONFIG 或项目根目录）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_warm = sub.add_parser("warmup", help="预下载并校验本地离线 ONNX 向量模型")
    p_warm.add_argument(
        "--hf-mirror",
        default=None,
        help="可选 HuggingFace 镜像地址，如 https://hf-mirror.com",
    )
    p_warm.add_argument(
        "--skip-reranker",
        action="store_true",
        help="仅预热 Embedding 模型，跳过重排器预热",
    )
    p_warm.set_defaults(func=_cmd_warmup)

    p_sync = sub.add_parser("sync", help="增量扫描并同步本地知识库索引")
    p_sync.add_argument("--kb", choices=["all", "theory", "primary"], default="all")
    p_sync.add_argument("--project", default=None, help="仅同步指定的一手资料项目")
    p_sync.add_argument("--force", action="store_true", help="忽略哈希缓存强制重建索引")
    p_sync.add_argument("--background", action="store_true", help="在独立进程同步，立即返回任务编号")
    p_sync.add_argument("--request-id", help="重连可按此请求编号找回任务，重复提交相同编号不会重复执行")
    p_sync.add_argument("--retry-task-id", help="重试未完成项，沿用原任务范围与设置")
    p_sync.set_defaults(func=_cmd_sync)

    p_search = sub.add_parser("search", help="在命令行直接测试检索效果")
    p_search.add_argument("query", help="检索问题或关键词，最多 4096 字")
    p_search.add_argument("--kb", choices=["theory", "primary"], required=True)
    p_search.add_argument("--project", default=None, help="一手库项目分区名")
    p_search.add_argument("--sub-kb", default=None, help="仅检索指定子库，可填写二级子库路径")
    p_search.add_argument("--topic", default=None, help="理论库主题目录过滤")
    p_search.add_argument("--doc-filter", default=None, help="文件名或标题过滤")
    p_search.add_argument("--mode", choices=["hybrid", "semantic", "keyword"], default="hybrid")
    p_search.add_argument("--exact", default=None, help="精确匹配短语，最多 4096 字")
    p_search.add_argument("--top-k", type=int, default=6, help="返回条数，默认 6，最多 50")
    rr_grp = p_search.add_mutually_exclusive_group()
    rr_grp.add_argument("--rerank", dest="rerank", action="store_true", default=None, help="强制开启重排")
    rr_grp.add_argument("--no-rerank", dest="rerank", action="store_false", help="关闭重排")
    p_search.add_argument("--draft-scope", choices=["exclude", "include", "only"], default="exclude",
                          help="一手库默认排除作者旧稿与疑似稿件。include 一并检索，only 仅查旧稿")
    p_search.set_defaults(func=_cmd_search)

    p_status = sub.add_parser("status", help="查看双库统计与项目挂载状态")
    lookup = p_status.add_mutually_exclusive_group()
    lookup.add_argument("--task-id", help="查看同步任务进度及最终报告")
    lookup.add_argument("--request-id", help="按原请求编号查回任务")
    p_status.set_defaults(func=_cmd_status)

    p_mount = sub.add_parser(
        "mount-primary",
        help="将外部论文工作区的一手资料目录（如 02_fieldwork/）只读挂载为一个项目分区",
    )
    p_mount.add_argument("project_name", help="项目分区名（如 village_2026）")
    p_mount.add_argument("directory", help="本地一手资料目录路径")
    p_mount.add_argument("--sync", action="store_true", help="挂载后立即同步索引")
    p_mount.set_defaults(func=_cmd_mount_primary)

    p_seed = sub.add_parser("seed-templates", help="初始化社科学术标准理论子库与一手子库模板")
    p_seed.add_argument("--project", default="default", help="一手库目标项目名（默认 default）")
    p_seed.set_defaults(func=_cmd_seed_templates)

    from paper_rag.mcp_check import MODES, SYMPTOMS
    probe = sub.add_parser("mcp-check", help="独立检查本机通用 MCP 服务，不读取资料或修改助手配置")
    probe.add_argument("--mode", choices=MODES, default="read", help="只读 read 或完整 full，不改变当前助手权限")
    probe.add_argument("--symptom", choices=SYMPTOMS, default="unknown", help="选择遇到的问题以查看对应建议")
    probe.add_argument("--json", action="store_true", help="返回脱敏检查结果和助手核对指令")
    probe.set_defaults(func=_cmd_mcp_check)

    p_studio = sub.add_parser("studio", help="启动 Paper RAG Studio 本地可视化工作台服务")
    p_studio.add_argument("--host", default="127.0.0.1")
    p_studio.add_argument("--port", type=int, default=8765)
    p_studio.set_defaults(func=_cmd_studio)

    return parser


def main(argv: list[str] | None = None) -> None:
    ensure_utf8_console()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        rc = args.func(args)
    except KeyboardInterrupt:
        print("操作已取消。", file=sys.stderr)
        sys.exit(130)
    except Exception as exc:
        action = {"mount-primary": "mount", "studio": "config"}.get(args.command, args.command)
        print(explain(exc, action), file=sys.stderr)
        sys.exit(1)
    sys.exit(rc)


if __name__ == "__main__":
    main()
