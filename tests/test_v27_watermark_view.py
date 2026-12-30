"""Exercise real MCP views against generated PDFs, including provenance and recovery."""
from __future__ import annotations

import json
from collections import defaultdict

import pymupdf
import pytest

from paper_rag.pdf_watermarks import detect
from paper_rag.pdf_worker import pdf_task
from paper_rag.reading import _page_bodies
from paper_rag.research import reading
from tests.test_backup import library as library
from tests.test_evidence_workbench import Studio
from tests.test_mcp_confirmed_edition import mcp_env as mcp_env
from tests.test_research_notebook import connection
from tests.test_v27_reading import _registry, _outline, _position
from tests.test_v27_watermark_detection import MARK, image, tiled

TOOL = "read_document_excerpt"


@pdf_task
def overlay(path, *, scan=False):
    with pymupdf.open() as pdf:
        for n in range(1, 6):
            p = pdf.new_page(width=600, height=840)
            if scan and n == 2:
                image(p)
            else:
                for i in range(16):
                    p.insert_text((52, 38 + 46*i), f'第{n}页第{i}行村务公开记录，仅见申请，尚不能推断已经同意。', fontname="china-s")
                p.insert_text((60, 796), f"第{n}页末更正：本期未执行。", fontname="china-s")
            tiled(p)
        pdf.set_toc([[1, "一组", 1], [1, "二组", 4]])
        pdf.save(path)
    return dict(enumerate(_page_bodies(path, 1, 5), 1))


@pytest.fixture
def sample(mcp_env):
    engine, _, _ = mcp_env
    path = engine.config.theory_dir / "叠印.pdf"
    native = overlay(path)
    original = path.read_bytes()
    assert not engine.sync_theory().errors
    info = _outline(_registry(), dict(kb="theory", relative_path=path.name))
    yield path, native, _position(info)
    assert path.read_bytes() == original


def pages(call, args, budgets):
    history = set()
    cursor = None
    for i in range(80):
        budget = budgets[i % len(budgets)]
        raw = call(**args, max_bytes=budget, cursor=cursor)
        assert len(raw.encode()) <= budget
        result = json.loads(raw)
        assert result.get("ok", True), result
        yield result
        cursor = result["next_cursor"]
        if not cursor:
            break
        assert result["status"] == "partial" and cursor not in history
        history.add(cursor)
    assert not cursor


@pytest.mark.parametrize("project", [None, "Alpha"])
def test_resumes_native_offsets_and_preserves_evidence(sample, project):
    path, native, src = sample
    funcs = _registry(project)
    call = funcs[TOOL]
    raw = dict(src, page_start=1, page_end=5)
    opts = dict(raw, fold_watermarks=True)
    full, = pages(call, raw, [60000])
    compact, = pages(call, opts, [60000])
    assert reading.size(compact) < reading.size(full)
    assert [p["text"] for p in full["parts"]] == list(native.values())
    expected = detect(path, 1, 5)
    sent = defaultdict(list)
    for result in pages(call, opts, [1024, 1800, 3072]):
        assert result["source"] == src and result["fold_watermarks"]
        assert result["delivered_chars"] == sum(len(t) for p in result["parts"] for _, t in p["segments"])
        if result["next_cursor"]:
            switched = call(**raw, cursor=result["next_cursor"])
            assert not json.loads(switched)["ok"]
        for item in result["parts"]:
            n = item["page_start"]
            assert item["folded_watermarks"] == 16
            assert item.get("notices") == (None if sent[n] else [MARK])
            assert "text" not in item and item["segments"]
            for a, s in item["segments"]:
                assert native[n][a:a+len(s)] == s and MARK not in s
                sent[n].extend(range(a, a + len(s)))
    for n, text in native.items():
        omit = {i for a, b in expected[n] for i in range(a, b)}
        assert sent[n] == sorted(set(sent[n]))
        assert not (set(sent[n]) & omit)
        assert all(i in sent[n] or i in omit or c.isspace() for i, c in enumerate(text))
    # Use an actual displayed offset to resolve an exact selection, including a late correction.
    quote = "第5页末更正：本期未执行。"
    start = next(a+s.index(quote) for a, s in compact["parts"][-1]["segments"] if quote in s)
    q = dict(src, quote=quote, page=5, selection=dict(unit=4, start=start, stop=start+len(quote)))
    wrong = start - 2
    shifted = dict(q, selection=dict(unit=4, start=wrong, stop=wrong+len(quote)))
    checked = json.loads(funcs["verify_quotes"](kb="theory", quotes=[q, shifted]))
    assert checked["counts"] == {"exact_match": 1, "location_mismatch": 1}
    chapter, = pages(call, dict(src, fold_watermarks=True, section_filter="二组"), [60000])
    assert [p["page_start"] for p in chapter["parts"]] == [4, 5]
    assert all("segments" in p for p in chapter["parts"])
    for bad in [dict(src, fold_watermarks=True), dict(opts, table_request={"query":""})]:
        assert not json.loads(call(**bad))["ok"]


