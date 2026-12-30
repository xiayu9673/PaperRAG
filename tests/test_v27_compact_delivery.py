"""Check evidence actually delivered by the registered MCP tools, using disposable libraries."""
from __future__ import annotations

import json
import re
from contextlib import closing, contextmanager
from dataclasses import replace

import pytest

from paper_rag import mcp_server
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine


# Before the fix both general searches returned 450 source characters plus a hint
# inside the quotation. Locked searches lost the correction for [first, final].
FIRST = "七月首报32吨。"
FINAL = "终审更正：撤销首报，改为28 吨。"
LEDGER = FIRST + "材料备核。" * 99 + "本页存。" + FINAL
CAVEAT = "经核对，复秤结果仅含净重，不包括外包装。"
MIDDLE = "备查。" * 65 + CAVEAT + "材料备核。" * 64
CROSS = FIRST + "材料备核。" * 108 + "止。"
PIN = ("kb", "relative_path", "edition", "revision", "layout", "chunk_index")


@contextmanager
def _isolated(root):
    cfg = _write_test_config(root)
    # Keep the 524-character example intact. Place the next correction exactly
    # across a chunk boundary without any overlap in the second test document.
    config = re.sub(r"chunk_size = \d+", "chunk_size = 550", cfg.read_text("utf8"))
    cfg.write_text(config.replace("chunk_overlap = 40", "chunk_overlap = 0"), "utf8")
    with pytest.MonkeyPatch.context() as patch, closing(make_engine(cfg)) as engine:
        patch.setenv("PAPER_RAG_CONFIG", str(cfg))
        patch.setenv("PAPER_RAG_MCP_READ_ONLY", "1")
        patch.delenv("PAPER_RAG_LOCKED_PROJECT", raising=False)
        patch.setattr(mcp_server, "_engine", engine)
        patch.setattr(mcp_server, "_review_bundle", None)
        try:
            yield engine
        finally:
            if mcp_server._review_bundle:
                mcp_server._review_bundle[2].close()


def _tools(project):
    return {t.name: t.fn for t in mcp_server.create_server(project)._tool_manager.list_tools()}


@pytest.fixture(scope="module")
def registry(tmp_path_factory):
    with _isolated(tmp_path_factory.mktemp("delivery")) as engine:
        primary = engine.config.primary_dir / "Alpha"
        other = engine.config.primary_dir / "Beta"
        primary.mkdir()
        other.mkdir()
        (other / "ledger.txt").write_bytes(LEDGER.encode())
        for folder in (primary, engine.config.theory_dir):
            for filename, text in (("ledger", LEDGER), ("copy", LEDGER),
                                   ("middle", MIDDLE), ("cross", CROSS + FINAL)):
                (folder / f"{filename}.txt").write_bytes(text.encode())
        assert not engine.sync_primary().errors and not engine.sync_theory().errors
        yield {p: _tools(p) for p in (None, "Alpha")}


@pytest.fixture(params=[None, "Alpha"], ids=["general", "locked"])
def project(request):
    return request.param


@pytest.fixture(params=["primary", "theory"])
def kb(request):
    return request.param


def _search(tools, project, kb, *, budget=60000, **params):
    # Exercise the original short excerpt contract independently of auto.
    opts = dict(mode="keyword", rerank=False, top_k=1, doc_filter="ledger.txt", detail="compact")
    if kb == "primary":
        opts["project"] = "Alpha"
    opts["max_bytes" if project else "max_chars"] = budget
    raw = tools[f"search_{kb}"](**(opts | params))
    assert (len(raw.encode()) if project else len(raw)) <= budget
    return raw


def _quotation(raw):
    # Inspect only source blocks. A match in metadata or in the query is not evidence.
    text, = re.findall(r"^```text\n(.*?)\n```$", raw, re.M | re.S)
    return text


def _excerpt(raw, project, original, visible, hidden=()):
    """Extract a continuation exactly as a client can, without looking up a fresh version."""
    if project:
        data = json.loads(raw)
        assert "get_chunk_context" in data["next_action"]
        hit, = data["hits"]
        assert hit["truncated"] and hit["offset"] == hit["omitted_before"]
        assert hit["visible_questions"] == list(visible)
        assert hit["omitted_questions"] == list(hidden)
        before, after = hit["omitted_before"], hit["omitted_after"]
        text = hit["text"]
        args = {k: hit[k] for k in PIN}
    else:
        text = _quotation(raw)
        before, after = map(int, re.search(r"前略 (\d+) 字，后略 (\d+) 字", raw).groups())
        for label, expected in (("问法可见", visible), ("另有未展示匹配", hidden)):
            ids = re.findall(label + r"=([0-9、]+)", raw)
            assert ids == (["、".join(map(str, expected))] if expected else [])
        if not visible:
            if hidden:
                assert "本节选未完整展示问法" in raw and "未定位完整问法" not in raw
            else:
                assert "未定位完整问法" in raw
        line, = re.findall(r"^- 续读 get_chunk_context: (.+)$", raw, re.M)
        args = json.loads(line)
        if args["kb"] == "primary":
            assert args["project"] == "Alpha"
    assert before + after > 0 and 0 < len(text) <= (380 if project else 450)
    assert text == original[before:len(original) - after]
    assert args["revision"] and args["layout"]
    return text, args


