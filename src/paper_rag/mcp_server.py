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
import threading
from contextlib import contextmanager
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import StrictBool, StrictInt

from paper_rag import __version__
from paper_rag.config import load_config, validate_project_name
from paper_rag.feedback import InputProblem, explain, OperationProblem
from paper_rag import scan_pages, source_roles
from paper_rag.mcp_registry import BRIEF_GUIDE, KnowledgeServer, problem
from paper_rag.indexer import DualKnowledgeEngine, gap_destination
from paper_rag.research.legacy_bibliography import legacy_ris_fields
from paper_rag.review_core import ReviewCore
from paper_rag.research.comparison_schema import OutlineDocuments, ReadingRanges
from paper_rag.research.quote_schema import Quotes, QuoteView
from paper_rag.review_index import ConfirmedOnly, ReviewIndex, passage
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
3. 结构化精读、原话核验与稿件复核：先用 `get_document_outline` 看目录再按页/章调 `read_document_excerpt`；用 `verify_quotes` 批量逐字核验引语；用 `audit_manuscript_citations` 只读核对 DOCX/Markdown 稿件；用 `get_research_brief` 查看研究本。
4. 资料覆盖度与缺口协作：使用 `list_kb_overview` 查看覆盖度；使用 `list_kb_gaps` 查看待补清单。

