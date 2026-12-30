"""Synthetic MCP regressions for versioned reading, paging and delivery receipts."""
from __future__ import annotations

import json

import pytest

from paper_rag import mcp_server
from paper_rag.research import reading
from tests.test_backup import library as library
from tests.test_evidence_workbench import Studio
from tests.test_mcp_confirmed_edition import mcp_env as mcp_env
from tests.test_research_notebook import connection


def _registry(project=None):
    return {t.name: t.fn for t in mcp_server.create_server(project)._tool_manager.list_tools()}


@pytest.fixture
def readers(mcp_env, monkeypatch):
    engine, _, _ = mcp_env
    root = engine.config.primary_dir / "Alpha"
    doc = root / "长记录.md"
    doc.write_text("\n\n".join(
        f"# 第{i}轮\n\n" + (f"第{i}轮一起试行询价，不代表全面推行。" * 12)
        for i in range(30)
    ), encoding="utf8")
    assert not engine.sync_primary().errors
    monkeypatch.setenv("PAPER_RAG_MCP_READ_ONLY", "1")
    return [_registry(), _registry("Alpha")], dict(kb="primary", project="Alpha", relative_path=doc.name)


def _outline(f, args):
    return json.loads(f["get_document_outline"](**args))["document"]


def _read(f, name, args, budget):
    raw = f[name](**args, max_bytes=budget)
    assert len(raw.encode("utf8")) <= budget
    data = json.loads(raw)
    assert data.get("ok") is not False, data
    return data


def test_focus_before_context_with_a_large_window(readers):
    servers, src = readers
    f = servers[1]
    doc = _outline(f, src)
    assert doc["chunk_count"] > 20
    args = dict(**reading.pin(doc), chunk_index=10, window=10)
    result = _read(f, "get_chunk_context", args, 2048)
    assert result["next_cursor"]
    assert result["parts"][0]["chunk_index"] == 10
    assert result["parts"][0]["focus"]


def test_general_excerpt_can_actually_resume(readers):
    servers, src = readers
    f = servers[0]
    first = json.loads(f["read_document_excerpt"](**src, max_chars=2048))
    assert first["next_cursor"]
    args = dict(**src, revision=first["source"]["revision"], cursor=first["next_cursor"])
    page = _read(f, "read_document_excerpt", args, 4096)
    assert page["parts"][0] != first["parts"][0]


@pytest.mark.parametrize("project", [None, "Alpha"])
def test_empty_notebook_only_suggests_available_tools(project, mcp_env, monkeypatch):
    for readonly in ["1", "0"]:
        monkeypatch.setenv("PAPER_RAG_MCP_READ_ONLY", readonly)
        server = mcp_server.create_server(project)
        tools = {t.name: t.fn for t in server._tool_manager.list_tools()}
        brief = json.loads(tools["get_research_brief"](**({} if project else {"project": "Alpha"})))
        assert brief["can_submit"] == ("save_research_entry" in tools)
        assert ("save_research_entry" in brief["message"]) == brief["can_submit"]
        if readonly == "1":
            assert "search_primary" in brief["message"]
            for name in ("save_research_entry", "add_kb_gap", "update_kb_gap", "sync_knowledge_base"):
                assert name not in server.instructions


def _position(doc):
    return dict(reading.pin(doc), layout=doc["layout"])


def _join(parts):
    text = {}
    for part in parts:
        index = part["chunk_index"]
        assert part["offset"] == len(text.get(index, ""))
        text[index] = text.get(index, "") + part["text"]
    return text


