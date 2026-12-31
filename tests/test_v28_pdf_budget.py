"""Exercise single-page text limits on registered MCP tools with isolated synthetic libraries."""
from __future__ import annotations

import json

import pymupdf
import pytest

from paper_rag.pdf_worker import pdf_task
from paper_rag.reading import _page_bodies
from tests.test_mcp_confirmed_edition import mcp_env as mcp_env
from tests.test_v27_reading import _outline, _position, _registry
from tests.test_v27_watermark_view import overlay


@pdf_task
def _journal(path):
    with pymupdf.open() as doc:
        page = doc.new_page(width=650, height=900)
        page.insert_text((50, 25), "合成期刊　摘要", fontname="china-s")
        for i in range(38):
            text = f"第{i}条：" + "村民讨论了提议。" * 6
            page.insert_text((45, 45 + i * 19), text, fontname="china-s")
        page.insert_text((45, 860), "样例学报第六期　页脚更正未通过", fontname="china-s")
        doc.new_page().insert_text((45, 70), "下一页的反例", fontname="china-s")
        doc.save(path)
    return _page_bodies(path, 1, 1)[0]


@pytest.fixture
def journal(mcp_env):
    engine, _, _ = mcp_env
    path = engine.config.theory_dir / "测试学报.pdf"
    original = _journal(path)
    assert 1600 < len(original) <= 2200 and "页脚更正未通过" in original
    assert not engine.sync_theory().errors
    doc = _outline(_registry(), dict(kb="theory", relative_path=path.name))
    return original, doc


def _fetch(call, args):
    raw = call(**args)
    assert len(raw.encode()) <= args.get("max_bytes", 60000)
    result = json.loads(raw)
    assert result.get("ok", True), result
    assert result["delivered_chars"] == sum(
        len(p.get("text", "")) + sum(len(s) for _, s in p.get("segments", ()))
        for p in result["parts"]
    )
    return result


def test_actual_chinese_first_page_and_legacy_contract(journal):
    text, doc = journal
    read = _registry()["read_document_excerpt"]
    source = dict(kb="theory", doc_id=doc["doc_id"])
    assert read(**source).startswith("# 文档顺序阅读")
    args = dict(source, page_start=1, page_end=1)
    result = _fetch(read, dict(args, max_chars=2200))
    assert result["status"] == "complete" and not result["next_cursor"]
    assert result["parts"][0]["text"] == text
    assert result["source"] == _position(doc)
    # A byte-only request still has the same unit in the other registries.
    for f in [read, _registry("Alpha")["read_document_excerpt"]]:
        byte_only = _fetch(f, dict(args, max_bytes=2200))
        assert byte_only["next_cursor"] and byte_only["delivered_chars"] < len(text)
    multi = json.loads(read(**dict(args, page_end=2, max_chars=2200)))
    assert multi["status"] == "partial"
    assert not json.loads(read(**args, max_chars=0))["ok"]


@pytest.mark.parametrize("length", [2199, 2200, 2201, 31000])
def test_text_boundary_and_byte_ceiling(journal, monkeypatch, length):
    _, doc = journal
    text = ('引語a"☀️😀\n\\\t' * length)[:length]
    monkeypatch.setattr("paper_rag.reading._page_bodies", lambda *a, **kw: [text])
    read = _registry()["read_document_excerpt"]
    args = dict(_position(doc), page_start=1, page_end=1, max_chars=2200)
    data = _fetch(read, args)
    assert data["delivered_chars"] == min(length, 2200)
    assert data["parts"][0]["text"] == text[:2200]
    assert bool(data["next_cursor"]) == (length > 2200)
    if length > 2200:
        assert data["truncated_by"] == "max_chars"
    if length == 31000:
        # Explicit byte-only requests must not silently inherit a 10k character cap.
        by_bytes = _fetch(read, dict(_position(doc), page_start=1, page_end=1, max_bytes=60000))
        assert 10000 < by_bytes["delivered_chars"] < length
        huge = _fetch(read, dict(args, max_chars=90000))
        assert huge["truncated_by"] == "max_bytes"
        assert huge["parts"][0]["text"] == text[:huge["delivered_chars"]]


def test_two_limits_cursor_and_continuation_guards(journal):
    text, doc = journal
    read = _registry()["read_document_excerpt"]
    args = dict(_position(doc), page_start=1, page_end=1)
    pieces, cursor = [], None
    for i in range(20):
        chars, byte_limit = ((115, 4096), (1000, 1500))[i % 2]
        data = _fetch(read, dict(args, max_chars=chars, max_bytes=byte_limit, cursor=cursor))
        assert 0 < data["delivered_chars"] <= chars
        p, = data["parts"]
        assert p["offset"] == sum(map(len, pieces))
        pieces.append(p["text"])
        cursor = data["next_cursor"]
        if not cursor:
            break
        assert data["truncated_by"] == ("max_chars" if i % 2 == 0 else "max_bytes")
        if not i:
            for change in [dict(revision=None), dict(layout="old"), dict(page_end=2),
                           dict(fold_watermarks=True), dict(revision="a"*64)]:
                bad = json.loads(read(**(args | change | dict(cursor=cursor, max_chars=50))))
                assert bad.get("ok") is False and "parts" not in bad
    assert not cursor and len(pieces) > 2 and "".join(pieces) == text


