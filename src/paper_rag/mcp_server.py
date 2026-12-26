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
from paper_rag.indexer import DualKnowledgeEngine, gap_destination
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
1. 理论文献库（theory_kb）：全局共享学术文献与理论笔记（按理论子库组织）-> 使用 `search_theory` / `list_theory_sources` / `get_bibliography`。
2. 一手资料库（primary_kb）：按「论文项目 -> 一手子库（如访谈转录/田野笔记/政策与档案/反例与冲突材料）」分区存放 -> 使用 `search_primary` / `list_primary_projects` / `list_primary_sources` / `get_project_glossary`。
3. 结构化精读、原话核验与稿件复核：先用 `get_document_outline` 看目录再按页/章调 `read_document_excerpt`；用 `verify_quotes` 批量逐字核验引语；用 `audit_manuscript_citations` 只读核对 DOCX/Markdown 稿件；用 `get_research_brief` / `save_research_entry` 跨会话沉淀研究本（AI 仅提交候选，由研究者确认）。
4. 资料覆盖度与缺口协作：使用 `list_kb_overview` 查看覆盖度；使用 `list_kb_gaps` / `add_kb_gap` / `update_kb_gap` 闭环管理待补清单。

学术写作铁律：
- 严禁混淆理论文献与一手资料来源：论证理论对话调用 `search_theory`，呈现经验/田野证据调用 `search_primary`（强烈建议先确认并传入 `project`，可用 `queries` 多问法与 `exclude_doc_filter`、`speaker`、`group_by_source` 精准检索）。
- 凡需直接引用或长段转述，务必先调用 `get_chunk_context` 展开前后文核实语境，杜绝断章取义。
- 引用一手资料原话时必须一字不改、保留受访者/文件与页码/行号出处。
- 默认 `edition="auto"` 优先读取人工确认且未过期的「忠实校对稿」，其余自动回退原稿并在元数据标明实际版本；如需强制只看原稿传 `edition="original"`。未发布清洗草稿须显式传 `include_unpublished_review=True` 预核，定稿前须在工作台发布。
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


def _sanitize_venue_note(raw_note: str) -> str:
    """Strip appended private notes while keeping RIS journal/issue/DOI metadata."""
    return re.split(
        r"(?:^|\s*·\s*|\s+)(?:笔记|备注|note)\s*[:：]",
        raw_note or "",
        1,
        flags=re.I,
    )[0].strip()[:180]