@pytest.mark.parametrize("name,params,expected", [
    ("get_chunk_context", {"chunk_index": 10, "window": 10}, 21),
    ("read_document_excerpt", {"start_chunk": 3, "limit": 20}, 20),
])
def test_resumes_at_exact_character_even_when_budget_changes(readers, name, params, expected):
    servers, src = readers
    doc = _outline(servers[0], src)
    target = dict(**_position(doc), project="Alpha", **params)
    full = _read(servers[1], name, target, 60000)
    assert full["status"] == "complete" and len(full["parts"]) == expected
    for f in servers:
        parts = []
        cursors = set()
        cursor = None
        for page in range(100):
            result = _read(f, name, dict(target, cursor=cursor), (1024, 2048, 4096)[page % 3])
            assert result["parts"] and result["source"] == _position(doc)
            assert result["layout_checked"] and result["missing"] == 0
            parts.extend(result["parts"])
            cursor = result["next_cursor"]
            if not cursor:
                break
            assert result["status"] == "partial" and result["remaining"] > 0
            assert cursor not in cursors
            cursors.add(cursor)
        assert cursor is None and len(cursors) > 2
        assert _join(parts) == _join(full["parts"])
        retry = dict(target, cursor=next(iter(cursors)))
        changed = {"window": 9} if name == "get_chunk_context" else {"start_chunk": 4}
        for update in [changed, {"cursor": "bad"}, {"revision": None},
                       {"layout": "wrong"}, {"revision": doc["revision"][:14]}]:
            invalid = json.loads(f[name](**(retry | update)))
            assert invalid["ok"] is False and "parts" not in invalid


def test_batch_skips_completed_items_and_preserves_other_successes(readers):
    servers, src = readers
    doc = _outline(servers[0], src)
    pos = _position(doc)
    second = _outline(servers[0], dict(src, relative_path="笔记B.txt"))
    params = dict(kb="primary", project="Alpha")
    name = "read_document_excerpt"
    long = dict(pos, start_chunk=3, limit=10)
    short = dict(_position(second), chunk_index=0, window=0)
    full = _read(servers[0], name, dict(params, ranges=[long]), 60000)
    assert len(full["parts"]) == 10
    for f in servers:
        request = dict(params, ranges=[short, long, dict(long, layout="old")])
        first = _read(f, name, request, 4096)
        assert [s["status"] for s in first["ranges"]] == ["complete", "partial", "error"]
        assert first["partial"] and "layout" in first["ranges"][2]["error"]
        assert "村头水闸" in first["parts"][0]["text"]
        cursor = first["ranges"][1]["next_cursor"]
        parts = [p for p in first["parts"] if p["range_index"] == 1]
        while cursor:
            retry = dict(params, ranges=[dict(long, cursor=cursor)])
            result = _read(f, name, retry, 3072)
            assert "村头水闸" not in str(result)
            assert result["ranges"][0]["status"] in ("partial", "complete")
            parts.extend(result["parts"])
            cursor = result["ranges"][0]["next_cursor"]
            assert len(parts) < 100
        assert all(all(row[k] == v for k, v in pos.items()) for row in parts)
        assert _join(parts) == _join(full["parts"])
        invalid = _read(f, name, dict(params, ranges=[
            dict(short, project="Other"), dict(short, kb="theory"), dict(short, doc_id=1),
            dict(short, relative_path="../file"), dict(short, chunk_index=True),
            dict(short, layout=None), dict(short, revision="outdated"), dict(short, edition="auto"),
        ]), 8192)
        assert not invalid["parts"] and all(x["status"] == "error" for x in invalid["ranges"])
        assert not json.loads(f[name](**request, relative_path=src["relative_path"]))["ok"]
        assert not json.loads(f[name](**params, ranges=[long] * 9))["ok"]
    assert not json.loads(servers[0][name](kb="primary", ranges=[short]))["ok"]


