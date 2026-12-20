"""Shared stdio MCP Server for all MCP-compatible AI Agents.

Exposes physically separated tools for Theory Literature (`theory_kb`) and
Project-Scoped Primary Sources (`primary_kb`), sub-KB / tag filtering, context
expansion, incremental sync, and collaborative gap-tracking with Paper RAG Studio.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from paper_rag import __version__
from paper_rag.config import load_config, validate_project_name
from paper_rag.feedback import InputProblem, explain, OperationProblem
from paper_rag import scan_pages
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.review_core import ReviewCore
from paper_rag.review_index import ReviewIndex, passage
from paper_rag.store import SearchHit, normalize_nfc

# Strictly route all logging to stderr so stdout remains pure JSON-RPC
logging.basicConfig(
    level=logging.ERROR,
    stream=sys.stderr,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

SERVER_INSTRUCTIONS = """\
本 MCP 服务提供物理隔离的双学术知识库（paper-rag），并与桌面可视化工作台 Paper RAG Studio 双向共享：
1. 理论文献库（theory_kb）：全局共享学术文献与理论笔记（按理论子库组织）-> 使用 `search_theory` / `list_theory_sources`。
2. 一手资料库（primary_kb）：按「论文项目 -> 一手子库（如访谈转录/田野笔记/政策与档案/反例与冲突材料）」分区存放 -> 使用 `search_primary` / `list_primary_projects` / `list_primary_sources`。
3. 资料覆盖度与缺口协作：使用 `list_kb_overview` 查看各子库覆盖进度与空库；使用 `list_kb_gaps` 读取待补清单；在审稿或写作中发现论证缺少某类文献或一手证据时，可调用 `add_kb_gap` 将建议写入桌面工作台的待补清单（自动标注为 AI 建议）。