def test_folded_runs_and_supplement_share_one_char_budget(mcp_env, monkeypatch):
    engine, _, _ = mcp_env
    path = engine.config.theory_dir / "声明.pdf"
    overlay(path)
    assert not engine.sync_theory().errors
    doc = _outline(_registry(), dict(kb="theory", relative_path=path.name))
    state = json.dumps(dict(hash=doc["source_version"], texts={"1": "补扫" * 90}))
    monkeypatch.setattr(engine.studio_store, "page_ocr_record", lambda *a: state)
    read = _registry()["read_document_excerpt"]
    args = dict(_position(doc), page_start=1, page_end=1, fold_watermarks=True)
    full = _fetch(read, dict(args, max_bytes=60000))["parts"]
    runs = full[0]["segments"]
    assert len(runs) > 2 and full[1]["layer"] == "page_ocr"
    expected = [(n+i, c) for n, s in runs for i, c in enumerate(s)]
    for limit in [len(runs[0][1]), 71, len(expected), len(expected)+3]:
        visible, supplement, notices, cursor = [], "", [], None
        for _ in range(100):
            data = _fetch(read, dict(args, max_chars=limit, cursor=cursor))
            assert 0 < data["delivered_chars"] <= limit
            for p in data["parts"]:
                if "segments" in p:
                    visible.extend((n+i, c) for n, s in p["segments"] for i, c in enumerate(s))
                    notices.extend(p.get("notices", []))
                else:
                    assert p["layer"] == "page_ocr" and p["offset"] == len(supplement)
                    supplement += p["text"]
            cursor = data["next_cursor"]
            if not cursor:
                break
        assert not cursor and visible == expected
        assert notices == full[0]["notices"] and supplement == full[1]["text"]


def test_no_primary_project_needed_for_theory_read_cycle(mcp_env, journal):
    engine, _, _ = mcp_env
    text, doc = journal
    (engine.config.primary_dir / "Alpha").rename(engine.config.primary_dir / "_hidden")
    assert not engine.config.resolve_primary_projects()
    tools = _registry()
    bib = json.loads(tools["get_bibliography"](probe_pdf_pages=True))
    assert bib["entries"][0]["relative_path"] == doc["relative_path"]
    args = dict(kb="theory", doc_id=doc["doc_id"])
    meta = _outline(tools, args)
    read = tools["read_document_excerpt"]
    page = dict(args, page_start=1, page_end=1)
    start = _fetch(read, dict(page, max_chars=100))
    tail = _fetch(read, dict(page, cursor=start["next_cursor"], max_chars=2200,
                             revision=meta["revision"], layout=meta["layout"]))
    assert start["parts"][0]["text"] + tail["parts"][0]["text"] == text
    batch = json.loads(read(kb="theory", ranges=[dict(_position(meta), page_start=1, page_end=1)]))
    assert not batch["partial"] and batch["parts"][0]["text"] == text
    checked = json.loads(tools["verify_quotes"](kb="theory", quotes=[
        dict(_position(meta), quote="页脚更正未通过", page=1)
    ]))
    assert checked["counts"] == {"exact_match": 1}
    assert not json.loads(read(kb="primary", relative_path="访谈A.txt", project="Alpha"))["ok"]


def test_byte_only_exact_envelope_and_one_byte_short(journal):
    _, doc = journal
    read = _registry()["read_document_excerpt"]
    args = dict(_position(doc), page_start=1, page_end=1)
    full = read(**args, max_chars=2200)
    budget = len(full.encode())
    assert json.loads(full)["status"] == "complete"
    assert read(**args, max_bytes=budget) == full
    shorter = _fetch(read, dict(args, max_bytes=budget - 1))
    assert shorter["next_cursor"] and shorter["truncated_by"] == "max_bytes"


def test_bibliography_cursor_precedes_next_window(mcp_env):
    engine, _, _ = mcp_env
    names = [f"第{i:02}篇文献.md" for i in range(53)]
    for name in names:
        (engine.config.theory_dir / name).write_text("合成文字。", encoding="utf-8")
    assert not engine.sync_theory().errors
    for project in (None, "Alpha"):
        call = _registry(project)["get_bibliography"]
        offset, cursor, seen = 0, None, []
        while offset is not None:
            raw = call(relative_paths=names, offset=offset, cursor=cursor, max_bytes=2048)
            data = json.loads(raw)
            assert len(raw.encode()) <= 2048
            assert 0 < data["delivered_count"] == len(data["entries"])
            seen.extend(e["relative_path"] for e in data["entries"])
            cursor = data["next_cursor"]
            if cursor:
                assert data["next_offset"] == 50 and len(seen) < 50
            else:
                offset = data["next_offset"]
            assert len(seen) <= len(names)
        assert seen == names


def test_last_fragment_fits_exact_envelope(journal):
    text, doc = journal
    read = _registry()["read_document_excerpt"]
    args = dict(_position(doc), page_start=1, page_end=1, max_chars=1200)
    first = _fetch(read, args)
    retry = dict(args, cursor=first["next_cursor"])
    full = read(**retry)
    budget = len(full.encode())
    assert json.loads(full)["parts"][0]["text"] == text[1200:]
    assert read(**retry, max_bytes=budget) == full
    assert _fetch(read, dict(retry, max_bytes=budget - 1))["truncated_by"] == "max_bytes"