学术写作铁律：
- 严禁混淆理论文献与一手资料来源：论证理论对话调用 `search_theory`，呈现经验/田野证据调用 `search_primary`（强烈建议先确认并传入 `project`，可用 `queries` 多问法与 `exclude_doc_filter`、`speaker`、`group_by_source` 精准检索）。
- 直接引用或长段转述须先核实语境。片段命中用 `get_chunk_context` 展开。查找原句或编号可选 mode="literal"，按来源位置返回全部出现，start/end 为正文或发言段内字符位置，不能当作片段号。核引请回到对应稿本和原页。
- 引用一手资料原话时必须一字不改、保留受访者/文件与页码/行号出处。
- 默认 `edition="auto"` 优先读取人工确认且未过期的「忠实校对稿」，其余自动回退原稿并在元数据标明实际版本；如需强制只看原稿传 `edition="original"`。未发布清洗草稿须显式传 `include_unpublished_review=True` 预核，定稿前须在工作台发布。
- 若双库均未检索到相关证据，如实告知用户，严禁编造文献或原话。
"""

_engine: DualKnowledgeEngine | None = None
_review_bundle: tuple[DualKnowledgeEngine, ReviewCore, ReviewIndex] | None = None


_init_lock = threading.RLock()


def get_engine() -> DualKnowledgeEngine:
    # Simultaneous first MCP calls arrive on different SDK worker threads.
    # Share initialization only. Searches and model inference run outside it.
    with _init_lock:
        return _current_engine()


def _current_engine() -> DualKnowledgeEngine:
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
    with _init_lock:
        return _current_review(get_engine())


def _current_review(eng):
    global _review_bundle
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


@contextmanager
def _primary_batch(engine, questions, mode, rerank):
    """Give a costly group a chance to deliver before the next cold group.

    Single questions, non-ranked work, custom backends and already encoded
    groups bypass this queue. The query-vector hint is used for scheduling
    only. Every call still resolves filters, permissions and results afresh.
    """
    from paper_rag.ranking import digest
    from paper_rag.reranker import DEFAULT_RERANKER_MODEL, LocalReranker

    model = getattr(engine, "reranker", None)
    if (len(questions) < 2 or mode not in ("hybrid", "semantic")
            or type(model) is not LocalReranker or model.model_name != DEFAULT_RERANKER_MODEL
            or not (engine.config.reranker.enabled if rerank is None else rerank)
            or all(engine._vectors.get((engine.embedder.model_name, digest(q))) is not None
                   for q in questions)):
        yield
        return
    with engine._primary_queries_lock:
        # A library switch while waiting invalidates this invocation.
        if get_engine() is not engine:
            raise InputProblem("资料库已切换，请重新连接后再查。")
        yield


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
    return json.dumps(problem(message), ensure_ascii=False, indent=2)


def _citation_lines(items):
    lines = []
    for item in items:
        fence = _markdown_fence(item["quote"])
        lines.extend([f"- 以下引文的出处已人工核实（仅限所列原句） · {item['label']}",
                      f"{fence}text", item["quote"], fence])
    return lines


def _sanitize_venue_note(raw_note: str, confirmed=None) -> str:
    """Rebuild the legacy display string exclusively from allowed fields."""
    fields = legacy_ris_fields(raw_note)
    for k, value in (confirmed or {}).items():
        if k in ("venue", "volume", "issue", "journal_page_range", "doi"):
            if value:
                fields[k] = value
            else:
                fields.pop(k, None)
    loc = f"Vol.{fields['volume']}" if "volume" in fields else ""
    if "issue" in fields:
        loc += f"({fields['issue']})"
    if "journal_page_range" in fields:
        loc += f":{fields['journal_page_range']}"
    doi = f"DOI: {fields['doi']}" if "doi" in fields else ""
    return " · ".join(part for part in (fields.get("venue"), loc, doi) if part)


def _format_hits(
    hits: list[SearchHit],
    kb: str,
    *,
    edition: str = "original",
    engine=None,
    detail: str = "full",
    max_chars: int | None = None,
    group_by_source: bool = False,
    top_k: int | None = None,
    questions=(),
    exact_phrase=None,
    speaker=None,
    source_tiers=None,
    drafts_excluded=False,
) -> str:
    requested = top_k if top_k is not None else len(hits)
    effective = max(1, requested)

    def counts(selected, delivered):
        return (f"请求 {requested} 条，生效上限 {effective} 条，入选 {selected} 条，"
                f"本次交付 {delivered} 条，预算省略 {selected-delivered} 条")

    if not hits:
        if kb == "primary" and edition == "confirmed":
            reason = "在有效的忠实校对稿中未检索到匹配片段。可用 list_primary_sources 核对确认状态，或用 auto 同时查找没有确认稿的原始资料。"
        else:
            reason = (f"在 `{kb}` 知识库中未检索到匹配片段。"
                      "可核对同步状态、放宽筛选范围或改用关键词检索。")
        return counts(0, 0) + "\n" + reason + (source_roles.NOTICE if drafts_excluded else "")

    from paper_rag.evidence_resolver import canonical as _canonical
    from paper_rag.ranking import primary_source_tier

    shown_hits = hits
    def source_key(hit):
        return hit.project or "", _canonical(hit.relative_path)

    source_counts: dict[tuple[str, str], int] = {}
    for h in hits:
        ck = source_key(h)
        source_counts[ck] = source_counts.get(ck, 0) + 1
    if group_by_source:
        deduped: list[SearchHit] = []
        seen_src: set[tuple[str, str]] = set()
        for h in hits:
            ck = source_key(h)
            if ck not in seen_src:
                seen_src.add(ck)
                deduped.append(h)
        shown_hits = deduped

    # Candidate expansion improves recall. The user limit applies to the
    # final groups, never to individual engine calls or pre-filtered rows.
    shown_hits = shown_hits[:effective]
    anns: dict[tuple[str, str], dict] = {}
    if engine is not None:
        try:
            if kb == "theory":
                anns = {
                    (normalize_nfc(p), normalize_nfc(r)): v
                    for (p, r), v in engine.studio_store.list_annotations("theory", project="").items()
                }

        except Exception:
            anns = {}

    if kb == "theory":
        header_note = "[理论文献库检索结果 — 引用请核对页码与原文语境]"
    elif edition == "confirmed":
        header_note = "[一手资料库检索结果（仅有效的忠实校对稿）]"
    elif edition == "auto":
        header_note = (
            "[一手资料库检索结果（优先忠实校对稿，原话只读溯源）— 仅人工确认且未过期的忠实校对稿优先展示，"
            "其余回退原始资料；严禁擅自改写引号内受访者原话，引用请标明版本与出处]"
        )
    else:
        header_note = "[一手资料库检索结果 — 原话只读溯源：严禁擅自改写/润色引号内受访者原话]"
    if drafts_excluded:
        header_note += " " + source_roles.NOTICE
    if kb == "primary" and (authors := {source_key(h) for h in shown_hits if h.draft_basis}):
        header_note += f" 入选来源含作者成果或疑似稿件 {len(authors)} 份，不能计为独立佐证。"
    blocks: list[str] = []
    upgrades = []
    catalogs = {}
    selected = len(shown_hits)
    tail = "按实际稿本和位置调用 get_chunk_context 核查语境。用 get_document_outline 获取 revision 和 layout 续读。"

    def summary(n):
        files = len({source_key(h) for h in shown_hits[:n]})
        note = f"本批共命中 {selected} 条相关片段，已交付内容涉及 {files} 个文件来源。候选不代表全文总数或独立证据数。"
        if n < selected:
            note += f" 已达到返回预算（max_chars={max_chars}），可提高 max_chars 或缩小范围。"
        return counts(selected, n) + "\n" + header_note + "\n" + note

    tier_labels = {
        "policy": "政策与档案",
        "fieldnotes": "田野笔记",
        "cleaned_transcript": "忠实校对稿",
        "raw_transcript": "原始转录稿",
        "unclassified": "其他资料",
    }
    # Include separators, labels, citations, and the final guidance in the
    # budget. Never cut a metadata field, code fence or citation in half.
    total_chars = len(tail) + 2
    from paper_rag.research import delivery

    adaptive = detail == "auto" and not speaker
    extra_text = []
    snippet_cap = None if detail == "full" else 450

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
            venue = _sanitize_venue_note(ann.get("note", ""), ann.get("confirmed_bibliography"))
            if venue:
                meta_parts.append(f"题录={venue}")
            if ann.get("tags"):
                meta_parts.append(f"标签={','.join(ann['tags'][:5])}")
        else:
            meta_parts.append(f"项目={h.project}")
            if h.sub_kb:
                meta_parts.append(f"一手子库={h.sub_kb}")
            tier = (source_tiers or {}).get(source_key(h)) or primary_source_tier(h)
            if tier == "working_draft":
                label = source_roles.LABELS.get(h.draft_basis, "作者旧稿")
                meta_parts.append(f"资料用途={label}，请另核原始证据")
            elif tier:
                meta_parts.append(f"证据层级={tier_labels.get(tier, tier)}")
            if h.review_version:
                meta_parts.append("版本=忠实校对稿")
                meta_parts.append(f"review_version={h.review_version}")
                if h.segment_id:
                    meta_parts.append(f"segment_id={h.segment_id}")
            elif h.review_stale:
                meta_parts.append("版本=原始资料（原件已更新，旧校对稿待重新核对）")
            elif tier=="working_draft":
                meta_parts.append("版本=文件原文")
            elif edition == "auto":
                meta_parts.append("版本=原始资料（尚无确认校对稿）")
            else:
                meta_parts.append("版本=原始资料")
        if h.location:
            meta_parts.append(f"位置={h.location}")
        if h.section and not (h.review_version and h.section == "忠实校对稿"):
            meta_parts.append(f"章节={h.section}")
        if group_by_source:
            cnt = source_counts.get(source_key(h), 1)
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
        common = list(meta_parts)
        follow = None
        if snippet_cap and len(body) > snippet_cap:
            from paper_rag.research.snippets import excerpt

            clip = excerpt(body, snippet_cap, questions, exact_phrase)
            body = clip["text"]
            shown = "、".join(map(str, clip["visible_questions"]))
            missing = "、".join(map(str, clip["omitted_questions"]))
            span = "发言人筛选后节选" if speaker else "片段节选"
            meta_parts.append(f"{span}：前略 {clip['omitted_before']} 字，后略 {clip['omitted_after']} 字")
            match = f"问法可见={shown}" if shown else ("本节选未完整展示问法" if missing else "未定位完整问法")
            if missing:
                match += f"｜另有未展示匹配={missing}"
            meta_parts.append(match)
            if engine is not None and getattr(h, "source_revision", None):
                follow = _context_args(engine, h, kb, catalogs, filtered=bool(speaker))

        citations = _citation_lines(scan_pages.hit_citations(engine, h)) if engine is not None else []

        def render_block(text, metadata):
            block = [
                f"### [{i}] {h.title} (`{h.relative_path}`)",
                f"- 元数据: {' | '.join(metadata)} | 相关性: {score_info}",
            ]
            if detail == "full":
                block.append(f"- 原文件路径: `{h.source_path}`")
            if follow:
                block.append("- 续读 get_chunk_context: " + json.dumps(follow, ensure_ascii=False, separators=(",", ":")))
            fence = _markdown_fence(text)
            block.extend([f"{fence}text", text, fence, *citations, ""])
            return "\n".join(block)

        rendered = render_block(body, meta_parts)
        expanded = None
        if body != h.content and not speaker and len(h.content) <= (max_chars or 60000):
            from paper_rag.research.snippets import keep_pdf_context

            if keep_pdf_context(h.relative_path, h.location, h.content):
                expanded = render_block(h.content, common)
                if len(expanded) <= len(rendered):
                    rendered, expanded = expanded, None
            elif adaptive and delivery.COMPLETE_TEXT and delivery.safe_to_expand(h):
                restored = render_block(h.content, common)
                extra_text.append((len(restored)-len(rendered),len(blocks),restored))
        size = len(rendered) + 1
        if max_chars is not None and total_chars + len(summary(i)) + size > max_chars:
            break
        if expanded is not None:
            upgrades.append((len(blocks), len(expanded) - len(rendered), expanded))
        blocks.append(rendered)
        total_chars += size

    # Giving one table more room must never displace the next source.
    total_chars += len(summary(len(blocks)))
    for pos, delta, expanded in upgrades:
        if max_chars is None or total_chars + delta <= max_chars:
            blocks[pos] = expanded
            total_chars += delta

    room = (max_chars if max_chars is not None else 60000) - total_chars
    for delta, pos, expanded in sorted(extra_text):
        if pos < len(blocks) and delta <= room:
            blocks[pos] = expanded
            room -= delta
    if adaptive and group_by_source and delivery.RELATED_HITS and engine is not None:
        groups = delivery.markdown_groups(hits, shown_hits[:len(blocks)])
        shown = [set() for _ in groups]
        checked_leads=set()
        for pos, other in delivery.rounds(groups):
            if room < 100:
                break
            if pos not in checked_leads:
                _context_args(engine,shown_hits[pos],kb,catalogs)
                checked_leads.add(pos)
            pointer = _context_args(engine,other,kb,catalogs)
            position = f"- 同文件补充 · chunk_index={other.chunk_index} | 位置={other.location}"
            if other.segment_id:
                position += " | segment_id=" + other.segment_id
            more = "- 续读 get_chunk_context: " + json.dumps(pointer,ensure_ascii=False,separators=(",",":"))
            if len(position) + len(more) >= room:
                continue
            checked = _citation_lines(scan_pages.hit_citations(engine,other))
            texts = []
            if len(other.content) <= 450 or (delivery.COMPLETE_TEXT and len(other.content) <= room):
                texts.append((other.content,position))
            if len(other.content)>450:
                from paper_rag.research.snippets import excerpt

                short=excerpt(other.content,450,questions,exact_phrase)
                extent=f" | 前略 {short['omitted_before']} 字，后略 {short['omitted_after']} 字"
                texts.append((short["text"],position+extent))
            for words, label in texts:
                fence = _markdown_fence(words)
                extra = "\n".join(["",label,more,f"{fence}text",words,fence,*checked,""])
                if len(extra) <= room:
                    blocks[pos] += extra
                    shown[pos].add(other.chunk_index)
                    room -= len(extra)
                    break
        # Keep pending coordinates visibly outside the quoted text. A
        # locator is not evidence delivered to the assistant.
        for pos, group in enumerate(groups):
            pending = [str(h.chunk_index) for h in group if h.chunk_index not in shown[pos]]
            if pending:
                note = "\n- 同文件尚未展示的片段号：" + "、".join(pending) + "。请按同一稿本续读。\n"
                if len(note) <= room:
                    blocks[pos] += note
                    room -= len(note)

    for cat in catalogs.values():
        cat.validate()
        cat.s.ensure()
    return "\n".join([summary(len(blocks)), "", *blocks, tail])


def _context_args(engine, hit, kb, catalogs, *, filtered=False):
    """Pin the actual edition and layout, never reinterpret a stale chunk id."""
    from paper_rag.research.catalog import CHANGED, Scope, theory_catalog
    from paper_rag.research.reading import pin

    project = hit.project if kb == "primary" else ""
    if project not in catalogs:
        catalogs[project] = (Scope(engine, *get_review_bundle(), project).catalog(kb)
                             if kb == "primary" else theory_catalog(engine))
    cat = catalogs[project]
    info = cat.inspect(hit.relative_path, "confirmed" if hit.review_version else "original")
    if (info["source_version"] != hit.source_revision or info["doc_id"] != hit.doc_id
            or info["review_version"] != (hit.review_version or "")):
        raise InputProblem(CHANGED)
    from paper_rag.research.delivery import check_position
    check_position(cat,info,hit,filtered=filtered)
    args = dict(pin(info), layout=cat.layout(info), chunk_index=hit.chunk_index)
    if project:
        args["project"] = project
    return args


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
    instructions = (
        SERVER_INSTRUCTIONS
        + BRIEF_GUIDE
        + (
            "本连接只读。需要写入时请在工作台操作。"
            if retrieval_only
            else "写入需核对本次客户端实际开放的工具和授权。可用 save_research_entry 提交候选，交由研究者确认。"
            "可用 add_kb_gap、update_kb_gap 管理待补清单。"
        )
    )
    mcp = KnowledgeServer(
        name="paper-rag",
        version=__version__,
        instructions=instructions,
        log_level="ERROR",
    )

    read_only = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
    sync_ann = ToolAnnotations(readOnlyHint=False, idempotentHint=True, openWorldHint=False)
    write_ann = ToolAnnotations(readOnlyHint=False, idempotentHint=False, openWorldHint=False)

    def _literal_result(kb, *, project=None, **args):
        from paper_rag.research import literal, reading

        try:
            params = literal.options(args, default_grouping=False)
            if kb == "primary":
                if not isinstance(project, str) or not project.strip():
                    raise InputProblem("逐项查找一手资料请明确传入 project，先用 list_primary_projects 核对项目。")
                cat = _project_local(project).s.catalog("primary")
            else:
                from paper_rag.research.catalog import theory_catalog

                cat = theory_catalog(get_engine())
            return reading.pack(literal.search(cat, **params))
        except Exception as exc:
            return _json_error(explain(exc, "search"))

    def _brief_result(kb, *, project=None, max_bytes=None, **options):
        """Use the same version-checked scopes and extractive renderer as the project client."""
        from paper_rag.research import reading

        try:
            if kb == "primary" and (not project or not project.strip()):
                raise InputProblem("请明确指定一手资料项目 project，再读取精简结果。")
            local = _local_for_read(kb, project)
            options.update(
                detail="brief",
                general_brief=True,
                max_bytes=reading.BUDGET if max_bytes is None else max_bytes,
            )
            if kb == "primary":
                questions = [q for q in [options["query"], *(options.get("queries") or [])] if q]
                with _primary_batch(local.s.engine, questions, options["mode"], options["rerank"]):
                    data = local("search_primary", dict(project=local.s.project, **options))
            else:
                data = local("search_theory", options)
            return reading.pack(data)
        except Exception as exc:
            return _json_error(explain(exc, "search"))

    @mcp.tool(annotations=read_only)
    def search_theory(
        query: str = "",
        queries: list[str] | None = None,
        top_k: int = 6,
        topic: str | None = None,
        doc_filter: str | None = None,
        exclude_doc_filter: str | None = None,
        tag: str | None = None,
        mode: Literal["hybrid", "semantic", "keyword", "literal"] = "hybrid",
        exact_phrase: str | None = None,
        rerank: bool | None = None,
        group_by_source: bool = False,
        detail: Literal["auto", "compact", "full", "brief"] = "auto",
        max_chars: int = 10000,
        normalized: bool = False,
        cursor: str | None = None,
        max_bytes: int | None = None,
        expand_missing_pages: bool = False,
        literal_view: Literal["positions", "sources"] = "positions",
        literal_source: str | None = None,
    ) -> str:
        """检索全局【理论文献库】（theory_kb，中英混合检索 + 可开关本地重排器，支持多问法、来源去重与紧凑预算）。

        Args:
            query: 检索问题、核心概念、理论流派或关键词（支持中英文跨语言检索，最多 4096 字）。
            queries: 可选，最多 6 种问法批量并行检索并按片段去重。
            top_k: 合并和分组后的交付上限，1 至 50，默认 6。实际交付和预算省略数见首行。
            topic: 可选，按理论子库筛选（如 "01_核心理论"、"03_研究方法"）。
            doc_filter: 可选，按文献标题或相对路径模糊筛选。
            exclude_doc_filter: 可选，逗号分隔的排除关键词（如 "草稿,汇编"）。
            tag: 可选，按桌面工作台标注的自定义标签筛选。
            mode: "hybrid"（默认）、"semantic"（语义）、"keyword"（关键词）或 "literal"（按单个 query 逐项查全文，可选 topic、doc_filter）。
            exact_phrase: 可选，要求片段包含指定短语（不区分大小写，最多 4096 字）。
            rerank: 可选，是否启用本地 Cross-Encoder 重排精排（默认 None 跟随 config.toml 全局开关，传 True/False 可单次覆盖）。
            group_by_source: 可选，为 True 时按独立文献去重展示，防止同篇刷屏。
            detail: "auto" 默认按预算补齐，按来源分组时另列同文件命中。"compact" 保留原精简输出，"full" 返回完整片段与绝对路径。"brief" 按页共享出处，排序结果保留原句、限定与更正线索。
            max_chars: 排序检索的返回字符预算（默认 10000，范围 1500..60000）。
            normalized: 仅 literal 可选，忽略大小写、空白并规范常用标点，仍返回原文位置。
            cursor: literal 或 brief 保留原参数传 next_cursor 续取。partial 为真仍有未查范围。
            max_bytes: literal 或 brief 按字节分页（默认 8192，范围 1024..60000）。literal 不按 top_k 截断。
            literal_view: 仅 literal，默认 positions。sources 每个命中文件给一处原句与 occurrences。position_count 为全部位置数，files 为文件数，sources 为同源组数。不能用代表句概括全文。
            literal_source: 按篇展开时保留原问题和筛选，去掉 cursor，改用 positions 并传该篇返回的 literal_source。
            expand_missing_pages: 仅 literal，先返回命中。缺页总数超过 3 时，missing_pages 按文件列出 missing_page_count 和前 3 个页码 sample_pages。设为 true 从头逐页列出。缺页不能判定为无命中。
        """
        if mode == "literal":
            return _literal_result(
                "theory", query=query, topic=topic, doc_filter=doc_filter, normalized=normalized,
                expand_missing_pages=expand_missing_pages, literal_view=literal_view, literal_source=literal_source,
                cursor=cursor, max_bytes=8192 if max_bytes is None else max_bytes,
                queries=queries, top_k=top_k, exclude_doc_filter=exclude_doc_filter, tag=tag,
                exact_phrase=exact_phrase, rerank=rerank, group_by_source=group_by_source,
                detail=detail, max_chars=max_chars,
            )
        if literal_view != "positions" or literal_source is not None:
            return _json_error("literal_view、literal_source 只适用于 mode='literal'。")
        if expand_missing_pages is not False:
            return _json_error("expand_missing_pages 只适用于 mode='literal'。")
        if detail == "brief" and not normalized:
            return _brief_result(
                "theory",
                query=query,
                queries=queries,
                topic=topic,
                top_k=top_k,
                doc_filter=doc_filter,
                exclude_doc_filter=exclude_doc_filter,
                tag=tag,
                mode=mode,
                exact_phrase=exact_phrase,
                rerank=rerank,
                group_by_source=group_by_source,
                cursor=cursor,
                max_chars=max_chars,
                max_bytes=max_bytes,
            )
        if normalized or cursor is not None or max_bytes is not None:
            return _json_error("normalized、cursor 和 max_bytes 只适用于 mode='literal'。")
        try:
            if type(top_k) is not int or top_k > 50:
                return _json_error("top_k 请填写 1 至 50 的整数。未执行检索。")
            if type(max_chars) is not int or not 1500 <= max_chars <= 60000:
                return _json_error("max_chars 请填写 1500 至 60000 的整数。未执行检索。")
            safe_top_k, safe_budget = max(1, top_k), max_chars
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
            return _format_hits(
                merged,
                top_k=top_k,
                questions=q_list,
                exact_phrase=exact_phrase,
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
        source_tier: Literal[
            "policy", "fieldnotes", "cleaned_transcript", "raw_transcript", "unclassified", "working_draft"
        ]
        | None = None,
        mode: Literal["hybrid", "semantic", "keyword", "literal"] = "hybrid",
        exact_phrase: str | None = None,
        rerank: bool | None = None,
        edition: Literal["auto", "original", "confirmed"] = "auto",
        use_glossary_aliases: bool = False,
        group_by_source: bool = False,
        detail: Literal["auto", "compact", "full", "brief"] = "auto",
        max_chars: int = 10000,
        normalized: bool = False,
        cursor: str | None = None,
        max_bytes: int | None = None,
        start_time: str | None = None,
        end_time: str | None = None,
        cross_interview: bool = False,
        exclude_drafts: bool | None = None,
        expand_missing_pages: bool = False,
        literal_view: Literal["positions", "sources"] = "positions",
        literal_source: str | None = None,
    ) -> str:
        """检索按「论文项目 -> 一手子库」分区的【一手资料库】（primary_kb）。

        Args:
            query: 检索关键词、事件、受访者编号（如 "A-03"）或经验主题，最多 4096 字。
            project: brief 必填。推荐传入论文项目分区名（先调用 list_primary_projects 查看），防止多篇论文串库。
            queries: 可选，最多 6 种问法批量检索（适合多角度与反例交叉检索）。
            sub_kb: 可选，限定一手子库（如 "01_访谈转录"、"03_政策与档案"、"04_反例与冲突材料"、"05_阶段学术成果"）。
            top_k: 合并和分组后的交付上限，1 至 50，默认 6。实际交付和预算省略数见首行。
            doc_filter: 可选，按文件名或路径筛选（如某位受访者访谈稿）。
            exclude_doc_filter: 可选，逗号分隔的排除关键词（如 "分册,草稿"）。
            tag: 可选，按桌面工作台标注的自定义标签筛选。
            clean_status: 可选，按清洗校对状态筛选（raw/needs_review/cleaned/verified）。
            speaker: 可选，按发言人姓名/标签过滤。明确标为书面材料的文件不参与发言人筛选。
            source_tier: 可按材料性质筛选，working_draft 仅查作者旧稿与疑似稿件，原话请核对一手来源。
            exclude_drafts: 排序检索默认排除标为作者旧稿或按名称识别的疑似稿件，false 可一并检索。
                literal 默认查全，true 才排除。名称判断可在工作台标注中纠正。
            mode: "hybrid"（默认）、"semantic"、"keyword" 或 "literal"（按单个 query 逐项查全文，须传 project，可选 sub_kb、doc_filter、edition、speaker）。
            exact_phrase: 可选，精确匹配原话片段或特定代号，最多 4096 字。
            rerank: 可选，是否启用本地 Cross-Encoder 重排精排（默认 None 跟随 config.toml 全局开关，传 True/False 可单次覆盖）。
            edition: 读取版本："auto"（默认，优先人工确认且未过期的忠实校对稿，其余自动回退原稿）、"confirmed"（仅有效的忠实校对稿，没有可用确认稿时返回空）或 "original"（强制仅检索原始资料）。
            use_glossary_aliases: 可选，对未清洗原稿启用已确认专名词表别名召回。
            group_by_source: 可选，为 True 时按独立资料去重展示，防止同份访谈刷屏。
            detail: "auto" 默认按预算补齐，按来源分组时另列同文件命中。"compact" 保留原精简输出，"full" 返回完整片段与绝对路径。"brief" 按页共享出处，排序结果保留原句、限定与更正线索。
            max_chars: 排序检索的返回字符预算（默认 10000，范围 1500..60000）。
            normalized: 仅 literal 可选，忽略大小写、空白并规范常用标点，仍返回原文位置。
            cursor: literal 或 brief 保留原参数传 next_cursor 续取。partial 为真仍有未查范围。
            max_bytes: literal 或 brief 按字节分页（默认 8192，范围 1024..60000）。literal 不按 top_k 截断。
            literal_view: 仅 literal，默认 positions。sources 每个命中文件给一处原句与 occurrences。position_count 为全部位置数，files 为文件数，sources 为同源组数。不能用代表句概括全文。
            literal_source: 按篇展开时保留原问题和筛选，去掉 cursor，改用 positions 并传该篇返回的 literal_source。
            expand_missing_pages: 仅 literal，先返回命中。缺页总数超过 3 时，missing_pages 按文件列出 missing_page_count 和前 3 个页码 sample_pages。设为 true 从头逐页列出。缺页不能判定为无命中。
            start_time: 仅 literal，筛选发言段起点，含本时刻（HH:MM:SS 或 MM:SS）。
            end_time: 仅 literal，筛选发言段起点，不含本时刻。
            cross_interview: 指定项目后跨访谈分查，queries 可列各方分问。按来源分组，返回 JSON，可按 max_bytes 和 cursor 续页。interview.whole_outside 表示整问前列未入选的来源数。
        """
        if mode != "literal" and (literal_view != "positions" or literal_source is not None):
            return _json_error("literal_view、literal_source 只适用于 mode='literal'。")
        if mode != "literal" and expand_missing_pages is not False:
            return _json_error("expand_missing_pages 只适用于 mode='literal'。")
        if detail == "brief" and mode != "literal":
            if normalized or start_time is not None or end_time is not None:
                return _json_error("normalized 和发言起止时间只适用于 mode='literal'。")
            return _brief_result(
                "primary",
                project=project,
                query=query,
                queries=queries,
                sub_kb=sub_kb,
                top_k=top_k,
                doc_filter=doc_filter,
                exclude_doc_filter=exclude_doc_filter,
                tag=tag,
                mode=mode,
                exact_phrase=exact_phrase,
                rerank=rerank,
                group_by_source=group_by_source,
                edition=edition,
                speaker=speaker,
                source_tier=source_tier,
                clean_status=clean_status,
                exclude_drafts=exclude_drafts,
                use_glossary_aliases=use_glossary_aliases,
                cross_interview=cross_interview,
                cursor=cursor,
                max_chars=max_chars,
                max_bytes=max_bytes,
            )
        if cross_interview:
            from paper_rag.research import reading
            if not (project or "").strip() or mode == "literal":
                return _json_error("跨访谈分查请指定一个项目，并使用排序检索。")
            try:
                local = _project_local(project)
                return reading.pack(local("search_primary", dict(
                    query=query, project=local.s.project, queries=queries, sub_kb=sub_kb,
                    edition=edition, mode=mode, top_k=top_k, exact_phrase=exact_phrase,
                    doc_filter=doc_filter, exclude_doc_filter=exclude_doc_filter, tag=tag,
                    clean_status=clean_status, speaker=speaker, source_tier=source_tier, rerank=rerank,
                    use_glossary_aliases=use_glossary_aliases, group_by_source=True, detail=detail,
                    normalized=normalized, start_time=start_time, end_time=end_time, cursor=cursor,
                    max_bytes=max_chars if max_bytes is None else max_bytes, cross_interview=True,
                    exclude_drafts=exclude_drafts,
                )))
            except Exception as exc:
                return _json_error(explain(exc, "search"))
        if mode == "literal":
            return _literal_result(
                "primary", project=project, query=query, sub_kb=sub_kb, doc_filter=doc_filter,
                expand_missing_pages=expand_missing_pages, literal_view=literal_view, literal_source=literal_source,
                exclude_drafts=exclude_drafts,
                edition=edition, speaker=speaker, start_time=start_time, end_time=end_time,
                normalized=normalized, cursor=cursor, max_bytes=8192 if max_bytes is None else max_bytes,
                queries=queries, top_k=top_k, exclude_doc_filter=exclude_doc_filter, tag=tag,
                clean_status=clean_status, source_tier=source_tier, exact_phrase=exact_phrase,
                rerank=rerank, use_glossary_aliases=use_glossary_aliases, group_by_source=group_by_source,
                detail=detail, max_chars=max_chars,
            )
        if normalized or any(x is not None for x in (cursor, max_bytes, start_time, end_time)):
            return _json_error("normalized、cursor、max_bytes 和发言起止时间只适用于 mode='literal'。")
        if edition not in {"auto", "original", "confirmed"}:
            return "读取版本（edition）仅支持 auto（优先确认稿）、original（原始资料）或 confirmed（确认校对稿）。"
        try:
            if type(top_k) is not int or top_k > 50:
                return _json_error("top_k 请填写 1 至 50 的整数。未执行检索。")
            if type(max_chars) is not int or not 1500 <= max_chars <= 60000:
                return _json_error("max_chars 请填写 1500 至 60000 的整数。未执行检索。")
            safe_top_k, safe_budget = max(1, top_k), max_chars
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

            from paper_rag.evidence_resolver import canonical
            from paper_rag.research.catalog import allows_speaker, primary_material, primary_tier_keys
            from paper_rag.review_text import _header as _parse_speaker_header

            draft_scope = source_roles.mode(exclude_drafts, source_tier)
            stats = {}
            merged: list[SearchHit] = []
            kinds = {}
            tiers = {}
            seen_keys: set[tuple[str, str, str, str | int]] = set()
            with _primary_batch(eng, q_list, mode, rerank):
                scope = {}
                # The engine already applies working_draft before scoring.
                if source_tier and source_tier != "working_draft":
                    scope["source_keys"] = primary_tier_keys(eng, project, source_tier, edition, rindex)
                    if not scope["source_keys"]:
                        expanded_jobs = []
                if edition == "confirmed":
                    rindex = ConfirmedOnly(rindex)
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
                        review_index=rindex, draft_scope=draft_scope, timing_out=stats,
                        **scope,
                    )
                    for h in batch:
                        key = h.project, canonical(h.relative_path)
                        if key not in kinds:
                            kinds[key], tiers[key] = primary_material(
                                eng.studio_store, *key, "confirmed" if h.review_version else "original"
                            )
                        kind = kinds[key]
                        if h.draft_basis:
                            tiers[key] = "working_draft"
                            if speaker or is_alias:
                                continue
                        if source_tier and tiers[key] != source_tier:
                            continue
                        if speaker:
                            if not allows_speaker(key[1], kind):
                                continue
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
                        position = (h.chunk_index if detail=="auto" and group_by_source and not speaker
                                    else h.segment_id or h.chunk_index)
                        k = (h.project, h.relative_path, h.review_version or "", position)
                        if k not in seen_keys:
                            seen_keys.add(k)
                            merged.append(h)

            source_roles.verify_hits(eng.studio_store, merged)
            return _format_hits(
                merged,
                top_k=top_k,
                questions=q_list,
                exact_phrase=exact_phrase,
                speaker=speaker,
                kb="primary",
                edition=edition,
                source_tiers=tiers, drafts_excluded=stats.get("drafts_excluded", False),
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

    def _local_for_read(kb, project=None):
        # General theory queries must not select an arbitrary fieldwork project.
        # Explicitly project-bound batches keep their original scope and cursors.
        if kb == "theory" and not project:
            from paper_rag.research.catalog import Scope
            from paper_rag.research.tools import Local

            return Local(Scope(get_engine(), None, None, "", theory_only=True), write=False)
        return _project_local(project)

    def _read_target(kb, project, relative_path, doc_id, edition, revision, review_version=None):
        """Resolve once and keep the checked scope until the response is ready."""
        from paper_rag.research.catalog import CHANGED, MISSING, numbered_source

        if kb not in ("primary", "theory") or edition not in ("auto", "original", "confirmed"):
            raise InputProblem("请核对知识库和稿本。")
        if edition == "confirmed" and kb != "primary":
            raise InputProblem("理论文献库没有校对稿版本，请选择原件。")
        if review_version:
            if kb != "primary" or edition == "original":
                raise InputProblem("确认稿版本与请求稿本不符。请重新检索。")
            edition = "confirmed"
        if relative_path:
            if doc_id is not None:
                raise InputProblem("请使用相对路径和版本，勿同时指定数字编号。")
            if kb == "primary" and not (project or "").strip():
                raise InputProblem("按路径读取一手材料时请指定项目。")
        elif type(doc_id) is not int or not 0 < doc_id < 2**63:
            raise InputProblem("资料编号无效。请提供有效的 doc_id 或 relative_path。")
        elif kb == "primary" and project is not None and not project.strip():
            raise InputProblem(MISSING)

        try:
            inferred = None
            if kb == "primary" and doc_id is not None and project is None:
                # There is no default project for a numeric reference. Recheck
                # this identity inside the chosen scope, including any collision.
                (project, inferred), _ = numbered_source(
                    get_engine().primary_store, get_review_bundle()[1], doc_id, edition
                )
            cat = _local_for_read(kb, project if kb == "primary" else None).s.catalog(kb)
            cat.s.ensure()
            info = cat.resolve(relative_path, doc_id=doc_id, edition=edition, revision=revision)
            if inferred is not None and inferred != info["relative_path"]:
                raise InputProblem(CHANGED)
        except InputProblem as exc:
            if doc_id is not None and edition == "confirmed" and str(exc) in (MISSING, CHANGED):
                raise InputProblem("没有找到对应的确认校对稿，可能已撤回或原件已变更。请重新检索。") from None
            raise
        if review_version is not None and info["review_version"] != review_version:
            raise InputProblem("所指定的校对稿版本（review_version）已过期或已撤回，请重新检索。")
        return cat, info

    def _check_read(cat, info, row):
        if row and (row["project"], row["relative_path"], row["doc_id"]) != (
            cat.project, info["relative_path"], info["doc_id"]
        ):
            raise InputProblem("资料已变化，请重新检索并核对出处。")
        cat.validate()
        cat.s.ensure()

    def _read_position(cat, info):
        project = f" | project={cat.project}" if cat.project else ""
        notice = f"\n- {info['source_notice']}" if info.get("source_notice") else ""
        return (f"- edition={info['edition']}{project} | revision={info['revision']} "
                f"| layout={cat.layout(info)}{notice}")

    def _next_read(cat, info, next_chunk, limit):
        project = f"project={cat.project!r}, " if cat.project else ""
        reviewed = f"review_version={info['review_version']!r}, " if info["review_version"] else ""
        return (
            f"提示：文档尚未读完，可继续调用 `read_document_excerpt(kb={cat.kb!r}, "
            f"{project}doc_id={info['doc_id']}, start_chunk={next_chunk}, limit={limit}, "
            f"edition={info['edition']!r}, {reviewed}revision={info['revision']!r}, "
            f"layout={cat.layout(info)!r})`。"
        )

    def _read_json(cat, info, revision, layout, cursor, max_bytes, **params):
        from paper_rag.research import reading

        # The general connection permits an initial lookup by path. Continuations
        # must carry the returned revision even if the client only kept the cursor.
        if cursor is not None and not revision:
            raise InputProblem("续读请携带 source 中的 revision 和 layout。")
        data = reading.read(
            cat, info, layout=layout, cursor=cursor, max_bytes=max_bytes,
            reserve_receipt=False, **params
        )
        cat.validate()
        cat.s.ensure()
        return reading.pack(data)

    @mcp.tool(annotations=read_only)
    def get_chunk_context(
        kb: Literal["theory", "primary"],
        chunk_index: int,
        doc_id: StrictInt | None = None,
        project: str | None = None,
        relative_path: str | None = None,
        window: int = 2,
        edition: Literal["auto", "original", "confirmed"] = "auto",
        review_version: str | None = None,
        revision: str | None = None,
        layout: str | None = None,
        max_bytes: int | None = None,
        cursor: str | None = None,
    ) -> str:
        """展开某个检索命中片段的前后相邻切片，还原完整语境，防止引用断章取义。

        按 relative_path 和 project 定位，或传 doc_id。仅用数字编号时沿用文本输出。auto 按同一来源优先读有效确认稿，同号异件请指定稿本或路径。
        传 max_bytes 返回 JSON，优先交付焦点。沿用 revision、layout 与原参数传 cursor=next_cursor 续读。
        """
        structured = relative_path or any(x is not None for x in (revision, layout, max_bytes, cursor))
        error = _json_error if structured else str
        if chunk_index < 0:
            return error("片段编号不能为负数。请从第 0 段开始。")
        if window < 0 or window > 10:
            return error("前后各读几段（window）请填写 0 到 10 之间的整数。")
        if edition not in {"auto", "original", "confirmed"}:
            return error("读取版本（edition）仅支持 auto（优先确认稿）、original（原始资料）或 confirmed（确认校对稿）。")
        if edition == "confirmed" and kb != "primary":
            return error("理论文献库没有校对稿版本，请使用默认原件读取（edition='original'）。")
        try:
            cat, info = _read_target(
                kb, project, relative_path, doc_id, edition, revision, review_version)
            if structured:
                return _read_json(
                    cat, info, revision, layout, cursor,
                    12000 if max_bytes is None else max_bytes, chunk_index=chunk_index, window=window,
                )
        except Exception as exc:
            return error(explain(exc, "file"))
        doc_id = info["doc_id"]
        try:
            if info["edition"] == "confirmed":
                ctx = cat.s.index.store.get_chunk_context(doc_id=doc_id, chunk_index=chunk_index, window=window)
                if ctx is None:
                    return "没有找到对应的确认校对稿。请重新检索。"
                pub = cat.s.core.published(cat.project, info["relative_path"])
                if not pub or pub["version"] != info["review_version"]:
                    return "该校对稿已撤回或原件已变更，请重新检索核对最新版本。"
                _check_read(cat, info, ctx)
                total_chunks = int(ctx["total_chunks"])
                if total_chunks == 0:
                    return "这份校对稿还没有可检索的正文，请在工作台重新核对。"
                if chunk_index >= total_chunks:
                    return f"选择的片段超出文档范围，请改选第 0 至 {total_chunks - 1} 段。"
                seg_map = {seg["id"]: seg for seg in pub["segments"]}
                lines = [
                    f"# 上下文展开（忠实校对稿）：{ctx['title']} (`{ctx['relative_path']}`)",
                    f"- 知识库: `primary` | 版本: 忠实校对稿 | review_version=`{pub['version']}` | doc_id={ctx['doc_id']} | 总切片数={total_chunks} | 焦点切片=#{ctx['target_chunk_index']}",
                    _read_position(cat, info),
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

            ctx = cat.raw.get_chunk_context(doc_id=doc_id, chunk_index=chunk_index, window=window)
            _check_read(cat, info, ctx)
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
            _read_position(cat, info),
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
        doc_id: StrictInt | None = None,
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
        max_chars: StrictInt | None = None,
        layout: str | None = None,
        max_bytes: int | None = None,
        cursor: str | None = None,
        ranges: ReadingRanges | None = None,
        table_request: dict | None = None,
        fold_watermarks: bool = False,
    ) -> str:
        """按顺序、物理页或章节读取。查 PDF 表格带 revision、layout、page_start/page_end（最多八页），
        table_request={"query":"行列词，可留空"}。从 cells 选格后以 {"op":"sum","ids":["首格","次格"]} 复算，另有 difference、change、compare。
        单页 PDF 请传相同的 page_start 和 page_end。max_chars 限制本次正文字符数，如 2200。
        max_bytes 限制整包 JSON 字节（1024 至 60000）。同时传入时先到的限制生效。
        单页只传 max_chars 时整包最多 60000 字节。均不传沿用 10000 字节。
        单页若 status 为 partial，查看 truncated_by、delivered_chars 和 next_cursor。
        多页、章节和批量精读请用 max_bytes。仅用数字编号时沿用文本输出。auto 按同一来源优先读有效确认稿，同号异件请指定稿本或路径。
        单段携带 revision 和 layout，先传 cursor=next_cursor 续取本页，再按 next_start_chunk 读下一段。
        局部待核见 unresolved_pages。用 table_request={"coverage":true} 单独按游标查阅 unresolved_regions。
        多段只传 kb、project、max_bytes 和 ranges（最多 8 项）。各项含 relative_path、实际 edition、
        revision、layout 及 chunk_index/window、start_chunk/limit 或 PDF 的 page_start/page_end。
        按 range_index 取 parts。missing 为未能交付数，remaining 为待续读数。
        可改用每项的 section_filter 指定完整章名，同名时加目录的 section_index，start_chunk 按章内起算。章节出处见对应 ranges 项的 source。
        只重传未完成项，把每项 next_cursor 填入该项 cursor。章内读完此批再去掉 cursor，按 next_start_chunk 续读。
        PDF 按页或章节精读可选 fold_watermarks=true，多段按页时填入各项。折叠页以 segments 代替 text，
        每项为 [原页字符起点,连续原文]。保留使用声明，不能跨段拼引。续读沿用相同模式，核引可关闭折叠重读原页。"""
        structured = fold_watermarks or relative_path or any(x is not None for x in (
            revision, layout, max_bytes, cursor, page_start, page_end, section_filter, ranges, table_request
        ))
        error = _json_error if structured else str
        if start_chunk < 0:
            return error("起始片段编号不能为负数。请从第 0 段开始。")
        if limit < 1 or limit > 30:
            return error("每次读取的段数（limit）请填写 1 到 30 之间的整数。")
        if edition not in {"auto", "original", "confirmed"}:
            return error("读取版本（edition）仅支持 auto（优先确认稿）、original（原始资料）或 confirmed（确认校对稿）。")
        if edition == "confirmed" and kb != "primary":
            return error("理论文献库没有校对稿版本，请使用默认原件读取（edition='original'）。")
        try:
            opts = dict(start_chunk=start_chunk, limit=limit, page_start=page_start,
                        page_end=page_end, section_filter=section_filter)
            if fold_watermarks:
                opts["fold_watermarks"] = True
            requested_chars = max_chars
            max_chars = 10000 if max_chars is None else max_chars
            budget = max(2048, min(int(max_chars), 60000)) if max_bytes is None else max_bytes
            if table_request is not None and (ranges is not None or not revision or not layout):
                return error("请单独查表，携带来源中的 revision 和 layout。")
            if ranges is not None:
                from paper_rag.research import reading

                if kb == "primary" and not (project or "").strip():
                    raise InputProblem("批量读取一手材料时请指定项目。")
                local = _local_for_read(kb, project)
                data = local("read_document_excerpt", dict(
                    kb=kb, project=local.s.project, ranges=ranges, max_bytes=budget,
                    doc_id=doc_id, relative_path=relative_path, edition=edition,
                    review_version=review_version, revision=revision, layout=layout, cursor=cursor,
                    **opts,
                ))
                return reading.pack(data)
            cat, info = _read_target(
                kb, project, relative_path, doc_id, edition, revision, review_version)
            if structured:
                if (page_start is not None and page_start == page_end and table_request is None
                        and info["relative_path"].lower().endswith(".pdf") and requested_chars is not None):
                    if type(requested_chars) is not int or requested_chars < 1:
                        return error("单页正文上限 max_chars 请填写正整数。")
                    opts["max_chars"] = requested_chars
                    if max_bytes is None:
                        budget = 60000
                return _read_json(
                    cat, info, revision, layout, cursor,
                    budget, table_request=table_request, **opts,
                )
        except Exception as exc:
            return error(explain(exc, "file"))

        doc_id = info["doc_id"]
        try:
            if info["edition"] == "confirmed":
                data = cat.s.index.store.read_document_excerpt(
                    doc_id=doc_id, start_chunk=start_chunk, limit=limit
                )
                _check_read(cat, info, data)
                if data is None:
                    return "没有找到对应的确认校对稿。请重新检索。"
                total_chunks = int(data["total_chunks"])
                if total_chunks == 0:
                    return "这份校对稿还没有可检索的正文，请在工作台重新核对。"
                if start_chunk >= total_chunks:
                    return f"选择的片段超出文档范围，请改选第 0 至 {total_chunks - 1} 段。"
                lines = [
                    f"# 文档顺序阅读（忠实校对稿）：{data['title']} (`{data['relative_path']}`)",
                    f"- 知识库: `primary` | 版本: 忠实校对稿 | review_version=`{info['review_version']}` | doc_id={data['doc_id']} | 当前切片: {data['start_chunk']}..{data['start_chunk'] + data['returned_chunks'] - 1} / 共 {total_chunks} 片",
                    _read_position(cat, info),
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
                    lines.append(_next_read(cat, info, next_ch, limit))
                return "\n".join(lines)

            data = cat.raw.read_document_excerpt(
                doc_id=doc_id, start_chunk=start_chunk, limit=limit
            )
            _check_read(cat, info, data)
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
            _read_position(cat, info),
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
            lines.append(_next_read(cat, info, next_ch, limit))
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
            from paper_rag.research.reading import empty_theory_hint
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
                    venue = _sanitize_venue_note(ann.get("note", ""), ann.get("confirmed_bibliography"))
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
                    **(empty_theory_hint(eng, topic, keyword) if not total_count else {}),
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
                why = source_roles.current(eng.studio_store, *key)
                if why:
                    d.update(source_tier="working_draft",draft_basis=why,source_notice=source_roles.LABELS[why])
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
            from paper_rag.research.reading import empty_primary_hint
            return json.dumps(
                {
                    **(empty_primary_hint(eng, project, sub_kb, keyword) if not total_count else {}),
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
    def list_kb_overview(
        project: str | None = None,
        detail: Literal["auto", "brief", "folders", "files", "issues", "sources"] = "auto",
        kb: Literal["theory", "primary"] | None = None,
        topic: str | None = None,
        sub_kb: str | None = None,
        max_bytes: int = 8192,
        cursor: str | None = None,
        relative_path: str | None = None,
    ) -> str:
        """双库全景。auto 保留原格式，传 project 只扫描该项目与理论库。
        brief 先看来源类型、可搜和待核数量。folders/files/issues 按 kb 展开子库、文件或异常。
        理论库用 topic，一手明细须指定 project，可用 sub_kb。明细按 max_bytes 传 cursor=next_cursor 续页。
        文件和同源组不等同于访谈人数或独立佐证。概览只看索引状态，不代替逐字查全和原页核验。
        sources 按来源分组。指定 relative_path 可核对原件、配套识别稿及各自缺页，missing_ranges 的 member 为从 0 起的成员编号。"""
        try:
            if detail == "auto":
                if (
                    any(x is not None for x in (kb, topic, sub_kb, cursor, relative_path))
                    or max_bytes != 8192
                ):
                    raise InputProblem(
                        "请用 detail=brief 查看限定范围的概览，或用 folders、files、issues 展开。"
                    )
                return json.dumps(
                    get_engine().get_studio_overview(project=project), ensure_ascii=False, indent=2
                )
            from paper_rag.research import overview, reading
            from paper_rag.research.catalog import theory_catalog

            kb = overview.validate(detail, kb, topic, sub_kb, max_bytes, cursor, relative_path)
            if project is not None and not project.strip():
                raise InputProblem("请明确指定一手资料项目 project。")
            if kb == "primary" and not project and (detail != "brief" or sub_kb is not None):
                raise InputProblem("展开一手资料明细请明确指定项目 project。")
            eng = get_engine()
            if project:
                local = _project_local(project)
                return reading.pack(
                    local(
                        "list_kb_overview",
                        dict(
                            project=local.s.project,
                            detail=detail,
                            kb=kb,
                            topic=topic,
                            sub_kb=sub_kb,
                            max_bytes=max_bytes,
                            cursor=cursor,
                            relative_path=relative_path,
                        ),
                    )
                )

            def catalogs():
                if kb != "primary":
                    yield theory_catalog(eng)
                if kb != "theory":
                    for name in eng.config.resolve_primary_projects():
                        yield _project_local(name).s.catalog("primary")

            return reading.pack(
                overview.overview(
                    catalogs(),
                    project=None,
                    detail=detail,
                    kb=kb,
                    topic=topic,
                    sub_kb=sub_kb,
                    max_bytes=max_bytes,
                    cursor=cursor,
                    relative_path=relative_path,
                )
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
        background: StrictBool | Literal["auto"] = False,
        request_id: str | None = None,
        retry_task_id: str | None = None,
    ) -> str:
        """同步本机索引，保留原件。大库或慢目录建议 background="auto"，必须另传唯一 request_id（4–64 位英文、数字、横线或下划线）。
        auto 先登记再由后台扫描。background=true 保留原后台模式。
        立即返回 task_id，使用 kb_status(task_id=...) 续查。未收到回复时先按 request_id 查询，
        不要换编号重复提交。失败或中断后仅传 retry_task_id、background 和新的 request_id。
        默认等待完成，保留旧版分库报告。强制重建会重新计算索引，普通更新无需开启。
        """
        from paper_rag import sync_jobs
        try:
            data = sync_jobs.submit(
                get_engine(), kb=kb, project=project, force_reindex=force_reindex,
                background=background, request_id=request_id, retry_task_id=retry_task_id, source="mcp",
            )
            return json.dumps(data, ensure_ascii=False, indent=2)
        except Exception as exc:
            return _json_error(explain(exc, "sync"))

    @mcp.tool(annotations=read_only)
    def kb_status(task_id: str | None = None, request_id: str | None = None,
                  connection_only: StrictBool = False) -> str:
        """查看本机版本、双库状态及最近同步。传 task_id 或 request_id 中的一项查看进度、失败项及结果。
        task.meta.searchable_count 为本次已可检索的资料数，remaining_count 未知时为 null。
        重试任务仅统计本次处理范围。未传编号时返回运行中任务和最近五项记录。
        连接超时不等于同步失败。stage=interrupted 表示执行进程已中断，retryable 表示可重试。
        仅检查助手连接时单独传 connection_only=true，只返回服务范围、版本、权限模式、工具标识和本机安装比对码，不打开资料库或查询任务。
        """
        from paper_rag import sync_jobs
        if connection_only:
            if task_id is not None or request_id is not None:
                return _json_error("检查连接时请去掉任务和请求编号。")
            from paper_rag.mcp_check import identity
            return json.dumps(identity(mcp, "general", "read" if retrieval_only else "full"))
        try:
            engine = get_engine()
            if task_id is not None or request_id is not None:
                data = sync_jobs.query(engine, task_id=task_id, request_id=request_id)
            else:
                data = dict(engine.status(), version=__version__, sync_tasks=sync_jobs.recent(engine, limit=5))
            return json.dumps(data, ensure_ascii=False, indent=2)
        except Exception as exc:
            return _json_error(explain(exc, "file"))

    @mcp.tool(annotations=read_only)
    def get_document_outline(
        kb: Literal["theory", "primary"],
        relative_path: str | None = None,
        project: str | None = None,
        edition: Literal["auto", "original", "confirmed"] = "auto",
        doc_id: StrictInt | None = None,
        revision: str | None = None,
        max_bytes: int = 8192,
        cursor: str | None = None,
        documents: OutlineDocuments | None = None,
    ) -> str:
        """获取文献或一手资料的结构化目录（书签/章节、页码范围、估计字数与版本状态），避免盲翻长文。
        批量查目录仅传 kb、project、max_bytes、documents（最多 8 个相对路径或带 relative_path 的对象）。
        每篇按 index 对应输入，保留返回的 document，续读只传未完项并附各自 cursor。同名章节带 section_index 精读。"""
        try:
            from paper_rag.research import reading

            if documents is not None:
                if kb == "primary" and not (project or "").strip():
                    raise InputProblem("批量查看一手资料目录请指定项目。")
                local = _local_for_read(kb, project)
                return reading.pack(
                    local(
                        "get_document_outline",
                        dict(
                            kb=kb,
                            project=local.s.project,
                            documents=documents,
                            max_bytes=max_bytes,
                            relative_path=relative_path,
                            edition=edition,
                            doc_id=doc_id,
                            revision=revision,
                            cursor=cursor,
                        ),
                    )
                )
            cat, info = _read_target(kb, project, relative_path, doc_id, edition, revision)
            data = reading.outline(cat, info, max_bytes=max_bytes, cursor=cursor)
            cat.validate()
            cat.s.ensure()
            return reading.pack(data)
        except Exception as exc:
            return _json_error(explain(exc, "file"))

    @mcp.tool(annotations=read_only)
    def verify_quotes(
        quotes: Quotes,
        kb: Literal["theory", "primary"] = "primary",
        project: str | None = None,
        edition: Literal["auto", "original", "confirmed"] = "auto",
        include_unpublished_review: bool = False,
        max_bytes: int = 8192,
        cursor: str | None = None,
        include_context: StrictBool = False,
    ) -> str:
        """每批最多 50 条逐字核验。传 project 和 quotes=[{"quote":"会上没有通过。","relative_path":"访谈甲.txt","speaker_hint":"说话人 2"}]。
        理论文献传 kb="theory"。字符串只找候选。多处同文时回看语境，保留来源、稿本和 revision，将所选 choices 整项作为 selection 重验。
        发言人错位、近似、草稿和缺失来源均不通过。text_match 表示有同文，核引看 verified 和 evidence_status。
        作者成果即使 exact_match 也只供对照，verified=false。original_only 须回听。核引不证明事实成立。
        可用 include_context=true 查看同版原句附近文字、位置和可用时码。跨段或跨人线索分开列出，不能拼成原话。
        context_omitted 表示语境未装下，可提高 max_bytes 单独复核。context 不改变核验结论。"""
        try:
            from paper_rag.research import reading

            if kb == "primary" and not (project or "").strip():
                return _json_error("核验一手资料原话时请传入 project 项目名。")
            loc = _local_for_read(kb, project if kb == "primary" else None)
            data = loc(
                "verify_quotes",
                dict(
                    include_context=include_context,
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
        include_abstracts: StrictBool = False,
        include_ai_summary: StrictBool = False,
    ) -> str:
        """按主题或相对路径读取理论题录。期刊 PDF 同步后可查刊名、完整署名、正式年、卷期和 DOI 候选。
        若无缓存，可用 probe_pdf_pages=true 临时读取原页，不写回。看 provenance 与 conflicts 核对来源。
        online_date、received_date 分别为首发和收稿日期。suggested_page_range 为边码推算，+ 表示续页，
        不能当作正式刊页。journal_page_range 也须核对来源。缺失不代表不适用。自由备注不作刊名。
        delivered_count 是本次返回篇数。先用原 offset 和 next_cursor 续完本批，再用 next_offset 切换批次。
        include_abstracts=true 每批最多 8 篇，查原刊前 6 个文件页。abstracts、keywords 按来源和选区返回。
        OCR/OXR 识别稿的 offset 按解码后统一为 LF 的文字从零计，line 从一计，请对照原图。
        只有 origin=publication 可回到原刊核对，核引可用 text、page 和 selection。书目卡、识别文字和 AI 内容不能当原刊摘要。
        研究者选用并传 include_ai_summary=true 才附已有 AI 摘要，不调用模型。沿用参数先读完 next_cursor 再换 next_offset。"""
        try:
            from paper_rag.research import reading

            loc = _local_for_read("theory")
            data = loc(
                "get_bibliography",
                dict(
                    relative_paths=relative_paths,
                    topic=topic,
                    include_abstracts=include_abstracts,
                    include_ai_summary=include_ai_summary,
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
        view: Literal["entries", "evidence", "detail", "reading"] = "entries",
        entry_id: str | None = None,
    ) -> str:
        """读取研究本进度、候选与决定。遇 detail_required 时传 notebook_id、view=detail 和 entry_id 查看完整内容。
        不带 entry_id 时可读研究本信息。按 next_cursor 续页。view=evidence 分页查看项目摘录及用途。
        view=reading 按授权查阅读位置，entry_id 可填 delivery_id，省略时查最近一次。通用连接需带 notebook_id。只列坐标，不能证明已核实。"""
        try:
            from paper_rag.research import reading

            if not (project or "").strip():
                return _json_error("请先指定论文研究所属的一手资料项目。")
            loc = _project_local(project)
            data = loc(
                "get_research_brief",
                dict(
                    project=loc.s.project,
                    notebook_id=notebook_id,
                    include_rejected=include_rejected,
                    view=view,
                    entry_id=entry_id,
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
        section: Literal["all", "changes", "quotes", "affected", "bindings", "revision", "argument"] = "all",
        cursor: str | None = None,
        max_bytes: int = 12000,
        focus: str = "",
        aliases: list[str] | None = None,
        quote_view: QuoteView = "auto",
    ) -> str:
        """只读核对本地 DOCX 或 Markdown 稿件：位置级脚注、顺序引注、改稿差异与引语核验（先查研究本，未登记者自动直查双库）。
        quote_view 可选 priority（疑似原话优先）、likely（疑似引语按稿序）、all（全部引号）。默认综合报告用 priority，section="quotes" 用 all。
            短概念和专名可在 all 查看。短答、否定、数值及带出处的候选需核实语境，排序本身不代表已核实。
        focus 指定对照稿（单稿时为当前稿）的核心原句，aliases 传关联词组，如 ["别称=全称"]。section="argument" 查跨段线索。section="revision" 分页核对论点及证据边界变化，改判由作者决定。"""
        try:
            from paper_rag.research import reading

            if not (project or "").strip():
                return _json_error("请先指定论文研究所属的一手资料项目。")
            loc = _project_local(project)
            data = loc(
                "audit_manuscript_citations",
                dict(
                    project=loc.s.project,
                    file_path=file_path,
                    baseline_file_path=baseline_file_path,
                    focus=focus,
                    aliases=aliases,
                    notebook_id=notebook_id,
                    work=work,
                    include_unpublished_review=include_unpublished_review,
                    mask=mask,
                    section=section,
                    quote_view=quote_view,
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
        kind: Literal["fact", "claim", "counter", "entity_rule", "mapping", "checkpoint", "paraphrase", "batch"],
        data: dict,
        request_id: str,
        notebook_id: str | None = None,
        notebook_title: str = "",
        question: str = "",
        works: list[str] | None = None,
        supersedes: str | None = None,
    ) -> str:
        """提交候选，不能批准。data 需 title、statement。paraphrase 可附 excerpt、work、paragraph、note_id。
            evidence=[{id,role}] 复用当前项目已授权摘录，或用 references 逐条提供核验后的 quote、kb、relative_path、edition、revision、proof 和定位条件。
            role 为支持、反例、限定、背景、待核或可并存。核引返回多个位置时请沿用核对过的 selection。
            sources 只供简报定位，不能作为提交字段。checkpoint 可用 title、statement、stage、scope_limit、next_step 交接。
            batch 使用 data.entries=[{key,kind,data}]，每批最多20条。重试沿用原 request_id 和每项 key，仅补失败项。"""
        try:
            from paper_rag.research import reading

            if not (project or "").strip():
                return _json_error("请先指定论文研究所属的一手资料项目。")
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