def test_multi_edition_layout_revocation_and_legacy_text(mcp_env):
    engine, core, path = mcp_env
    scope = {"project": "Alpha", "rel_path": path.name}
    opened = core.handle("open", scope)
    scope["version"] = opened["version"]
    core.handle("propose", dict(
        scope, segment_id=opened["segments"][1]["id"], type="entity",
        original="青何村", suggestion="青河村", target="corrected", reason="核对",
    ))
    change = core.handle("open", scope)["proposals"][0]
    core.handle("decide", dict(scope, id=change["id"], status="approved"))
    core.handle("confirm", scope)
    mcp_server.get_review_bundle()[1].refresh("Alpha", path.name)
    general, locked = _registry(), _registry("Alpha")
    params = dict(kb="primary", project="Alpha")
    src = dict(params, relative_path=path.name)
    raw = _outline(general, dict(src, edition="original"))
    clean = _outline(general, dict(src, edition="confirmed"))
    hit = json.loads(locked["search_primary"](query="青河村", mode="keyword"))["hits"][0]
    assert _position(hit) == _position(clean)
    requests = [
        dict(_position(raw), chunk_index=0, window=0),
        dict(_position(hit), chunk_index=hit["chunk_index"], window=0),
    ]
    name = "read_document_excerpt"
    legacy = dict(params, doc_id=raw["doc_id"], edition="original")
    assert general[name](**legacy).startswith("# 文档顺序阅读")
    assert general["get_chunk_context"](**legacy, chunk_index=0).startswith("# 上下文展开")
    for f in (general, locked):
        batch = _read(f, name, dict(params, ranges=requests + [
            dict(requests[0], revision=clean["revision"]),
            dict(requests[1], layout=raw["layout"]),
        ]), 8192)
        assert [x["status"] for x in batch["ranges"]] == ["complete", "complete", "error", "error"]
        original, confirmed = batch["parts"]
        assert "青何村" in original["text"] and "青河村" in confirmed["text"]
        assert confirmed["segment_id"] == hit["segment_id"]
    core.handle("unconfirm", scope)
    for f in (general, locked):
        result = _read(f, name, dict(params, ranges=requests), 4096)
        assert result["partial"] and len(result["parts"]) == 1
        assert result["parts"][0]["edition"] == "original" and "青河村" not in str(result)


def test_read_during_replacement_fails_closed(readers, mcp_env, monkeypatch):
    servers, src = readers
    engine, _, _ = mcp_env
    args = dict(_position(_outline(servers[0], src)), project="Alpha", chunk_index=0)
    original = reading.read

    def changed(*aa, **kw):
        result = original(*aa, **kw)
        path = engine.config.primary_dir / "Alpha" / src["relative_path"]
        path.write_text("已替换", "utf8")
        return result

    monkeypatch.setattr(reading, "read", changed)
    result = json.loads(servers[0]["get_chunk_context"](**args))
    assert result["ok"] is False and "parts" not in result


def test_reindex_and_replacement_block_resumption(readers, mcp_env):
    servers, src = readers
    engine, _, _ = mcp_env
    doc = _outline(servers[0], src)
    name = "get_chunk_context"
    args = dict(_position(doc), project="Alpha", chunk_index=10, window=10)
    first = _read(servers[0], name, args, 2048)
    assert not engine.sync_primary(force_reindex=True).errors
    after = _outline(servers[0], src)
    assert after["revision"] == doc["revision"] and after["layout"] != doc["layout"]
    for f in servers:
        result = json.loads(f[name](**args))
        assert result["ok"] is False and "layout" in result["error"]
        # Dropping layout must not bypass the cursor's own binding.
        retry = dict(args, layout=None, cursor=first["next_cursor"])
        assert not json.loads(f[name](**retry))["ok"]
        assert _read(f, name, dict(args, layout=after["layout"]), 2048)["parts"]
    (engine.config.primary_dir / "Alpha" / src["relative_path"]).write_text("已更换", "utf8")
    assert not engine.sync_primary().errors
    for f in servers:
        assert not json.loads(f[name](**dict(args, layout=None)))["ok"]


