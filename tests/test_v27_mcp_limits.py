"""Count actual ranked results on both MCP connections using disposable indexes."""
from __future__ import annotations

import json
import re
from contextlib import closing

import pytest

from paper_rag import mcp_server
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine


@pytest.fixture(scope="module")
def registry(tmp_path_factory):
    cfg = _write_test_config(tmp_path_factory.mktemp("ranked-limits"))
    with closing(make_engine(cfg)) as engine, pytest.MonkeyPatch.context() as patch:
        patch.setenv("PAPER_RAG_MCP_READ_ONLY", "1")
        patch.delenv("PAPER_RAG_LOCKED_PROJECT", raising=False)
        patch.setattr(mcp_server, "_engine", engine)
        patch.setattr(mcp_server, "_review_bundle", None)
        for project in ("Alpha", "Beta"):
            folder = engine.config.primary_dir / project
            folder.mkdir()
            (folder / "twin.md").write_bytes(f"twinmarker {project}".encode())
        for folder in (engine.config.primary_dir / "Alpha", engine.config.theory_dir):
            # Each question returns 28 records, four shared. Only the union reaches 50.
            for i in range(52):
                tags = ("roster " if i < 28 else "") + ("ledger " if i >= 24 else "")
                body = f"SRC{i:02} studies {tags}" + "事后总结。" * 13
                (folder / f"d{i:02}.md").write_bytes(body.encode())
            # Two highest-ranked chunks from one file, followed by a weaker match.
            (folder / "dup.md").write_bytes(b"repeat " * 44)
            (folder / "extra.md").write_bytes(("repeat " + "事后总结。" * 30).encode())
        assert not engine.sync_primary().errors
        assert not engine.sync_theory().errors
        try:
            yield {
                project: {t.name: t.fn for t in mcp_server.create_server(project)._tool_manager.list_tools()}
                for project in (None, "Alpha")
            }
        finally:
            if mcp_server._review_bundle:
                mcp_server._review_bundle[2].close()


@pytest.fixture(params=["primary", "theory"])
def kb(request):
    return request.param


@pytest.fixture(params=[None, "Alpha"], ids=["general", "locked"])
def project(request):
    return request.param


@pytest.fixture(params=[False, True], ids=["chunks", "grouped"])
def grouped(request):
    return request.param


@pytest.fixture(params=[{"query": "studies"}, {"queries": ["roster", "ledger"]}], ids=["single", "multi"])
def questions(request):
    return request.param


def _read(registry, project, kb, grouped, requested, selected, *, budget=60000, offset=0, **kwargs):
    options = {"max_bytes" if project else "max_chars": budget}
    raw = registry[project][f"search_{kb}"](
        mode="keyword", rerank=False, top_k=requested, group_by_source=grouped, **options, **kwargs
    )
    if project:
        assert len(raw.encode()) <= budget
        data = json.loads(raw)
        assert "hits" in data, data
        hits = data["hits"]
        paths = [h["relative_path"] for h in hits]
        texts = [h["text"] for h in hits]
        assert data["offset"] == offset
        assert data["total"] == selected
        assert data["requested_top_k"] == requested
        assert data["effective_top_k"] == max(requested, 1)
        assert data["selected_count"] == selected
        assert data["delivered_count"] == len(hits)
        assert data["delivered_sources"] == len(set(paths))
        assert data["omitted_count"] == selected - offset - len(hits)
        assert bool(data["next_cursor"]) == (data["omitted_count"] > 0)
        return paths, texts, data["next_cursor"]

    assert len(raw) <= budget
    headings = re.findall(r"^### \[(\d+)\] .+? \(`([^`]+)`\)$", raw, re.M)
    paths = [path for _, path in headings]
    # One separate source block per main result. Supplemental positions
    # use their own fences, never additional top-level headings.
    texts=[]
    for source in re.split(r"^### \[\d+\] ", raw, flags=re.M)[1:]:
        blocks=re.findall(r"^```text\n(.*?)\n```$",source,re.M|re.S)
        assert len(blocks)==1+source.count("- 同文件补充 · chunk_index=")
        texts.append(blocks[0])
    delivered = len(paths)
    assert [int(n) for n, _ in headings] == list(range(1, delivered + 1))
    assert len(texts) == delivered <= selected
    assert (
        f"请求 {requested} 条，生效上限 {max(requested, 1)} 条，入选 {selected} 条，"
        f"本次交付 {delivered} 条，预算省略 {selected - delivered} 条"
    ) in raw.splitlines()[0]
    if delivered:
        projects = re.findall(r"项目=([^ |\n]+)", raw) if kb == "primary" else [""] * delivered
        sources = set(zip(projects, paths, strict=True))
        assert f"涉及 {len(sources)} 个文件来源" in raw
    elif not selected:
        assert "未检索到" in raw
    return paths, texts, None