def _read(tools, args, budget=8192):
    raw = tools["get_chunk_context"](**dict(args, max_bytes=budget))
    assert len(raw.encode()) <= budget
    data = json.loads(raw)
    assert data.get("layout_checked") and not data["missing"], data
    assert data["source"] == {k: args[k] for k in PIN if k != "chunk_index"}
    return data


@pytest.mark.parametrize("questions,visible,hidden", [
    (["终审更正"], [1], []),
    (["七月首报", "终审更正"], [2], [1]),
    (["终审更正", "七月首报"], [1], [2]),
    (["首报"], [1], [1]),  # One occurrence visible and another outside the excerpt.
])
def test_tail_correction_and_full_text(registry, project, kb, questions, visible, hidden):
    assert len(LEDGER) == 524 and LEDGER.index(FINAL) == 507
    tools = registry[project]
    opts = dict(query=questions[0]) if len(questions) == 1 else dict(queries=questions)
    raw = _search(tools, project, kb, **opts)
    text, args = _excerpt(raw, project, LEDGER, visible, hidden)
    assert FINAL in text and FIRST not in text
    assert args["kb"] == kb and args["relative_path"] == "ledger.txt"
    assert args["edition"] == "original" and args["chunk_index"] == 0

    full = _search(tools, project, kb, detail="full", **opts)
    if project:
        hit, = json.loads(full)["hits"]
        assert not hit["truncated"] and hit["offset"] == 0 and hit["text"] == LEDGER
        assert all(hit[k] == args[k] for k in PIN)
    else:
        assert _quotation(full) == LEDGER and "片段节选" not in full

    # Catch stale or unusable continuation instructions, including omitted middle text.
    read = _read(tools, args)
    part, = read["parts"]
    assert read["status"] == "complete" and part["focus"] and part["text"] == LEDGER


def test_exact_phrase_wins_and_middle_qualifiers_survive(registry, project, kb):
    tools = registry[project]
    raw = _search(tools, project, kb, query="终审更正", exact_phrase="七月首报")
    text, _ = _excerpt(raw, project, LEDGER, [], [1])
    assert text.startswith(FIRST)
    raw = _search(tools, project, kb, query="复秤结果", doc_filter="middle.txt")
    text, _ = _excerpt(raw, project, MIDDLE, [1])
    assert CAVEAT in text


def test_match_longer_than_the_excerpt_is_not_marked_visible(registry, project, kb):
    tools = registry[project]
    raw = _search(tools, project, kb, query=LEDGER, exact_phrase=LEDGER)
    text, args = _excerpt(raw, project, LEDGER, [], [1])
    assert text != LEDGER and _read(tools, args)["parts"][0]["text"] == LEDGER


def test_fixed_semantic_candidate_does_not_invent_a_literal_match(registry, project, kb, monkeypatch):
    engine = mcp_server.get_engine()
    name = f"search_{kb}"
    scope = dict(project="Alpha") if kb == "primary" else {}
    candidate, = getattr(engine, name)(
        query="终审更正", doc_filter="ledger.txt", mode="keyword", rerank=False, **scope)
    assert candidate.content == LEDGER
    monkeypatch.setattr(engine, name, lambda *a, **kw: [replace(candidate)])
    raw = _search(registry[project], project, kb, mode="semantic", query="运输统计结论")
    text, _ = _excerpt(raw, project, LEDGER, [])
    assert "运输统计结论" not in text


def test_narrow_budget_counts_whole_entries_separately(registry, project, kb):
    tools = registry[project]
    opts = dict(query="终审更正", doc_filter=None, exact_phrase="终审更正", top_k=2,
                exclude_doc_filter="cross", group_by_source=True)
    budget = 2500 if project else 1500
    raw = _search(tools, project, kb, budget=budget, **opts)
    text, args = _excerpt(raw, project, LEDGER, [1])
    assert FINAL in text
    if project:
        data = json.loads(raw)
        assert data["selected_count"] == 2 and data["delivered_count"] == data["omitted_count"] == 1
        assert data["next_cursor"]
        more = _search(tools, project, kb, budget=budget, cursor=data["next_cursor"], **opts)
        second, other = _excerpt(more, project, LEDGER, [1])
        assert FINAL in second and {args["relative_path"], other["relative_path"]} == {"ledger.txt", "copy.txt"}
        assert not json.loads(more)["next_cursor"]
        small = json.loads(_search(tools, project, kb, budget=1024, **opts))
        assert small["ok"] is False and "max_bytes" in small["error"] and "hits" not in small
    else:
        assert "入选 2 条，本次交付 1 条，预算省略 1 条" in raw.splitlines()[0]