def test_same_number_different_files_and_cross_project(mcp_env):
    engine, core, _ = mcp_env
    root = engine.config.primary_dir
    (root / "Beta").mkdir()
    name = "另一次访谈.txt"
    (root / "Beta" / name).write_text("受访者：相邻项目私有材料。", "utf8")
    (root / "Alpha" / name).write_text("受访者：这一份只作对照。", "utf8")
    assert not engine.sync_primary().errors
    scope = dict(project="Alpha", rel_path=name)
    opened = core.handle("open", scope)
    core.handle("confirm", dict(scope, version=opened["version"]))
    mcp_server.get_review_bundle()[1].refresh("Alpha", name)
    general, locked = _registry(), _registry("Alpha")
    params = dict(kb="primary", project="Alpha")
    clean = _outline(general, dict(params, relative_path=name))
    numeric = dict(params, doc_id=clean["doc_id"])
    raw = _outline(general, dict(numeric, edition="original"))
    assert raw["relative_path"] != name
    foreign = _outline(general, dict(kb="primary", project="Beta", relative_path=name))
    ranges = [dict(_position(d), chunk_index=0, window=0) for d in (raw, clean, foreign)]
    for f in (general, locked):
        # Never let a bare number pick between two independent indexes.
        error = json.loads(f["read_document_excerpt"](**numeric, max_bytes=2048))
        assert not error["ok"] and "同号" in error["error"]
        row = _read(f, "read_document_excerpt", dict(params, ranges=ranges), 6000)
        assert [p["relative_path"] for p in row["parts"]] == [raw["relative_path"], name]
        assert row["ranges"][2]["status"] == "error" and "相邻项目" not in str(row)


def test_studio_batch_receipt_permission_and_revoke(library):
    engine, client, _ = library
    studio = Studio(client, engine.config)
    book = studio.call("research/create", title="试行")["id"]
    filename = "长稿.txt"
    (engine.config.primary_dir / "Alpha" / filename).write_text("仅试过一次。\n" * 800, "utf8")
    assert not engine.sync_primary().errors
    writer = connection(client, studio, book)
    doc = writer("get_document_outline", kb="primary", relative_path=filename)["document"]
    item = dict(_position(doc), start_chunk=0, limit=10)
    request = dict(kb="primary", ranges=[item, dict(item, revision="wrong")], max_bytes=2048)
    name = "read_document_excerpt"
    first = writer(name, **request)
    pending = first["ranges"][0]
    assert first["delivery_id"] and pending["status"] == "partial"
    assert reading.size(first) <= request["max_bytes"]
    assert writer(name, **request)["delivery_id"] == first["delivery_id"]
    assert writer("get_research_brief")["delivery_count"] == 1
    next_args = dict(kb="primary", ranges=[dict(item, cursor=pending["next_cursor"])], max_bytes=2048)
    reader = connection(client, studio, book, readonly=True)
    assert writer(name, **next_args)["authorized"] is False
    second = reader(name, **next_args)
    assert second["parts"] and "delivery_id" not in second
    assert reader("get_research_brief")["delivery_count"] == 1
    studio.call("research/revoke")
    assert reader(name, **next_args)["authorized"] is False


def test_missing_and_private_content_not_counted_as_delivered(mcp_env):
    engine, _, _ = mcp_env
    root = engine.config.primary_dir / "Alpha"
    (root / "批注.txt").write_text("[批注 1] 隐去私人备注。", "utf8")
    assert not engine.sync_primary().errors
    f = _registry("Alpha")
    private = _outline(f, dict(kb="primary", relative_path="批注.txt"))
    short = _outline(f, dict(kb="primary", relative_path="笔记B.txt"))
    ranges = [dict(_position(private), chunk_index=0, window=0),
              dict(_position(short), start_chunk=0, limit=3)]
    result = _read(f, "read_document_excerpt", dict(kb="primary", ranges=ranges), 4096)
    assert result["partial"] and "隐去私人备注" not in str(result)
    hidden, clipped = result["ranges"]
    assert hidden["missing"] == 1 and hidden["delivered_chars"] == 0
    assert result["parts"][0]["unavailable"] and not result["parts"][0]["text"]
    assert clipped["status"] == "missing" and clipped["missing"] == 2