学术写作铁律：
- 严禁混淆理论文献与一手资料来源：论证理论对话调用 `search_theory`，呈现经验/田野证据调用 `search_primary`（强烈建议先确认并传入 `project`，必要时传入 `sub_kb` 精准锁定子库）。
- 凡需直接引用或长段转述，务必先调用 `get_chunk_context` 展开前后文核实语境，杜绝断章取义。
- 引用一手资料原话时必须一字不改、保留受访者/文件与页码/行号出处。
- 通用 MCP 默认读取原始资料（`edition="original"`）；仅当用户或任务明确需要已确认的「忠实校对稿」时，在 `search_primary` / `get_chunk_context` / `read_document_excerpt` 中显式传入 `edition="confirmed"`（只读取人工确认且未过期的忠实校对稿，绝不读取未确认草稿或易读整理稿）。
- 若双库均未检索到相关证据，如实告知用户，严禁编造文献或原话。
"""

_engine: DualKnowledgeEngine | None = None
_review_bundle: tuple[DualKnowledgeEngine, ReviewCore, ReviewIndex] | None = None


def get_engine() -> DualKnowledgeEngine:
    global _engine
    if _engine is None:
        cfg = load_config()
        _engine = DualKnowledgeEngine(cfg)
    elif _engine.config.config_path.exists():
        old = _engine.config
        current = load_config(old.config_path)
        if (old.index_dir, old.primary_dir, old.theory_dir) != (
                current.index_dir, current.primary_dir, current.theory_dir):
            raise OperationProblem("工作台已切换资料库，请重新连接知识库助手再操作。")
    return _engine


def get_review_bundle() -> tuple[ReviewCore, ReviewIndex]:
    """Return a ReviewCore + ReviewIndex bound to the current active engine."""
    global _review_bundle
    eng = get_engine()
    if _review_bundle is None or _review_bundle[0] is not eng:
        if _review_bundle is not None:
            try:
                _review_bundle[2].close()
            except Exception:
                pass
        core = ReviewCore(eng)
        rindex = ReviewIndex(eng, core)
        _review_bundle = (eng, core, rindex)
    return _review_bundle[1], _review_bundle[2]


_BACKTICK_RUN_RE = re.compile(r"`+")


def _markdown_fence(content: str) -> str:
    """Return a backtick fence strictly longer than any backtick run in `content` (min 3)."""
    max_run = 0
    for match in _BACKTICK_RUN_RE.finditer(content or ""):
        run_len = match.end() - match.start()
        if run_len > max_run:
            max_run = run_len
    return "`" * max(3, max_run + 1)


def _json_error(message: str) -> str:
    return json.dumps({"ok": False, "error": message}, ensure_ascii=False, indent=2)


def _citation_lines(items):
    lines = []
    for item in items:
        fence = _markdown_fence(item["quote"])
        lines.extend([f"- 以下引文的出处已人工核实（仅限所列原句） · {item['label']}",
                      f"{fence}text", item["quote"], fence])
    return lines


def _format_hits(hits: list[SearchHit], kb: str, *, edition: str = "original", engine=None) -> str:
    if not hits:
        return (
            f"在 `{kb}` 知识库中未检索到匹配片段。"
            "建议：检查是否已执行 `sync_knowledge_base`，或放宽 `topic`/`project`/`sub_kb`/`tag`/`exact_phrase` 过滤条件，也可改用 `mode='keyword'` 尝试。"
        )

    if kb == "theory":
        header_note = "[理论文献库检索结果 — 引用请核对页码与原文语境]"
    elif edition == "confirmed":
        header_note = (
            "[一手资料库检索结果（显式优先忠实校对稿）— 仅人工确认且未过期的忠实校对稿优先展示，"
            "其余回退原始资料；引用请标明版本与出处]"
        )
    else:
        header_note = "[一手资料库检索结果 — 原话只读溯源：严禁擅自改写/润色引号内受访者原话]"
    lines: list[str] = [header_note, f"共命中 {len(hits)} 条相关片段：", ""]

    has_confirmed = False
    for i, h in enumerate(hits, start=1):
        meta_parts = [f"doc_id={h.doc_id}", f"chunk_index={h.chunk_index}"]
        if kb == "theory":
            if h.topic:
                meta_parts.append(f"理论子库={h.topic}")
            if h.author:
                meta_parts.append(f"作者={h.author}")
        else:
            meta_parts.append(f"项目={h.project}")
            if h.sub_kb:
                meta_parts.append(f"一手子库={h.sub_kb}")
            if h.review_version:
                has_confirmed = True
                meta_parts.append("版本=忠实校对稿")
                meta_parts.append(f"review_version={h.review_version}")
                if h.segment_id:
                    meta_parts.append(f"segment_id={h.segment_id}")
            elif h.review_stale:
                meta_parts.append("版本=原始资料（原件已更新，旧校对稿待重新核对）")
            elif edition == "confirmed":
                meta_parts.append("版本=原始资料（尚无确认校对稿）")
        if h.location:
            meta_parts.append(f"位置={h.location}")
        if h.section and not (h.review_version and h.section == "忠实校对稿"):
            meta_parts.append(f"章节={h.section}")
        score_info = f"rrf={h.score:.4f}"
        if h.rerank_score is not None:
            score_info = f"rerank={h.rerank_score:.3f}, " + score_info
        if h.vector_score is not None:
            score_info += f", vec={h.vector_score:.3f}"
        if h.bm25_rank is not None:
            score_info += f", bm25_rank={h.bm25_rank}"

        lines.append(f"### [{i}] {h.title} (`{h.relative_path}`)")
        lines.append(f"- 元数据: {' | '.join(meta_parts)} | 相关性: {score_info}")
        lines.append(f"- 原文件路径: `{h.source_path}`")
        fence = _markdown_fence(h.content)
        lines.append(f"{fence}text")
        lines.append(h.content)
        lines.append(fence)
        if engine is not None:
            lines.extend(_citation_lines(scan_pages.hit_citations(engine, h)))
        lines.append("")

    if has_confirmed:
        lines.append(
            "提示：如需查看「忠实校对稿」片段的前后文，请调用 "
            "`get_chunk_context(kb='primary', doc_id=..., chunk_index=..., window=2, edition='confirmed', review_version='...')`；"
            "未标注 review_version 的原始资料片段仍使用默认 `edition='original'`。"
        )
    else:
        lines.append(
            "提示：如需避免断章取义，可调用 `get_chunk_context(kb, doc_id, chunk_index, window=2)` 查看相邻前后文。"
        )
    return "\n".join(lines)


def create_server() -> MCPServer:
    retrieval_only = os.environ.get("PAPER_RAG_MCP_READ_ONLY") == "1"
    instructions = SERVER_INSTRUCTIONS
    if retrieval_only:
        instructions = re.sub(
            r"(?m)^3\. 资料覆盖度.*$",
            "3. 只读模式可查询盘点和缺口，新增缺口或同步请在工作台操作。",
            instructions,
        )
    mcp = MCPServer(
        name="paper-rag",
        version=__version__,
        instructions=instructions,
        log_level="ERROR",
    )

    read_only = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
    sync_ann = ToolAnnotations(readOnlyHint=False, idempotentHint=True, openWorldHint=False)
    write_ann = ToolAnnotations(readOnlyHint=False, idempotentHint=False, openWorldHint=False)

    @mcp.tool(annotations=read_only)
    def search_theory(
        query: str,
        top_k: int = 6,
        topic: str | None = None,
        doc_filter: str | None = None,
        tag: str | None = None,
        mode: Literal["hybrid", "semantic", "keyword"] = "hybrid",
        exact_phrase: str | None = None,
        rerank: bool | None = None,
    ) -> str:
        """检索全局【理论文献库】（theory_kb，中英混合检索 + 可开关本地重排器）。

        Args:
            query: 检索问题、核心概念、理论流派或关键词（支持中英文跨语言检索，最多 4096 字）。
            top_k: 返回最相关的片段数量，默认 6（最大 50）。
            topic: 可选，按理论子库筛选（如 "01_核心理论"、"03_研究方法"）。
            doc_filter: 可选，按文献标题或相对路径模糊筛选。
            tag: 可选，按桌面工作台标注的自定义标签筛选。
            mode: 检索模式："hybrid"（默认）、"semantic"（纯语义）、"keyword"（纯关键词）。
            exact_phrase: 可选，要求片段包含指定短语（不区分大小写，最多 4096 字）。
            rerank: 可选，是否启用本地 Cross-Encoder 重排精排（默认 None 跟随 config.toml 全局开关，传 True/False 可单次覆盖）。
        """
        try:
            safe_top_k = max(1, min(int(top_k), 50))
            hits = get_engine().search_theory(
                query=query,
                top_k=safe_top_k,
                topic=topic,
                doc_filter=doc_filter,
                tag=tag,
                mode=mode,
                exact_phrase=exact_phrase,
                rerank=rerank,
            )
            return _format_hits(hits, kb="theory", engine=get_engine())
        except Exception as exc:
            return explain(exc, "search")

    @mcp.tool(annotations=read_only)
    def search_primary(
        query: str,
        project: str | None = None,
        sub_kb: str | None = None,
        top_k: int = 6,
        doc_filter: str | None = None,
        tag: str | None = None,
        clean_status: Literal["raw", "needs_review", "cleaned", "verified"] | None = None,
        mode: Literal["hybrid", "semantic", "keyword"] = "hybrid",
        exact_phrase: str | None = None,
        rerank: bool | None = None,
        edition: Literal["original", "confirmed"] = "original",
    ) -> str:
        """检索按「论文项目 -> 一手子库」分区的【一手资料库】（primary_kb）。

        Args:
            query: 检索关键词、事件、受访者编号（如 "A-03"）或经验主题，最多 4096 字。
            project: 强烈推荐传入论文项目分区名（先调用 list_primary_projects 查看），防止多篇论文串库。
            sub_kb: 可选，限定一手子库（如 "01_访谈转录"、"03_政策与档案"、"04_反例与冲突材料"）。
            top_k: 返回最相关的一手片段数量，默认 6（最大 50）。
            doc_filter: 可选，按文件名或路径筛选（如某位受访者访谈稿）。
            tag: 可选，按桌面工作台标注的自定义标签筛选。
            clean_status: 可选，按清洗校对状态筛选（raw/needs_review/cleaned/verified）。
            mode: 检索模式："hybrid"（默认）、"semantic"、"keyword"。
            exact_phrase: 可选，精确匹配原话片段或特定代号，最多 4096 字。
            rerank: 可选，是否启用本地 Cross-Encoder 重排精排（默认 None 跟随 config.toml 全局开关，传 True/False 可单次覆盖）。
            edition: 读取版本："original"（默认，始终检索原始资料）或 "confirmed"（显式优先检索人工已确认且未过期的「忠实校对稿」，其余无校对稿或原件已更新的资料自动回退原始资料）。
        """
        if edition not in {"original", "confirmed"}:
            return "读取版本（edition）仅支持 original（原始资料）或 confirmed（确认校对稿）。"
        try:
            safe_top_k = max(1, min(int(top_k), 50))
            rindex = get_review_bundle()[1] if edition == "confirmed" else None
            hits = get_engine().search_primary(
                query=query,
                project=project,
                sub_kb=sub_kb,
                top_k=safe_top_k,
                doc_filter=doc_filter,
                tag=tag,
                clean_status=clean_status,
                mode=mode,
                exact_phrase=exact_phrase,
                rerank=rerank,
                review_index=rindex,
            )
            return _format_hits(hits, kb="primary", edition=edition, engine=get_engine())
        except Exception as exc:
            return explain(exc, "search")

    @mcp.tool(annotations=read_only)
    def get_chunk_context(
        kb: Literal["theory", "primary"],
        doc_id: int,
        chunk_index: int,
        window: int = 2,
        edition: Literal["original", "confirmed"] = "original",
        review_version: str | None = None,
    ) -> str:
        """展开某个检索命中片段的前后相邻切片，还原完整语境，防止引用断章取义。

        Args:
            kb: 知识库类型："theory" 或 "primary"。
            doc_id: 文献或一手资料编号（读取确认校对稿时须使用 search_primary(..., edition='confirmed') 或 list_primary_sources 返回的 confirmed_doc_id）。
            chunk_index: 命中切片编号（从 0 开始）。
            window: 前后各展开的切片数（0 到 10，默认 2）。
            edition: 一手资料读取版本："original"（默认原件）或 "confirmed"（显式读取已确认的忠实校对稿）。
            review_version: 可选，读取 confirmed 版本时用于校验校对稿版本号未过期或撤回。
        """
        if doc_id <= 0:
            return "资料编号无效。请重新检索并选择一份资料。"
        if chunk_index < 0:
            return "片段编号不能为负数。请从第 0 段开始。"
        if window < 0 or window > 10:
            return "前后各读几段（window）请填写 0 到 10 之间的整数。"
        if edition not in {"original", "confirmed"}:
            return "读取版本（edition）仅支持 original（原始资料）或 confirmed（确认校对稿）。"
        if edition == "confirmed" and kb != "primary":
            return "理论文献库没有校对稿版本，请使用默认原件读取（edition='original'）。"
        try:
            if edition == "confirmed":
                core, rindex = get_review_bundle()
                rindex.refresh()
                ctx = rindex.store.get_chunk_context(doc_id=doc_id, chunk_index=chunk_index, window=window)
                if ctx is None:
                    return (
                        "没有找到对应的确认校对稿（可能已撤回、更新或原件已变更）。"
                        "请重新调用 `search_primary(..., edition='confirmed')` 或 `list_primary_sources` 核对最新版本。"
                    )
                try:
                    pub = core.published(ctx["project"], ctx["relative_path"])
                except InputProblem:
                    pub = None
                indexed = rindex.store.get_indexed_documents(project=ctx["project"]).get(ctx["source_path"])
                if not pub or not indexed or indexed["file_hash"] != pub["version"]:
                    return "该校对稿已撤回或原件已变更，请重新检索核对最新版本。"
                if review_version and pub["version"] != review_version:
                    return "所指定的校对稿版本（review_version）已过期或已撤回，请重新检索获取最新校对稿。"
                total_chunks = int(ctx["total_chunks"])
                if total_chunks == 0:
                    return "这份校对稿还没有可检索的正文，请在工作台重新核对。"
                if chunk_index >= total_chunks:
                    return f"选择的片段超出文档范围，请改选第 0 至 {total_chunks - 1} 段。"
                seg_map = {seg["id"]: seg for seg in pub["segments"]}
                lines = [
                    f"# 上下文展开（忠实校对稿）：{ctx['title']} (`{ctx['relative_path']}`)",
                    f"- 知识库: `primary` | 版本: 忠实校对稿 | review_version=`{pub['version']}` | doc_id={ctx['doc_id']} | 总切片数={total_chunks} | 焦点切片=#{ctx['target_chunk_index']}",
                    f"- 论文项目: `{ctx['project']}` | [忠实校对稿：仅人工确认修改，不改写原始文件]",
                    "",
                ]
                for ch in ctx["chunks"]:
                    marker = " <<< [命中焦点]" if ch["is_target"] else ""
                    loc = f" | {ch['location']}" if ch["location"] else ""
                    seg_id = ch["section"]
                    seg_note = f" | segment_id={seg_id}" if seg_id else ""
                    lines.append(f"## Chunk #{ch['chunk_index']}{loc}{seg_note}{marker}")
                    fence = _markdown_fence(ch["content"])
                    lines.append(f"{fence}text")
                    lines.append(ch["content"])
                    lines.append(fence)
                    if ch["is_target"] and seg_id in seg_map:
                        seg = seg_map[seg_id]
                        orig_text = passage(seg, original=True)
                        if orig_text != passage(seg, original=False):
                            orig_fence = _markdown_fence(orig_text)
                            lines.append("- 对照原始转录稿：")
                            lines.append(f"{orig_fence}text")
                            lines.append(orig_text)
                            lines.append(orig_fence)
                    lines.append("")
                return "\n".join(lines)

            store = get_engine().get_store(kb)
            ctx = store.get_chunk_context(doc_id=doc_id, chunk_index=chunk_index, window=window)
        except Exception as exc:
            return explain(exc, "file")
        if ctx is None:
            return "没有找到这份资料。请核对知识库并重新检索。"
        total_chunks = int(ctx["total_chunks"])
        if total_chunks == 0:
            return "这份资料还没有可检索的正文。请先同步，若为扫描件请先识别文字。"
        if chunk_index >= total_chunks:
            return f"选择的片段超出文档范围，请改选第 0 至 {total_chunks - 1} 段。"

        lines = [
            f"# 上下文展开：{ctx['title']} (`{ctx['relative_path']}`)",
            f"- 知识库: `{kb}` | doc_id={ctx['doc_id']} | 总切片数={ctx['total_chunks']} | 焦点切片=#{ctx['target_chunk_index']}",
        ]
        if kb == "primary":
            lines.append(f"- 论文项目: `{ctx['project']}` | [原话只读溯源：严禁改写]")
        elif ctx["topic"]:
            lines.append(f"- 理论子库: `{ctx['topic']}`")
        lines.append("")

        for ch in ctx["chunks"]:
            marker = " <<< [命中焦点]" if ch["is_target"] else ""
            loc = f" | {ch['location']}" if ch["location"] else ""
            sec = f" | {ch['section']}" if ch["section"] else ""
            lines.append(f"## Chunk #{ch['chunk_index']}{loc}{sec}{marker}")
            fence = _markdown_fence(ch["content"])
            lines.append(f"{fence}text")
            lines.append(ch["content"])
            lines.append(fence)
            lines.extend(_citation_lines(scan_pages.verified(
                get_engine(), kb, ctx["project"], ctx["relative_path"], doc_id, ch)))
            lines.append("")
        return "\n".join(lines)

    @mcp.tool(annotations=read_only)
    def read_document_excerpt(
        kb: Literal["theory", "primary"],
        doc_id: int,
        start_chunk: int = 0,
        limit: int = 10,
        edition: Literal["original", "confirmed"] = "original",
        review_version: str | None = None,
    ) -> str:
        """按顺序分页读取指定文献或一手文档的连续区段全文。

        Args:
            kb: 知识库类型："theory" 或 "primary"。
            doc_id: 文献或一手资料编号（读取确认校对稿时须使用 search_primary(..., edition='confirmed') 或 list_primary_sources 返回的 confirmed_doc_id）。
            start_chunk: 起始切片编号（从 0 开始）。
            limit: 每次读取的切片数量（1 到 30，默认 10）。
            edition: 一手资料读取版本："original"（默认原件）或 "confirmed"（显式读取已确认的忠实校对稿）。
            review_version: 可选，读取 confirmed 版本时用于校验校对稿版本号未过期或撤回。
        """
        if doc_id <= 0:
            return "资料编号无效。请重新检索并选择一份资料。"
        if start_chunk < 0:
            return "起始片段编号不能为负数。请从第 0 段开始。"
        if limit < 1 or limit > 30:
            return "每次读取的段数（limit）请填写 1 到 30 之间的整数。"
        if edition not in {"original", "confirmed"}:
            return "读取版本（edition）仅支持 original（原始资料）或 confirmed（确认校对稿）。"
        if edition == "confirmed" and kb != "primary":
            return "理论文献库没有校对稿版本，请使用默认原件读取（edition='original'）。"
        try:
            if edition == "confirmed":
                core, rindex = get_review_bundle()
                rindex.refresh()
                data = rindex.store.read_document_excerpt(
                    doc_id=doc_id, start_chunk=start_chunk, limit=limit
                )
                if data is None:
                    return (
                        "没有找到对应的确认校对稿（可能已撤回、更新或原件已变更）。"
                        "请重新调用 `search_primary(..., edition='confirmed')` 或 `list_primary_sources` 核对最新版本。"
                    )
                try:
                    pub = core.published(data["project"], data["relative_path"])
                except InputProblem:
                    pub = None
                indexed = rindex.store.get_indexed_documents(project=data["project"]).get(data["source_path"])
                if not pub or not indexed or indexed["file_hash"] != pub["version"]:
                    return "该校对稿已撤回或原件已变更，请重新检索核对最新版本。"
                if review_version and pub["version"] != review_version:
                    return "所指定的校对稿版本（review_version）已过期或已撤回，请重新检索获取最新校对稿。"
                total_chunks = int(data["total_chunks"])
                if total_chunks == 0:
                    return "这份校对稿还没有可检索的正文，请在工作台重新核对。"
                if start_chunk >= total_chunks:
                    return f"选择的片段超出文档范围，请改选第 0 至 {total_chunks - 1} 段。"
                lines = [
                    f"# 文档顺序阅读（忠实校对稿）：{data['title']} (`{data['relative_path']}`)",
                    f"- 知识库: `primary` | 版本: 忠实校对稿 | review_version=`{pub['version']}` | doc_id={data['doc_id']} | 当前切片: {data['start_chunk']}..{data['start_chunk'] + data['returned_chunks'] - 1} / 共 {total_chunks} 片",
                    f"- 原路径: `{data['source_path']}`",
                    "",
                ]
                for ch in data["chunks"]:
                    loc = f" | {ch['location']}" if ch["location"] else ""
                    seg_note = f" | segment_id={ch['section']}" if ch["section"] else ""
                    lines.append(f"## Chunk #{ch['chunk_index']}{loc}{seg_note}")
                    fence = _markdown_fence(ch["content"])
                    lines.append(f"{fence}text")
                    lines.append(ch["content"])
                    lines.append(fence)
                    lines.append("")
                if data["next_start_chunk"] is not None:
                    lines.append(
                        f"提示：文档尚未读完，可继续调用 `read_document_excerpt(kb='primary', doc_id={doc_id}, "
                        f"start_chunk={data['next_start_chunk']}, limit={limit}, edition='confirmed', review_version='{pub['version']}')`。"
                    )
                return "\n".join(lines)

            store = get_engine().get_store(kb)
            data = store.read_document_excerpt(
                doc_id=doc_id, start_chunk=start_chunk, limit=limit
            )
        except Exception as exc:
            return explain(exc, "file")
        if data is None:
            return "没有找到这份资料。请核对知识库并重新检索。"
        total_chunks = int(data["total_chunks"])
        if total_chunks == 0:
            return "这份资料还没有可检索的正文。请先同步，若为扫描件请先识别文字。"
        if start_chunk >= total_chunks:
            return f"选择的片段超出文档范围，请改选第 0 至 {total_chunks - 1} 段。"

        lines = [
            f"# 文档顺序阅读：{data['title']} (`{data['relative_path']}`)",
            f"- 知识库: `{kb}` | doc_id={data['doc_id']} | 当前切片: {data['start_chunk']}..{data['start_chunk'] + data['returned_chunks'] - 1} / 共 {data['total_chunks']} 片",
            f"- 原路径: `{data['source_path']}`",
            "",
        ]
        for ch in data["chunks"]:
            loc = f" | {ch['location']}" if ch["location"] else ""
            sec = f" | {ch['section']}" if ch["section"] else ""
            lines.append(f"## Chunk #{ch['chunk_index']}{loc}{sec}")
            fence = _markdown_fence(ch["content"])
            lines.append(f"{fence}text")
            lines.append(ch["content"])
            lines.append(fence)
            lines.extend(_citation_lines(scan_pages.verified(
                get_engine(), kb, data["project"], data["relative_path"], doc_id, ch)))
            lines.append("")

        if data["next_start_chunk"] is not None:
            lines.append(
                f"提示：文档尚未读完，可继续调用 `read_document_excerpt(kb='{kb}', doc_id={doc_id}, start_chunk={data['next_start_chunk']}, limit={limit})`。"
            )
        return "\n".join(lines)

    @mcp.tool(annotations=read_only)
    def list_theory_sources(
        topic: str | None = None,
        keyword: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> str:
        """列出全局【理论文献库】中已入库的文献清单（支持 limit/offset 分页，含所属理论子库、页数、扫描预警与标注）。"""
        if offset < 0:
            return _json_error("跳过的条数不能为负数。请从头开始查看。")
        if limit < 1:
            return _json_error("每次查看的条数必须大于零。请重新选择数量。")
        safe_limit = min(int(limit), 500)
        safe_offset = int(offset)
        try:
            eng = get_engine()
            docs = eng.theory_store.list_documents(topic=topic, keyword=keyword)
            total_count = len(docs)
            page_docs = docs[safe_offset : safe_offset + safe_limit]
            anns = {
                (normalize_nfc(p), normalize_nfc(r)): v
                for (p, r), v in eng.studio_store.list_annotations("theory", project="").items()
            }
            for d in page_docs:
                ann = anns.get(("", normalize_nfc(d["relative_path"])))
                if ann:
                    d["tags"] = ann["tags"]
                    d["year_or_date"] = ann["year_or_date"]
            returned_count = len(page_docs)
            range_start = safe_offset + 1 if returned_count > 0 else 0
            range_end = safe_offset + returned_count
            has_more = (safe_offset + returned_count) < total_count
            next_offset = (safe_offset + returned_count) if has_more else None
            range_str = (
                f"{range_start}-{range_end}/{total_count}"
                if returned_count > 0
                else f"0-0/{total_count}"
            )
            range_note = (
                f"当前返回第 {range_start}-{range_end} 条，共 {total_count} 条"
                if returned_count > 0
                else f"当前范围无记录（offset={safe_offset}），共 {total_count} 条"
            )
            return json.dumps(
                {
                    "kb": "theory",
                    "count": returned_count,
                    "total_count": total_count,
                    "offset": safe_offset,
                    "limit": safe_limit,
                    "returned_count": returned_count,
                    "has_more": has_more,
                    "next_offset": next_offset,
                    "range": range_str,
                    "range_note": range_note,
                    "documents": page_docs,
                },
                ensure_ascii=False,
                indent=2,
            )
        except Exception as exc:
            return _json_error(explain(exc, "file"))

    @mcp.tool(annotations=read_only)
    def list_primary_projects() -> str:
        """列出【一手资料库】中所有论文项目分区、对应一手子库列表、磁盘路径及文档统计。"""
        try:
            projects = get_engine().list_primary_projects()
            return json.dumps(
                {"kb": "primary", "project_count": len(projects), "projects": projects},
                ensure_ascii=False,
                indent=2,
            )
        except Exception as exc:
            return _json_error(explain(exc, "file"))

    @mcp.tool(annotations=read_only)
    def list_primary_sources(
        project: str | None = None,
        sub_kb: str | None = None,
        keyword: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> str:
        """列出【一手资料库】指定论文项目/子库下的全部一手文件清单（支持 limit/offset 分页，含清洗状态、标签与扫描警告）。"""
        if offset < 0:
            return _json_error("跳过的条数不能为负数。请从头开始查看。")
        if limit < 1:
            return _json_error("每次查看的条数必须大于零。请重新选择数量。")
        safe_limit = min(int(limit), 500)
        safe_offset = int(offset)
        try:
            eng = get_engine()
            docs = eng.primary_store.list_documents(
                project=project, sub_kb=sub_kb, keyword=keyword
            )
            total_count = len(docs)
            page_docs = docs[safe_offset : safe_offset + safe_limit]
            anns = {
                (normalize_nfc(p), normalize_nfc(r)): v
                for (p, r), v in eng.studio_store.list_annotations("primary", project=project).items()
            }
            core, rindex = get_review_bundle()
            published_sources = core.published_sources()
            valid_confirmed: dict[tuple[str, str], str] = {}
            confirmed_doc_ids: dict[tuple[str, str], int] = {}
            if published_sources:
                valid_confirmed = rindex.refresh(project=project)
                for rec in rindex.store.get_indexed_documents(project=project).values():
                    k = (normalize_nfc(rec["project"]), normalize_nfc(rec["relative_path"]))
                    if valid_confirmed.get((rec["project"], rec["relative_path"])) == rec["file_hash"]:
                        confirmed_doc_ids[k] = int(rec["doc_id"])
            norm_valid = {
                (normalize_nfc(p), normalize_nfc(r)): v for (p, r), v in valid_confirmed.items()
            }
            norm_published = {
                (normalize_nfc(p), normalize_nfc(r)): v for (p, r), v in published_sources.items()
            }
            for d in page_docs:
                key = (normalize_nfc(d["project"]), normalize_nfc(d["relative_path"]))
                ann = anns.get(key)
                if ann:
                    d["tags"] = ann["tags"]
                    d["clean_status"] = ann["clean_status"]
                    d["author_or_role"] = ann["author_or_role"]
                    d["year_or_date"] = ann["year_or_date"]
                if key in norm_valid and key in confirmed_doc_ids:
                    d["has_confirmed_edition"] = True
                    d["confirmed_doc_id"] = confirmed_doc_ids[key]
                    d["confirmed_review_version"] = norm_valid[key]
                else:
                    d["has_confirmed_edition"] = False
                    if key in norm_published:
                        d["confirmed_stale"] = True
            returned_count = len(page_docs)
            range_start = safe_offset + 1 if returned_count > 0 else 0
            range_end = safe_offset + returned_count
            has_more = (safe_offset + returned_count) < total_count
            next_offset = (safe_offset + returned_count) if has_more else None
            range_str = (
                f"{range_start}-{range_end}/{total_count}"
                if returned_count > 0
                else f"0-0/{total_count}"
            )
            range_note = (
                f"当前返回第 {range_start}-{range_end} 条，共 {total_count} 条"
                if returned_count > 0
                else f"当前范围无记录（offset={safe_offset}），共 {total_count} 条"
            )
            return json.dumps(
                {
                    "kb": "primary",
                    "project": project,
                    "sub_kb": sub_kb,
                    "count": returned_count,
                    "total_count": total_count,
                    "offset": safe_offset,
                    "limit": safe_limit,
                    "returned_count": returned_count,
                    "has_more": has_more,
                    "next_offset": next_offset,
                    "range": range_str,
                    "range_note": range_note,
                    "documents": page_docs,
                },
                ensure_ascii=False,
                indent=2,
            )
        except Exception as exc:
            return _json_error(explain(exc, "file"))

    @mcp.tool(annotations=read_only)
    def list_kb_overview() -> str:
        """查看双库及所有子知识库的覆盖度全景（含当前文件数、空子库、待同步数与缺口统计）。"""
        try:
            return json.dumps(
                get_engine().get_studio_overview(), ensure_ascii=False, indent=2
            )
        except Exception as exc:
            return _json_error(explain(exc, "file"))

    @mcp.tool(annotations=read_only)
    def list_kb_gaps(
        kb: Literal["theory", "primary"] | None = None,
        project: str | None = None,
        sub_kb: str | None = None,
        status: Literal["open", "done", "all"] = "open",
    ) -> str:
        """读取桌面工作台中的【缺口待补清单（Gap Checklist）】，了解当前还缺哪些文献或一手资料。"""
        try:
            st_filter = None if status == "all" else status
            gaps = get_engine().studio_store.list_gaps(
                kb=kb, project=project, sub_kb=sub_kb, status=st_filter
            )
            return json.dumps(
                {"count": len(gaps), "gaps": gaps}, ensure_ascii=False, indent=2
            )
        except Exception as exc:
            return _json_error(explain(exc, "gap"))

    @mcp.tool(annotations=write_ann)
    def add_kb_gap(
        kb: Literal["theory", "primary"],
        title: str,
        project: str = "",
        sub_kb: str = "",
        note: str = "",
    ) -> str:
        """向桌面工作台的【缺口待补清单】追加一条建议补充项（自动标注来源为 AI 建议）。

        适用场景：写作或审稿时发现理论对话缺少某领域综述/经典文献，或实证论证缺少反例/关键受访者访谈。
        """
        try:
            engine = get_engine()
            if kb == "theory":
                clean_project = ""
            elif kb == "primary":
                if not (project or "").strip():
                    return _json_error(
                        "添加一手资料缺口前，请先查看项目列表并选择已有项目。"
                    )
                validated = validate_project_name(project)
                engine.reload_config_if_changed()
                all_projects = engine.config.resolve_primary_projects()
                norm_proj = normalize_nfc(validated)
                matched = next(
                    (k for k in all_projects if normalize_nfc(k) == norm_proj),
                    None,
                )
                if matched is None:
                    return _json_error(
                        f"一手资料项目 {project!r} 不存在，无法添加缺口。"
                        "请先查看项目列表再选择。"
                    )
                clean_project = normalize_nfc(matched)
            else:
                return _json_error("请选择理论文献库或一手资料库。")

            if not title.strip():
                return _json_error("请写明需要补充的资料，再加入清单。")
            item = engine.studio_store.add_gap(
                kb=kb,
                title=title,
                project=clean_project,
                sub_kb=sub_kb,
                note=note,
                source="ai",
            )
            return json.dumps(
                {"message": "已将缺口建议同步至桌面工作台待补清单（来源标记：AI 建议）", "item": item},
                ensure_ascii=False,
                indent=2,
            )
        except Exception as exc:
            return _json_error(explain(exc, "gap"))

    @mcp.tool(annotations=sync_ann)
    def sync_knowledge_base(
        kb: Literal["all", "theory", "primary"] = "all",
        project: str | None = None,
        force_reindex: bool = False,
    ) -> str:
        """增量扫描磁盘目录并同步更新本地知识库索引（绝不修改原文件）。"""
        try:
            engine = get_engine()
            if kb in {"all", "primary"}:
                engine.reload_config_if_changed()
                engine.config.resolve_primary_projects()
            resolved_project = project
            if kb in {"all", "primary"} and project is not None:
                engine.reload_config_if_changed()
                all_projects = engine.config.resolve_primary_projects()
                clean_proj = normalize_nfc(validate_project_name(project))
                matched = next(
                    (k for k in all_projects if normalize_nfc(k) == clean_proj),
                    None,
                )
                if not clean_proj or matched is None:
                    return _json_error(
                        f"未找到一手资料项目 {project!r}，已取消同步以避免部分同步。"
                        "请先查看项目列表再选择。"
                    )
                resolved_project = matched

            results: dict = {}
            if kb in {"all", "theory"}:
                results["theory"] = engine.sync_theory(force_reindex=force_reindex).to_dict()
            if kb in {"all", "primary"}:
                results["primary"] = engine.sync_primary(
                    project=resolved_project, force_reindex=force_reindex
                ).to_dict()
            return json.dumps(results, ensure_ascii=False, indent=2)
        except Exception as exc:
            return _json_error(explain(exc, "sync"))

    @mcp.tool(annotations=read_only)
    def kb_status() -> str:
        """查看双库整体运行状态：文档/切片统计、向量模型内存状态、缺口数与清洗扩展状态。"""
        try:
            return json.dumps(get_engine().status(), ensure_ascii=False, indent=2)
        except Exception as exc:
            return _json_error(explain(exc, "file"))

    if retrieval_only:
        mcp.remove_tool("add_kb_gap")
        mcp.remove_tool("sync_knowledge_base")
    return mcp


def main() -> None:
    server = create_server()
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