def test_next_chunk_correction_only_appears_on_bound_reread(registry, project, kb):
    tools = registry[project]
    raw = _search(tools, project, kb, query="七月首报", exact_phrase="七月首报", doc_filter="cross.txt")
    text, args = _excerpt(raw, project, CROSS, [1])
    assert FIRST in text and FINAL not in raw and args["chunk_index"] == 0
    seen, chunks = set(), {0: "", 1: ""}
    while True:
        page = _read(tools, args, budget=1500)
        for part in page["parts"]:
            i = part["chunk_index"]
            assert part["focus"] == (i == 0) and part["offset"] == len(chunks[i])
            chunks[i] += part["text"]
        cursor = page["next_cursor"]
        if not cursor:
            break
        assert page["status"] == "partial" and cursor not in seen and len(seen) < 10
        seen.add(cursor)
        args["cursor"] = cursor
    assert seen and page["status"] == "complete" and chunks == {0: CROSS, 1: FINAL}


def _denied(tools, args):
    raw = tools["get_chunk_context"](**args)
    data = json.loads(raw)
    assert data["ok"] is False and "parts" not in data
    assert FIRST not in raw and FINAL not in raw


def test_general_theory_continuation_without_primary_projects(tmp_path):
    with _isolated(tmp_path) as engine:
        assert not engine.config.resolve_primary_projects()
        (engine.config.theory_dir / "ledger.txt").write_bytes(LEDGER.encode())
        assert not engine.sync_theory().errors
        tools = _tools(None)
        raw = _search(tools, None, "theory", query="终审更正")
        _, args = _excerpt(raw, None, LEDGER, [1])
        assert _read(tools, args)["parts"][0]["text"] == LEDGER
        assert mcp_server._review_bundle is None


def test_revoked_project_cannot_continue_with_valid_revision(tmp_path):
    with _isolated(tmp_path) as engine:
        root = engine.config.primary_dir / "Alpha"
        root.mkdir()
        (root / "ledger.txt").write_bytes(LEDGER.encode())
        assert not engine.sync_primary().errors
        tools = _tools("Alpha")
        raw = _search(tools, "Alpha", "primary", query="终审更正")
        _, args = _excerpt(raw, "Alpha", LEDGER, [1])
        cursor = _read(tools, args, budget=1500)["next_cursor"]
        assert cursor
        # Expire the grant without changing the indexed copy or the file.
        db = engine.studio_store
        with db._lock, db._conn:
            db._invalidate_research("Alpha")
        _denied(tools, dict(args, cursor=cursor))
        _denied(tools, args)


def test_same_name_in_other_project_or_library_cannot_resume(registry, project):
    tools = registry[project]
    raw = _search(tools, project, "primary", query="终审更正")
    _, args = _excerpt(raw, project, LEDGER, [1])
    _denied(tools, dict(args, project="Beta"))
    _denied(tools, dict(args, kb="theory"))


def test_replacement_and_withdrawal_block_old_instructions(tmp_path, project):
    with _isolated(tmp_path) as engine:
        root = engine.config.primary_dir / "Alpha"
        root.mkdir()
        path = root / "ledger.txt"
        path.write_bytes(("说话人 1 00:01:00\n" + LEDGER).encode())
        assert not engine.sync_primary().errors
        core, index = mcp_server.get_review_bundle()
        scope = dict(project="Alpha", rel_path=path.name)
        scope["version"] = core.handle("open", scope)["version"]
        core.handle("confirm", scope)
        index.refresh("Alpha", path.name)
        tools = _tools(project)
        raw = _search(tools, project, "primary", query="终审更正")
        text, approved = _excerpt(raw, project, "说话人 1：" + LEDGER, [1])
        assert FINAL in text and approved["edition"] == "confirmed"
        assert FINAL in _read(tools, approved)["parts"][0]["text"]
        core.handle("unconfirm", scope)
        _denied(tools, approved)

        raw = _search(tools, project, "primary", query="终审更正", edition="original")
        _, args = _excerpt(raw, project, path.read_text("utf8"), [1])
        cursor = _read(tools, args, budget=1500)["next_cursor"]
        assert cursor
        path.write_bytes("同名文件已替换。".encode())
        assert not engine.sync_primary().errors
        _denied(tools, args)
        _denied(tools, dict(args, cursor=cursor))