def _format_hits(
    hits: list[SearchHit],
    kb: str,
    *,
    edition: str = "original",
    engine=None,
    detail: str = "full",
    max_chars: int | None = None,
    group_by_source: bool = False,
) -> str:
    if not hits:
        return (
            f"在 `{kb}` 知识库中未检索到匹配片段。"
            "建议：检查是否已执行 `sync_knowledge_base`，或放宽 `topic`/`project`/`sub_kb`/`tag`/`exact_phrase` 过滤条件，也可改用 `mode='keyword'` 尝试。"
        )

    from paper_rag.evidence_resolver import canonical as _canonical
    from paper_rag.ranking import primary_source_tier

    shown_hits = hits
    source_counts: dict[str, int] = {}
    for h in hits:
        ck = _canonical(h.relative_path)
        source_counts[ck] = source_counts.get(ck, 0) + 1
    if group_by_source:
        deduped: list[SearchHit] = []
        seen_src: set[str] = set()
        for h in hits:
            ck = _canonical(h.relative_path)
            if ck not in seen_src:
                seen_src.add(ck)
                deduped.append(h)
        shown_hits = deduped

    unique_sources = len({_canonical(h.relative_path) for h in shown_hits})
    anns: dict[tuple[str, str], dict] = {}
    cleaned_keys: set[tuple[str, str]] | None = None
    if engine is not None:
        try:
            if kb == "theory":
                anns = {
                    (normalize_nfc(p), normalize_nfc(r)): v
                    for (p, r), v in engine.studio_store.list_annotations("theory", project="").items()
                }
            else:
                cleaned_keys = engine.studio_store.cleaned_primary_keys()
        except Exception:
            anns = {}

    if kb == "theory":
        header_note = "[理论文献库检索结果 — 引用请核对页码与原文语境]"
    elif edition in {"auto", "confirmed"}:
        header_note = (
            "[一手资料库检索结果（优先忠实校对稿，原话只读溯源）— 仅人工确认且未过期的忠实校对稿优先展示，"
            "其余回退原始资料；严禁擅自改写引号内受访者原话，引用请标明版本与出处]"
        )
    else:
        header_note = "[一手资料库检索结果 — 原话只读溯源：严禁擅自改写/润色引号内受访者原话]"
    lines: list[str] = [
        header_note,
        f"共命中 {len(shown_hits)} 条相关片段，覆盖 {unique_sources} 份独立来源：",
        "",
    ]

    tier_labels = {
        "policy": "政策与档案",
        "fieldnotes": "田野笔记",
        "cleaned_transcript": "忠实校对稿",
        "raw_transcript": "原始转录稿",
    }
    has_confirmed = False
    truncated_hits = 0
    total_chars = sum(len(x) + 1 for x in lines)
    snippet_cap = 450 if detail == "compact" else None

    for i, h in enumerate(shown_hits, start=1):
        meta_parts = [f"doc_id={h.doc_id}", f"chunk_index={h.chunk_index}"]
        if kb == "theory":
            if h.topic:
                meta_parts.append(f"理论子库={h.topic}")
            ann = anns.get(("", normalize_nfc(h.relative_path))) or {}
            author_disp = ann.get("author_or_role") or h.author
            if author_disp:
                meta_parts.append(f"作者={author_disp}")
            if ann.get("year_or_date"):
                meta_parts.append(f"年份={ann['year_or_date']}")
            venue = _sanitize_venue_note(ann.get("note", ""))
            if venue:
                meta_parts.append(f"题录={venue}")
            if ann.get("tags"):
                meta_parts.append(f"标签={','.join(ann['tags'][:5])}")
        else:
            meta_parts.append(f"项目={h.project}")
            if h.sub_kb:
                meta_parts.append(f"一手子库={h.sub_kb}")
            tier = primary_source_tier(h, cleaned_keys)
            if tier:
                meta_parts.append(f"证据层级={tier_labels.get(tier, tier)}")
            if h.review_version:
                has_confirmed = True
                meta_parts.append("版本=忠实校对稿")
                meta_parts.append(f"review_version={h.review_version}")
                if h.segment_id:
                    meta_parts.append(f"segment_id={h.segment_id}")
            elif h.review_stale:
                meta_parts.append("版本=原始资料（原件已更新，旧校对稿待重新核对）")
            elif edition in {"auto", "confirmed"}:
                meta_parts.append("版本=原始资料（尚无确认校对稿）")
        if h.location:
            meta_parts.append(f"位置={h.location}")
        if h.section and not (h.review_version and h.section == "忠实校对稿"):
            meta_parts.append(f"章节={h.section}")
        if group_by_source:
            cnt = source_counts.get(_canonical(h.relative_path), 1)
            if cnt > 1:
                meta_parts.append(f"同源命中={cnt}处")
        score_info = f"rrf={h.score:.4f}"
        if h.rerank_score is not None:
            score_info = f"rerank={h.rerank_score:.3f}, " + score_info
        if h.vector_score is not None:
            score_info += f", vec={h.vector_score:.3f}"
        if h.bm25_rank is not None:
            score_info += f", bm25_rank={h.bm25_rank}"

        body = h.content
        if snippet_cap and len(body) > snippet_cap:
            body = body[:snippet_cap] + "…（完整语境请调用 get_chunk_context）"

        block: list[str] = [
            f"### [{i}] {h.title} (`{h.relative_path}`)",
            f"- 元数据: {' | '.join(meta_parts)} | 相关性: {score_info}",
        ]
        if detail != "compact":
            block.append(f"- 原文件路径: `{h.source_path}`")
        fence = _markdown_fence(body)
        block.extend([f"{fence}text", body, fence])
        if engine is not None:
            block.extend(_citation_lines(scan_pages.hit_citations(engine, h)))
        block.append("")

        block_chars = sum(len(x) + 1 for x in block)
        if max_chars is not None and i > 1 and total_chars + block_chars > max_chars - 240:
            truncated_hits = len(shown_hits) - i + 1
            break
        lines.extend(block)
        total_chars += block_chars

    if truncated_hits > 0:
        lines.append(
            f"提示：已达到单次返回预算（max_chars={max_chars}），省略后续 {truncated_hits} 条；"
            "可提高 max_chars、启用 group_by_source=True 或缩小筛选范围。"
        )
    if has_confirmed:
        lines.append(
            "提示：如需查看「忠实校对稿」片段的前后文，请调用 "
            "`get_chunk_context(kb='primary', relative_path='...', project='...', chunk_index=..., window=2, edition='confirmed', review_version='...')`；"
            "未标注 review_version 的原始资料片段仍可使用默认 `edition='auto'`。"
        )
    else:
        lines.append(
            "提示：如需避免断章取义，可调用 `get_chunk_context(kb, doc_id, chunk_index, window=2)` 查看相邻前后文。"
        )
    return "\n".join(lines)