@pytest.mark.parametrize("limit", [1, 2, 50])
def test_limit_after_merging_queries(registry, project, kb, grouped, questions, limit):
    paths, texts, cursor = _read(registry, project, kb, grouped, limit, limit, **questions)
    assert len(set(paths)) == len(paths) == limit and not cursor
    assert all(text.startswith("SRC" + path[1:3]) for path, text in zip(paths, texts, strict=True))


@pytest.mark.parametrize("requested", [-1, 0])
def test_legacy_lower_bound_is_disclosed(registry, project, kb, requested):
    paths, _, _ = _read(registry, project, kb, True, requested, 1, query="studies")
    assert len(paths) == 1


@pytest.mark.parametrize("invalid", [51, 200])
def test_invalid_limit_rejected(registry, project, kb, grouped, questions, invalid):
    raw = registry[project][f"search_{kb}"](top_k=invalid, group_by_source=grouped, **questions)
    assert raw.startswith("{") and "SRC" not in raw
    data = json.loads(raw)
    assert data["ok"] is False and "hits" not in data
    assert all(token in data["error"] for token in ("top_k", "50"))


def test_empty_and_filtered(registry, project, kb, grouped, questions):
    assert _read(registry, project, kb, grouped, 2, 0, doc_filter="absent", **questions) == ([], [], None)
    paths, _, _ = _read(registry, project, kb, grouped, 2, 1, doc_filter="d00.md", **questions)
    assert paths == ["d00.md"]


def test_budget_counts_and_continuation(registry, project, kb, grouped, questions):
    expected, _, _ = _read(registry, project, kb, grouped, 12, 12, **questions)
    assert len(expected) == 12
    paths, _, cursor = _read(registry, project, kb, grouped, 12, 12, budget=2400 if project else 1500, **questions)
    assert 0 < len(paths) < 12 and paths == expected[:len(paths)]
    if project:
        assert cursor
        while cursor:
            more, _, cursor = _read(
                registry, project, kb, grouped, 12, 12, budget=2400, offset=len(paths), cursor=cursor, **questions
            )
            assert more and len(paths) + len(more) <= 12
            paths.extend(more)
        assert paths == expected


def test_group_before_cutting_off_weaker_source(registry, project, kb, grouped):
    paths, _, _ = _read(registry, project, kb, grouped, 2, 2, query="repeat")
    assert paths == ["dup.md", "extra.md" if grouped else "dup.md"]


def test_same_path_in_different_projects(registry, grouped):
    paths, texts, _ = _read(registry, None, "primary", grouped, 2, 2, query="twinmarker")
    assert paths == ["twin.md", "twin.md"]
    assert set(texts) == {"twinmarker Alpha", "twinmarker Beta"}
    _, locked, _ = _read(registry, "Alpha", "primary", grouped, 2, 1, query="twinmarker")
    assert locked == ["twinmarker Alpha"]


def test_counts_reach_real_stdio_clients(tmp_path):
    """Verify both published wire formats, including errors, after MCP serialization."""
    import asyncio
    import sys

    from mcp import ClientSession, StdioServerParameters, stdio_client

    cfg = _write_test_config(tmp_path)
    with closing(make_engine(cfg)) as engine:
        primary = engine.config.primary_dir / "Alpha"
        primary.mkdir()
        for folder in (primary, engine.config.theory_dir):
            for n in range(8):
                (folder / f"{n}.txt").write_text(f"登记簿 overlapcheck {n}", encoding="utf8")
        assert not engine.sync_primary().errors and not engine.sync_theory().errors

    async def check(locked):
        args = ["-I", "-m", "paper_rag.mcp_server"]
        if locked:
            args.extend(["--project", "Alpha"])
        params = StdioServerParameters(
            command=sys.executable, args=args,
            env={"PAPER_RAG_CONFIG": str(cfg), "PAPER_RAG_MCP_READ_ONLY": "1",
                 "PYTHONUTF8": "1", "HF_HUB_OFFLINE": "1"},
        )
        async with stdio_client(params) as streams, ClientSession(*streams) as session:
            await session.initialize()
            for name in ("search_primary", "search_theory"):
                for k in (2, 200):
                    options = {"max_bytes" if locked else "max_chars": 60000}
                    result = await session.call_tool(name, dict(
                        query="overlapcheck", top_k=k, group_by_source=True,
                        mode="keyword", rerank=False, **options))
                    assert not result.is_error
                    text = result.content[0].text
                    if k == 200:
                        assert "50" in json.loads(text)["error"]
                    elif locked:
                        page = json.loads(text)
                        assert len(page["hits"]) == page["delivered_count"] == 2
                    else:
                        assert "本次交付 2 条" in text and text.count("### [") == 2

    for locked in (False, True):
        asyncio.run(check(locked))