def test_pdf_page_ranges_include_blank_pages_without_crossing_boundary(mcp_env):
    import pymupdf

    engine, _, _ = mcp_env
    path = engine.config.theory_dir / "分页.pdf"
    with pymupdf.open() as pdf:
        for i in range(13):
            page = pdf.new_page()
            if i != 4:
                page.insert_text((55, 55), f"Page-{i:02}: check underlying image before use.")
        pdf.save(path)
    assert not engine.sync_theory().errors
    f = _registry()
    doc = _outline(f, dict(kb="theory", relative_path=path.name))
    interval = dict(_position(doc), page_start=2, page_end=12)
    result = _read(f, "read_document_excerpt", dict(kb="theory", ranges=[interval]), 12000)
    assert [p["page_start"] for p in result["parts"]] == list(range(2, 13))
    assert result["ranges"][0]["missing"] == 1
    assert not any(p["focus"] for p in result["parts"])
    assert result["parts"][3]["unavailable"] and not result["parts"][3]["text"]
    assert "Page-00" not in str(result) and "Page-12" not in str(result)


def test_gap_in_requested_window_is_not_reported_as_complete(readers, monkeypatch):
    servers, src = readers
    doc = _outline(servers[0], src)
    chunks = reading._chunks

    def gap(*args, **kw):
        yield from (c for c in chunks(*args, **kw) if c["chunk_index"] != 9)

    monkeypatch.setattr(reading, "_chunks", gap)
    for f in servers:
        args = dict(_position(doc), project="Alpha", chunk_index=10, window=2)
        result = _read(f, "get_chunk_context", args, 8192)
        assert result["missing"] == 1 and result["status"] == "missing"
        assert result["parts"][0]["focus"]
        assert not json.loads(f["get_chunk_context"](**dict(args, chunk_index=9)))["ok"]


def test_mcp_invokes_structured_tools_in_process(readers):
    import asyncio

    _, src = readers

    async def run(project):
        server = mcp_server.create_server(project)

        async def call(name, **args):
            result = await server.call_tool(name, args)
            blocks = result.content if hasattr(result, "content") else (
                result[0] if isinstance(result, tuple) else result
            )
            return json.loads(blocks[0].text)

        doc = (await call("get_document_outline", **src))["document"]
        spec = dict(_position(doc), chunk_index=10, window=10)
        page = await call("get_chunk_context", **spec, project="Alpha", max_bytes=2048)
        assert page["parts"][0]["focus"] and page["next_cursor"]
        read = await call("read_document_excerpt", kb="primary", project="Alpha",
                          ranges=[spec], max_bytes=2048)
        assert read["parts"][0]["focus"] and read["ranges"][0]["next_cursor"]

    for project in (None, "Alpha"):
        asyncio.run(run(project))


@pytest.mark.parametrize("project", (None, "Alpha"))
def test_empty_directory_advice_never_reads_the_other_library(mcp_env, project):
    engine, _, _ = mcp_env
    root = engine.config.primary_dir / "Alpha"
    alternate = engine.config.theory_dir / "比较范文"
    alternate.mkdir()
    (alternate / "不应披露的标题.md").write_text("不应返回的段落", "utf8")
    (root / "空白").mkdir()
    (root / "记录").mkdir()
    (root / "记录" / "进度.md").write_text("日期。", "utf8")
    engine.sync_primary()
    f = _registry(project)["list_primary_sources"]
    for name, kw, reason in [("比较范文", None, "no_directory"), ("空白", None, "empty"),
                             ("记录", "无匹配关键词", "filtered")]:
        row = json.loads(f(project="Alpha", sub_kb=name, keyword=kw))
        assert row["empty_reason"] == reason, row
        assert row["documents"] == []
        assert ("list_theory_sources" in row["next_action"]) == (name == "比较范文")
        assert "不应" not in str(row)
    bad = f(project="Alpha", sub_kb="../比较范文")
    assert "list_theory_sources" not in bad and "不应" not in bad