def create_server(locked_project: str | None = None, *, studio_port: int | None = None) -> MCPServer:
    fixed = os.environ.get("PAPER_RAG_LOCKED_PROJECT")
    if studio_port is not None and fixed is None and locked_project is None:
        raise InputProblem("研究模式需选择项目。")
    if fixed is not None or locked_project is not None:
        if fixed is not None and locked_project is not None and fixed != locked_project:
            raise InputProblem("项目设置冲突，请核对启动参数与环境变量。")
        from paper_rag.research.tools import create, remote
        project = locked_project if locked_project is not None else fixed
        readonly = os.environ.get("PAPER_RAG_MCP_READ_ONLY") == "1"
        if studio_port is not None:
            return remote(project, studio_port, readonly)
        return create(project, readonly=readonly)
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
        query: str = "",
        queries: list[str] | None = None,
        top_k: int = 6,
        topic: str | None = None,
        doc_filter: str | None = None,
        exclude_doc_filter: str | None = None,
        tag: str | None = None,
        mode: Literal["hybrid", "semantic", "keyword"] = "hybrid",
        exact_phrase: str | None = None,
        rerank: bool | None = None,
        group_by_source: bool = False,
        detail: Literal["compact", "full"] = "compact",
        max_chars: int = 10000,
    ) -> str:
        """检索全局【理论文献库】（theory_kb，中英混合检索 + 可开关本地重排器，支持多问法、来源去重与紧凑预算）。

        Args:
            query: 检索问题、核心概念、理论流派或关键词（支持中英文跨语言检索，最多 4096 字）。
            queries: 可选，最多 6 种问法批量并行检索并按片段去重。
            top_k: 返回最相关的片段数量，默认 6（最大 50）。
            topic: 可选，按理论子库筛选（如 "01_核心理论"、"03_研究方法"）。
            doc_filter: 可选，按文献标题或相对路径模糊筛选。
            exclude_doc_filter: 可选，逗号分隔的排除关键词（如 "草稿,汇编"）。
            tag: 可选，按桌面工作台标注的自定义标签筛选。
            mode: 检索模式："hybrid"（默认）、"semantic"（纯语义）、"keyword"（纯关键词）。
            exact_phrase: 可选，要求片段包含指定短语（不区分大小写，最多 4096 字）。
            rerank: 可选，是否启用本地 Cross-Encoder 重排精排（默认 None 跟随 config.toml 全局开关，传 True/False 可单次覆盖）。
            group_by_source: 可选，为 True 时按独立文献去重展示，防止同篇刷屏。
            detail: 输出精细度："compact"（默认，防超长溢写）或 "full"（完整原文与绝对路径）。
            max_chars: 单次返回最大字符预算（默认 10000，范围 1500..60000）。
        """
        try:
            safe_top_k = max(1, min(int(top_k), 50))
            safe_budget = max(1500, min(int(max_chars), 60000))
            q_list = list(dict.fromkeys(q.strip() for q in [query, *(queries or [])] if q and q.strip()))
            if not q_list:
                return "请提供至少一个检索词或问法（query 或 queries）。"
            if len(q_list) > 6:
                return "单次批量检索最多支持 6 种问法。"
            eng = get_engine()
            merged: list[SearchHit] = []
            seen_keys: set[tuple[str, int]] = set()
            fetch_k = min(50, safe_top_k * 2) if (group_by_source or len(q_list) > 1) else safe_top_k
            for q_item in q_list:
                batch = eng.search_theory(
                    query=q_item,
                    top_k=fetch_k,
                    topic=topic,
                    doc_filter=doc_filter,
                    exclude_doc_filter=exclude_doc_filter,
                    tag=tag,
                    mode=mode,
                    exact_phrase=exact_phrase,
                    rerank=rerank,
                )
                for h in batch:
                    k = (h.relative_path, h.chunk_index)
                    if k not in seen_keys:
                        seen_keys.add(k)
                        merged.append(h)
            hits = merged if group_by_source else merged[:safe_top_k]
            return _format_hits(
                hits,
                kb="theory",
                engine=eng,
                detail=detail,
                max_chars=safe_budget,
                group_by_source=group_by_source,
            )
        except Exception as exc:
            return explain(exc, "search")

    @mcp.tool(annotations=read_only)
    def search_primary(
        query: str = "",
        project: str | None = None,
        queries: list[str] | None = None,
        sub_kb: str | None = None,
        top_k: int = 6,
        doc_filter: str | None = None,
        exclude_doc_filter: str | None = None,
        tag: str | None = None,
        clean_status: Literal["raw", "needs_review", "cleaned", "verified"] | None = None,
        speaker: str | None = None,
        source_tier: Literal["policy", "fieldnotes", "cleaned_transcript", "raw_transcript"] | None = None,
        mode: Literal["hybrid", "semantic", "keyword"] = "hybrid",
        exact_phrase: str | None = None,
        rerank: bool | None = None,
        edition: Literal["auto", "original", "confirmed"] = "auto",
        use_glossary_aliases: bool = False,
        group_by_source: bool = False,
        detail: Literal["compact", "full"] = "compact",
        max_chars: int = 10000,
    ) -> str:
        """检索按「论文项目 -> 一手子库」分区的【一手资料库】（primary_kb）。

        Args:
            query: 检索关键词、事件、受访者编号（如 "A-03"）或经验主题，最多 4096 字。
            project: 强烈推荐传入论文项目分区名（先调用 list_primary_projects 查看），防止多篇论文串库。
            queries: 可选，最多 6 种问法批量检索（适合多角度与反例交叉检索）。
            sub_kb: 可选，限定一手子库（如 "01_访谈转录"、"03_政策与档案"、"04_反例与冲突材料"）。
            top_k: 返回最相关的一手片段数量，默认 6（最大 50）。
            doc_filter: 可选，按文件名或路径筛选（如某位受访者访谈稿）。
            exclude_doc_filter: 可选，逗号分隔的排除关键词（如 "分册,草稿"）。
            tag: 可选，按桌面工作台标注的自定义标签筛选。
            clean_status: 可选，按清洗校对状态筛选（raw/needs_review/cleaned/verified）。
            speaker: 可选，按发言人姓名/标签过滤（匹配片段说话人前缀）。
            source_tier: 可选，按四层证据性质筛选（policy/fieldnotes/cleaned_transcript/raw_transcript）。
            mode: 检索模式："hybrid"（默认）、"semantic"、"keyword"。
            exact_phrase: 可选，精确匹配原话片段或特定代号，最多 4096 字。
            rerank: 可选，是否启用本地 Cross-Encoder 重排精排（默认 None 跟随 config.toml 全局开关，传 True/False 可单次覆盖）。
            edition: 读取版本："auto"（默认，优先人工确认且未过期的忠实校对稿，其余自动回退原稿）、"confirmed"（同 auto）或 "original"（强制仅检索原始资料）。
            use_glossary_aliases: 可选，对未清洗原稿启用已确认专名词表别名召回。
            group_by_source: 可选，为 True 时按独立资料去重展示，防止同份访谈刷屏。
            detail: 输出精细度："compact"（默认，防超长溢写）或 "full"（完整原文与绝对路径）。
            max_chars: 单次返回最大字符预算（默认 10000，范围 1500..60000）。
        """
        if edition not in {"auto", "original", "confirmed"}:
            return "读取版本（edition）仅支持 auto（优先确认稿）、original（原始资料）或 confirmed（确认校对稿）。"
        try:
            safe_top_k = max(1, min(int(top_k), 50))
            safe_budget = max(1500, min(int(max_chars), 60000))
            q_list = list(dict.fromkeys(q.strip() for q in [query, *(queries or [])] if q and q.strip()))
            if not q_list:
                return "请提供至少一个检索词或问法（query 或 queries）。"
            if len(q_list) > 6:
                return "单次批量检索最多支持 6 种问法。"
            eng = get_engine()
            rindex = get_review_bundle()[1] if edition in {"auto", "confirmed"} else None
            fetch_k = min(50, safe_top_k * 3) if (group_by_source or speaker or source_tier or len(q_list) > 1) else safe_top_k

            # Optional alias expansion from confirmed non-speaker glossary when project is specified
            expanded_jobs: list[tuple[str, bool]] = [(q_item, False) for q_item in q_list]
            if use_glossary_aliases and project and not exact_phrase:
                rules = eng.studio_store.list_cleaning_rules(project)
                alias_qs: list[str] = []
                for r in rules:
                    if (
                        r.get("enabled")
                        and r.get("confirmed_by_human")
                        and r.get("rule_type") == "entity_glossary"
                        and r.get("kind") != "speaker"
                        and r.get("canonical_value")
                        and r.get("source_pattern")
                    ):
                        for q_item in q_list:
                            if r["canonical_value"] in q_item:
                                cand_q = q_item.replace(r["canonical_value"], r["source_pattern"])
                                if cand_q != q_item and cand_q not in alias_qs:
                                    alias_qs.append(cand_q)
                for aq in alias_qs[:8]:
                    expanded_jobs.append((aq, True))

            from paper_rag.ranking import primary_source_tier
            from paper_rag.review_text import _header as _parse_speaker_header

            cleaned_keys = eng.studio_store.cleaned_primary_keys(project=project) if source_tier else None
            merged: list[SearchHit] = []
            seen_keys: set[tuple[str, str, str, str | int]] = set()
            for q_item, is_alias in expanded_jobs:
                batch = eng.search_primary(
                    query=q_item,
                    project=project,
                    sub_kb=sub_kb,
                    top_k=fetch_k,
                    doc_filter=doc_filter,
                    exclude_doc_filter=exclude_doc_filter,
                    tag=tag,
                    clean_status=clean_status,
                    mode="keyword" if is_alias else mode,
                    exact_phrase=exact_phrase,
                    rerank=False if is_alias else rerank,
                    review_index=None if is_alias else rindex,
                )
                for h in batch:
                    if source_tier and primary_source_tier(h, cleaned_keys) != source_tier:
                        continue
                    if speaker:
                        active = False
                        utterance = []
                        for line in h.content.splitlines():
                            parsed = _parse_speaker_header(line)
                            if parsed:
                                active = parsed[0] == speaker
                            if active:
                                utterance.append(line)
                        if not utterance or (exact_phrase and exact_phrase not in "\n".join(utterance)):
                            continue
                        h.content = "\n".join(utterance)
                    k = (h.project, h.relative_path, h.review_version or "", h.segment_id or h.chunk_index)
                    if k not in seen_keys:
                        seen_keys.add(k)
                        merged.append(h)

            hits = merged if group_by_source else merged[:safe_top_k]
            return _format_hits(
                hits,
                kb="primary",
                edition=edition,
                engine=eng,
                detail=detail,
                max_chars=safe_budget,
                group_by_source=group_by_source,
            )
        except Exception as exc:
            return explain(exc, "search")

    def _project_local(project: str | None = None):
        from paper_rag.research.catalog import Scope
        from paper_rag.research.tools import Local

        eng = get_engine()
        eng.reload_config_if_changed()
        roots = eng.config.resolve_primary_projects()
        if project:
            norm = normalize_nfc(project.strip())
            matched = next((k for k in roots if normalize_nfc(k) == norm), None)
            if matched is None:
                raise InputProblem(f"未找到一手资料项目 {project!r}，请先调用 list_primary_projects 核对。")
            proj = matched
        else:
            proj = "default" if "default" in roots else (next(iter(roots), "") if roots else "")
            if not proj:
                raise InputProblem("当前尚无可用的一手资料项目，请先在工作台创建项目。")
        core, rindex = get_review_bundle()
        return Local(Scope(eng, core, rindex, proj), write=not retrieval_only)

    @mcp.tool(annotations=read_only)
    def get_chunk_context(
        kb: Literal["theory", "primary"],
        chunk_index: int,
        doc_id: int | None = None,
        project: str | None = None,
        relative_path: str | None = None,
        window: int = 2,
        edition: Literal["auto", "original", "confirmed"] = "auto",
        review_version: str | None = None,
        revision: str | None = None,
    ) -> str:
        """展开某个检索命中片段的前后相邻切片，还原完整语境，防止引用断章取义。

        支持传入 `(doc_id)` 或 `(relative_path, project)` 定位，默认 `edition="auto"` 自动对齐版本。
        """
        if chunk_index < 0:
            return "片段编号不能为负数。请从第 0 段开始。"
        if window < 0 or window > 10:
            return "前后各读几段（window）请填写 0 到 10 之间的整数。"
        if edition not in {"auto", "original", "confirmed"}:
            return "读取版本（edition）仅支持 auto（优先确认稿）、original（原始资料）或 confirmed（确认校对稿）。"
        if edition == "confirmed" and kb != "primary":
            return "理论文献库没有校对稿版本，请使用默认原件读取（edition='original'）。"
        if relative_path:
            try:
                from paper_rag.research import reading

                loc = _project_local(project if kb == "primary" else None)
                cat = loc.s.catalog(kb)
                info = cat.resolve(
                    relative_path=relative_path,
                    edition="original" if kb == "theory" else edition,
                    revision=revision,
                )
                if review_version and info.get("review_version") != review_version:
                    return "所指定的校对稿版本（review_version）已过期或已撤回，请重新检索获取最新校对稿。"
                data = reading.read(cat, info, chunk_index=chunk_index, window=window, max_bytes=12000)
                return reading.pack(data)
            except Exception as exc:
                return explain(exc, "file")
        if doc_id is None or doc_id <= 0:
            return "资料编号无效。请提供有效的 doc_id 或 relative_path。"
        effective_edition = edition
        if effective_edition == "auto":
            effective_edition = "confirmed" if (kb == "primary" and review_version) else "original"
        try:
            if effective_edition == "confirmed":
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
        doc_id: int | None = None,
        project: str | None = None,
        relative_path: str | None = None,
        start_chunk: int = 0,
        limit: int = 10,
        page_start: int | None = None,
        page_end: int | None = None,
        section_filter: str | None = None,
        edition: Literal["auto", "original", "confirmed"] = "auto",
        review_version: str | None = None,
        revision: str | None = None,
        max_chars: int = 10000,
    ) -> str:
        """按顺序分页、按物理页码或按章节读取指定文献或一手文档的连续区段全文。"""
        if start_chunk < 0:
            return "起始片段编号不能为负数。请从第 0 段开始。"
        if limit < 1 or limit > 30:
            return "每次读取的段数（limit）请填写 1 到 30 之间的整数。"
        if edition not in {"auto", "original", "confirmed"}:
            return "读取版本（edition）仅支持 auto（优先确认稿）、original（原始资料）或 confirmed（确认校对稿）。"
        if edition == "confirmed" and kb != "primary":
            return "理论文献库没有校对稿版本，请使用默认原件读取（edition='original'）。"

        # Structured page/section or relative_path reading delegates cleanly to research.reading
        if relative_path or page_start is not None or page_end is not None or section_filter:
            try:
                from paper_rag.research import reading

                eng = get_engine()
                resolved_rel = relative_path
                resolved_proj = project
                if not resolved_rel:
                    if doc_id is None or doc_id <= 0:
                        return "请提供有效的 doc_id 或 relative_path。"
                    st = get_review_bundle()[1].store if (kb == "primary" and edition == "confirmed") else eng.get_store(kb)
                    with st._lock:
                        rec = st._conn.execute(
                            "SELECT project, relative_path FROM documents WHERE doc_id=?", (doc_id,)
                        ).fetchone()
                    if not rec:
                        return "没有找到这份资料。请核对知识库并重新检索。"
                    resolved_proj = rec["project"] if kb == "primary" else None
                    resolved_rel = rec["relative_path"]
                loc = _project_local(resolved_proj if kb == "primary" else None)
                cat = loc.s.catalog(kb)
                info = cat.resolve(
                    relative_path=resolved_rel,
                    edition="original" if kb == "theory" else edition,
                    revision=revision,
                )
                if review_version and info.get("review_version") != review_version:
                    return "所指定的校对稿版本（review_version）已过期或已撤回，请重新检索获取最新校对稿。"
                safe_bytes = max(2048, min(int(max_chars), 60000))
                data = reading.read(
                    cat,
                    info,
                    start_chunk=start_chunk,
                    limit=limit,
                    page_start=page_start,
                    page_end=page_end,
                    section_filter=section_filter,
                    max_bytes=safe_bytes,
                )
                return reading.pack(data)
            except Exception as exc:
                return explain(exc, "file")

        if doc_id is None or doc_id <= 0:
            return "资料编号无效。请重新检索并选择一份资料。"
        effective_edition = edition
        if effective_edition == "auto":
            effective_edition = "confirmed" if (kb == "primary" and review_version) else "original"
        try:
            if effective_edition == "confirmed":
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
                    "",
                ]
                total_len = sum(len(x) + 1 for x in lines)
                next_ch = data["next_start_chunk"]
                for ch in data["chunks"]:
                    loc = f" | {ch['location']}" if ch["location"] else ""
                    seg_note = f" | segment_id={ch['section']}" if ch["section"] else ""
                    fence = _markdown_fence(ch["content"])
                    blk = [f"## Chunk #{ch['chunk_index']}{loc}{seg_note}", f"{fence}text", ch["content"], fence, ""]
                    blk_len = sum(len(x) + 1 for x in blk)
                    if total_len + blk_len > max_chars - 200 and ch["chunk_index"] > data["start_chunk"]:
                        next_ch = ch["chunk_index"]
                        break
                    lines.extend(blk)
                    total_len += blk_len
                if next_ch is not None:
                    lines.append(
                        f"提示：文档尚未读完，可继续调用 `read_document_excerpt(kb='primary', doc_id={doc_id}, "
                        f"start_chunk={next_ch}, limit={limit}, edition='confirmed', review_version='{pub['version']}')`。"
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
            "",
        ]
        total_len = sum(len(x) + 1 for x in lines)
        next_ch = data["next_start_chunk"]
        for ch in data["chunks"]:
            loc = f" | {ch['location']}" if ch["location"] else ""
            sec = f" | {ch['section']}" if ch["section"] else ""
            fence = _markdown_fence(ch["content"])
            blk = [f"## Chunk #{ch['chunk_index']}{loc}{sec}", f"{fence}text", ch["content"], fence]
            blk.extend(_citation_lines(scan_pages.verified(
                get_engine(), kb, data["project"], data["relative_path"], doc_id, ch)))
            blk.append("")
            blk_len = sum(len(x) + 1 for x in blk)
            if total_len + blk_len > max_chars - 200 and ch["chunk_index"] > data["start_chunk"]:
                next_ch = ch["chunk_index"]
                break
            lines.extend(blk)
            total_len += blk_len

        if next_ch is not None:
            lines.append(
                f"提示：文档尚未读完，可继续调用 `read_document_excerpt(kb='{kb}', doc_id={doc_id}, start_chunk={next_ch}, limit={limit})`。"
            )
        return "\n".join(lines)

    @mcp.tool(annotations=read_only)
    def list_theory_sources(
        topic: str | None = None,
        keyword: str | None = None,
        limit: int = 100,
        offset: int = 0,
        compact: bool = True,
    ) -> str:
        """列出全局【理论文献库】中已入库的文献清单（支持 limit/offset 分页、紧凑模式与题录摘要）。"""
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
                    if ann.get("author_or_role"):
                        d["author_or_role"] = ann["author_or_role"]
                    venue = _sanitize_venue_note(ann.get("note", ""))
                    if venue:
                        d["venue_note"] = venue
                    d["has_ai_summary"] = bool(ann.get("ai_summary"))
                if compact:
                    d.pop("source_path", None)
                    d.pop("file_hash", None)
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
                indent=2 if not compact else None,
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
        compact: bool = True,
    ) -> str:
        """列出【一手资料库】指定论文项目/子库下的全部一手文件清单（支持 limit/offset 分页、紧凑模式与确认校对稿状态）。"""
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
                    d["has_ai_summary"] = bool(ann.get("ai_summary"))
                if key in norm_valid and key in confirmed_doc_ids:
                    d["has_confirmed_edition"] = True
                    d["confirmed_doc_id"] = confirmed_doc_ids[key]
                    d["confirmed_review_version"] = norm_valid[key]
                else:
                    d["has_confirmed_edition"] = False
                    if key in norm_published:
                        d["confirmed_stale"] = True
                if compact:
                    d.pop("source_path", None)
                    d.pop("file_hash", None)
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
                indent=2 if not compact else None,
            )
        except Exception as exc:
            return _json_error(explain(exc, "file"))

    @mcp.tool(annotations=read_only)
    def list_kb_overview(project: str | None = None) -> str:
        """查看双库及所有子知识库的覆盖度全景（可传 project 仅聚焦单个一手项目防止超长）。"""
        try:
            data = get_engine().get_studio_overview()
            if project:
                norm_p = normalize_nfc(project.strip())
                projs = data.get("primary", {}).get("projects", [])
                filtered = [p for p in projs if normalize_nfc(p.get("project", "")) == norm_p]
                data["primary"] = {**data.get("primary", {}), "projects": filtered, "project_count": len(filtered)}
            return json.dumps(data, ensure_ascii=False, indent=2)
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
        sub_kb 请填当前库或项目实际存在的相对路径。未建子库的建议将归入最近的已有上级或本库根目录。
        """
        try:
            engine = get_engine()
            engine.reload_config_if_changed()
            if kb == "theory":
                clean_project = ""
                root = engine.config.theory_dir
            elif kb == "primary":
                if not (project or "").strip():
                    return _json_error(
                        "添加一手资料缺口前，请先查看项目列表并选择已有项目。"
                    )
                validated = validate_project_name(project)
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
                root = all_projects[matched]
            else:
                return _json_error("请选择理论文献库或一手资料库。")

            if not title.strip():
                return _json_error("请写明需要补充的资料，再加入清单。")
            destination = gap_destination(root, sub_kb)
            item = engine.studio_store.add_gap(
                kb=kb,
                title=title,
                project=clean_project,
                sub_kb=destination,
                note=note,
                source="ai",
            )
            message = "已将缺口建议同步至桌面工作台待补清单（来源标记：AI 建议）"
            if destination != sub_kb.strip():
                message += f"。建议子库未匹配，已归入「{destination or '根目录'}」。"
            return json.dumps(
                {"message": message, "item": item},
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

    @mcp.tool(annotations=read_only)
    def get_document_outline(
        kb: Literal["theory", "primary"],
        relative_path: str | None = None,
        project: str | None = None,
        edition: Literal["auto", "original", "confirmed"] = "auto",
        doc_id: int | None = None,
        max_bytes: int = 8192,
        cursor: str | None = None,
    ) -> str:
        """获取文献或一手资料的结构化目录（书签/章节、页码范围、估计字数与版本状态），避免盲翻长文。"""
        try:
            from paper_rag.research import reading

            resolved_rel = relative_path
            resolved_proj = project
            if not resolved_rel and doc_id is not None:
                st = get_review_bundle()[1].store if (kb == "primary" and edition == "confirmed") else get_engine().get_store(kb)
                with st._lock:
                    rec = st._conn.execute(
                        "SELECT project, relative_path FROM documents WHERE doc_id=?", (doc_id,)
                    ).fetchone()
                if not rec:
                    return _json_error("没有找到这份资料。请核对知识库并重新检索。")
                resolved_proj = rec["project"] if kb == "primary" else None
                resolved_rel = rec["relative_path"]
            loc = _project_local(resolved_proj if kb == "primary" else None)
            data = loc(
                "get_document_outline",
                dict(
                    kb=kb,
                    relative_path=resolved_rel,
                    project=resolved_proj if kb == "primary" else None,
                    edition="original" if kb == "theory" else edition,
                    revision=None,
                    doc_id=None,
                    max_bytes=max_bytes,
                    cursor=cursor,
                ),
            )
            return reading.pack(data)
        except Exception as exc:
            return _json_error(explain(exc, "file"))

    @mcp.tool(annotations=read_only)
    def verify_quotes(
        quotes: list[dict | str],
        kb: Literal["theory", "primary"] = "primary",
        project: str | None = None,
        edition: Literal["auto", "original", "confirmed"] = "auto",
        include_unpublished_review: bool = False,
        max_bytes: int = 8192,
        cursor: str | None = None,
    ) -> str:
        """每批最多 50 条逐字核验原话出处，精准区分精确命中、发言人错位、同句歧义、近似差异、未发布草稿与缺失来源。"""
        try:
            from paper_rag.research import reading

            if kb == "primary" and not (project or "").strip():
                return _json_error("核验一手资料原话时请传入 project 项目名。")
            loc = _project_local(project if kb == "primary" else None)
            data = loc(
                "verify_quotes",
                dict(
                    quotes=quotes,
                    kb=kb,
                    project=loc.s.project if kb == "primary" else None,
                    edition="original" if kb == "theory" else edition,
                    include_unpublished_review=include_unpublished_review,
                    max_bytes=max_bytes,
                    cursor=cursor,
                ),
            )
            return reading.pack(data)
        except Exception as exc:
            return _json_error(explain(exc, "search"))

    @mcp.tool(annotations=read_only)
    def get_project_glossary(
        project: str,
        relative_path: str | None = None,
        keyword: str = "",
        max_bytes: int = 8192,
        cursor: str | None = None,
    ) -> str:
        """读取指定项目已确认的专名与别名词表（不含发言人身份对照表）。"""
        try:
            from paper_rag.research import reading

            loc = _project_local(project)
            data = loc(
                "get_project_glossary",
                dict(
                    project=loc.s.project,
                    relative_path=relative_path,
                    keyword=keyword,
                    max_bytes=max_bytes,
                    cursor=cursor,
                ),
            )
            return reading.pack(data)
        except Exception as exc:
            return _json_error(explain(exc, "file"))

    @mcp.tool(annotations=read_only)
    def get_bibliography(
        relative_paths: list[str] | None = None,
        topic: str | None = None,
        probe_pdf_pages: bool = False,
        offset: int = 0,
        limit: int = 50,
        max_bytes: int = 8192,
        cursor: str | None = None,
    ) -> str:
        """读取理论文献库的结构化题录字段（刊名、卷期、起止页、DOI、印刷页候选与缺失项），不泄露私人备注。"""
        try:
            from paper_rag.research import reading

            loc = _project_local(None)
            data = loc(
                "get_bibliography",
                dict(
                    relative_paths=relative_paths,
                    topic=topic,
                    probe_pdf_pages=probe_pdf_pages,
                    offset=offset,
                    limit=limit,
                    max_bytes=max_bytes,
                    cursor=cursor,
                ),
            )
            return reading.pack(data)
        except Exception as exc:
            return _json_error(explain(exc, "file"))

    @mcp.tool(annotations=read_only)
    def get_research_brief(
        project: str,
        notebook_id: str | None = None,
        include_rejected: bool = False,
        cursor: str | None = None,
        max_bytes: int = 8192,
    ) -> str:
        """读取指定项目研究本的已确认事实/论点/反例、待核候选、失效依据与交接进度。"""
        try:
            from paper_rag.research import reading

            loc = _project_local(project)
            data = loc(
                "get_research_brief",
                dict(
                    project=loc.s.project,
                    notebook_id=notebook_id,
                    include_rejected=include_rejected,
                    cursor=cursor,
                    max_bytes=max_bytes,
                ),
            )
            return reading.pack(data)
        except Exception as exc:
            return _json_error(explain(exc, "file"))

    @mcp.tool(annotations=read_only)
    def audit_manuscript_citations(
        file_path: str,
        project: str,
        baseline_file_path: str | None = None,
        notebook_id: str | None = None,
        work: str = "",
        include_unpublished_review: bool = False,
        mask: list[str] | None = None,
        section: Literal["all", "changes", "quotes", "affected"] = "all",
        cursor: str | None = None,
        max_bytes: int = 12000,
    ) -> str:
        """只读核对本地 DOCX 或 Markdown 稿件：位置级脚注、顺序引注、改稿差异与引语核验（先查研究本，未登记者自动直查双库）。"""
        try:
            from paper_rag.research import reading

            loc = _project_local(project)
            data = loc(
                "audit_manuscript_citations",
                dict(
                    project=loc.s.project,
                    file_path=file_path,
                    baseline_file_path=baseline_file_path,
                    notebook_id=notebook_id,
                    work=work,
                    include_unpublished_review=include_unpublished_review,
                    mask=mask,
                    section=section,
                    cursor=cursor,
                    max_bytes=max_bytes,
                ),
            )
            return reading.pack(data)
        except Exception as exc:
            return _json_error(explain(exc, "file"))

    @mcp.tool(annotations=write_ann)
    def update_kb_gap(
        gap_id: int,
        status: Literal["open", "done"] | None = None,
        note: str | None = None,
        title: str | None = None,
    ) -> str:
        """更新桌面工作台【缺口待补清单】中指定条目的状态（open/done）、备注或标题。"""
        try:
            updated = get_engine().studio_store.update_gap(
                int(gap_id), title=title, note=note, status=status
            )
            if updated is None:
                return _json_error("未找到该缺口条目，请先调用 list_kb_gaps 核对编号。")
            return json.dumps({"ok": True, "item": updated}, ensure_ascii=False, indent=2)
        except Exception as exc:
            return _json_error(explain(exc, "gap"))

    @mcp.tool(annotations=write_ann)
    def save_research_entry(
        project: str,
        kind: Literal["fact", "claim", "counter", "entity_rule", "mapping", "checkpoint"],
        data: dict,
        request_id: str,
        notebook_id: str | None = None,
        notebook_title: str = "",
        question: str = "",
        works: list[str] | None = None,
        supersedes: str | None = None,
    ) -> str:
        """向指定项目研究本提交候选条目（固定 ai_proposed，由研究者在工作台确认；缺省自动复用或创建研究本）。"""
        try:
            from paper_rag.research import reading

            loc = _project_local(project)
            res = loc(
                "save_research_entry",
                dict(
                    project=loc.s.project,
                    kind=kind,
                    data=data,
                    request_id=request_id,
                    notebook_id=notebook_id,
                    notebook_title=notebook_title,
                    question=question,
                    works=works,
                    supersedes=supersedes,
                ),
            )
            return reading.pack(res)
        except Exception as exc:
            return _json_error(explain(exc, "file"))

    if retrieval_only:
        mcp.remove_tool("add_kb_gap")
        mcp.remove_tool("update_kb_gap")
        mcp.remove_tool("sync_knowledge_base")
        mcp.remove_tool("save_research_entry")
    return mcp


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", help="仅查阅所选项目与理论库，启用研究工具")
    parser.add_argument("--studio-port",type=int,help="使用工作台授权的研究本与所选稿件")
    args = parser.parse_args()
    try:
        server = create_server(args.project, studio_port=args.studio_port)
    except InputProblem:
        parser.error("请核对研究项目、资料库及连接设置。")
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