def test_compact_ranges_are_separate_and_do_not_count_unseen_runs(library):
    engine, client, _ = library
    path = engine.config.theory_dir / "核引.pdf"
    native = overlay(path)
    assert not engine.sync_theory().errors
    studio = Studio(client, engine.config)
    book = studio.call("research/create", title="校对水印")["id"]
    writer = connection(client, studio, book)
    doc = writer("get_document_outline", kb="theory", relative_path=path.name)["document"]
    item = dict(_position(doc), page_start=2, page_end=4, fold_watermarks=True)
    args = dict(kb="theory", max_bytes=2050, ranges=[item])
    first = writer(TOOL, **args)
    assert first["delivery_id"] and first["partial"] and reading.size(first) <= 2050
    assert writer(TOOL, **args)["delivery_id"] == first["delivery_id"]
    locations = studio.call("research/brief", book=book)["last_read"][0]["locations"]
    actual = [(r["page"], r["offset"], r["length"]) for r in locations]
    assert actual == [(p["page_start"], a, len(s)) for p in first["parts"] for a,s in p["segments"]]
    assert all(MARK not in native[n][a:a+length] for n,a,length in actual)
    cursor = first["ranges"][0]["next_cursor"]
    args["ranges"] = [dict(item, cursor=cursor, fold_watermarks=False)]
    assert writer(TOOL, **args)["ranges"][0]["status"] == "error"
    args["ranges"] = [dict(item, cursor=cursor)]
    assert writer(TOOL, **args)["parts"]
    studio.call("research/revoke")
    assert not writer(TOOL, **args)["authorized"]


def test_only_watermarks_dont_count_as_page_text(mcp_env, monkeypatch):
    engine, _, _ = mcp_env
    path = engine.config.theory_dir / "影印.pdf"
    original = overlay(path, scan=True)
    assert not engine.sync_theory().errors
    tools = _registry()
    meta = _outline(tools, dict(kb="theory", relative_path=path.name))
    opts = dict(_position(meta), page_start=2, page_end=2)
    for fold in [False, True]:
        out, = pages(tools[TOOL], dict(opts, fold_watermarks=fold), [4096])
        assert out["missing"] == 1 and out["status"] == "missing"
        assert out["parts"][0]["needs_scan"] and "原图" in out["parts"][0]["page_check"]
        if fold:
            assert out["parts"][0]["segments"] == [] and out["delivered_chars"] == 0
        else:
            assert out["parts"][0]["text"] == original[2]
    doc = engine.theory_store.indexed_source(str(path.resolve()))
    state = dict(hash=doc["file_hash"], texts={}, ignored=[2])
    monkeypatch.setattr(engine.studio_store, "page_ocr_record", lambda *a: json.dumps(state))
    folded = dict(opts, fold_watermarks=True)
    skipped, = pages(tools[TOOL], folded, [4096])
    assert "无需识别" in skipped["parts"][0]["page_check"]
    state.update(texts={"2": "待核对的补扫原句。"}, ignored=[])
    added, = pages(tools[TOOL], folded, [4096])
    assert added["missing"] == 0 and added["parts"][1]["layer"] == "page_ocr"
    assert added["parts"][1]["text"] == state["texts"]["2"]
