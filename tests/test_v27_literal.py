"""R1 regressions use synthetic originals, never a live research library."""
from __future__ import annotations

import json

import pymupdf
import pytest
from docx import Document

from paper_rag.feedback import InputProblem
from paper_rag.research import literal, reading
from paper_rag.research.catalog import Scope
from tests.test_research_scope import scoped as scoped
from tests.test_research_verification import confirm
from tests.test_review_batch import draft
from tests.test_review_core import review as review
from tests.test_review_core import write


def _find(s, text, kb="primary", **options):
    return literal.search(s.catalog(kb), text, **options)


def _add(s, text, rel="记录.txt", kb="primary"):
    path = s.roots[kb] / rel
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(text.encode())
    return path


def test_count_every_occurrence_with_no_models_or_index_fragments(scoped, monkeypatch):
    s = scoped
    sentence = "第一组参加了，第三组也参加了。"
    counter = "第二组没有参加。"
    _add(s, sentence, "甲.txt")
    _add(s, sentence, "汇编/转载甲.txt")
    _add(s, counter, "乙.md")
    _add(s, "二组那天没来。", "异述.md")
    _add(s, "第三组的私密材料，参加。", "甲.txt", "theory")
    write(s.core, "另一个项目参加了。", "甲.txt", "乙")
    assert not s.engine.sync_primary().errors
    assert not s.engine.sync_theory().errors

    def forbidden(*args, **kwargs):
        pytest.fail("Literal search invoked the ranked pipeline")

    for obj, name in [(s.engine, "search_primary"), (s.engine, "search_theory"),
                      (s.engine.primary_store, "literal_sources"), (s.index, "search"),
                      (s.engine.embedder, "embed_query"), (s.engine.reranker, "score")]:
        monkeypatch.setattr(obj, name, forbidden)
    result = _find(s, "参加")
    assert (result["total"], result["files"], result["sources"], result["scanned"]) == (5, 3, 2, 4)
    assert not result["partial"] and not result["next_cursor"]
    expected = {"甲.txt": [3, 11], "汇编/转载甲.txt": [3, 11], "乙.md": [5]}
    for rel, starts in expected.items():
        hits = [h for h in result["hits"] if h["relative_path"] == rel]
        assert [h["start"] for h in hits] == starts
        for h in hits:
            assert h["end"] - h["start"] == 2 and h["text"] == "参加"
            cat = s.catalog("primary")
            info = cat.resolve(rel, edition=h["edition"], revision=h["revision"])
            assert h["layout"] == cat.layout(info)
    assert len({h["source_group"] for h in result["hits"]}) == 2
    assert "没有参加" in str(result) and "另一个项目" not in str(result) and "私密" not in str(result)
    assert not _find(s, "落实")["total"]


def test_cross_chunk_crlf_and_scope_before_reads(scoped, monkeypatch):
    s = scoped
    needle = "跨" + "原句" * 125 + "界"
    text = "# 轮值\r\n\r\n讲述 " + needle + "\n后记"
    path = _add(s, text, "村甲/组一/纪要.md")
    _add(s, text, "村甲/组二/调查.txt")
    _add(s, text, "村甲乙/纪要.md")
    assert not s.engine.sync_primary().errors
    row = s.catalog("primary").inspect("村甲/组一/纪要.md")
    assert row["chunk_count"] > 1
    assert not s.engine.primary_store.literal_sources(needle, project=s.project)
    seen = []
    original = literal.compute_file_sha256

    def record(target):
        seen.append(target)
        return original(target)

    monkeypatch.setattr(literal, "compute_file_sha256", record)
    hit, = _find(s, needle, sub_kb="村甲", doc_filter="纪要")["hits"]
    assert seen == [path] and hit["line_start"] == hit["line_end"] == 3
    assert hit["start"] == text.index(needle) and text[hit["start"]:hit["end"]] == hit["text"] == needle
    cross, = _find(s, "轮值\r\n\r\n讲述", sub_kb="村甲/组一")["hits"]
    assert (cross["line_start"], cross["line_end"]) == (1, 3)


def test_normalization_never_changes_returned_span_or_counts_casefold_twice(scoped):
    s = scoped
    body = "读本\r\n“ＡＢ，\r\n  Straße。”\n\nAAＡ\n"
    _add(s, body, "书/文献.md", "theory")
    _add(s, "AB,Strasse.", "书稿/旁证.md", "theory")
    assert not s.engine.sync_theory().errors
    options = dict(kb="theory", topic="书")
    query = '"ab,strasse."'
    assert not _find(s, query, **options)["hits"]
    found, = _find(s, query, **options, normalized=True)["hits"]
    assert body[found["start"]:found["end"]] == found["text"] == "“ＡＢ，\r\n  Straße。”"
    assert (found["line_start"], found["line_end"]) == (2, 3)
    assert _find(s, "s", normalized=True, **options)["total"] == 1
    assert _find(s, "aa", normalized=True, **options)["total"] == 2
    assert _find(s, "AA", **options)["total"] == 1


def test_hit_paging_preserves_overlaps_and_rejects_scope_or_version_drift(scoped):
    s = scoped
    _add(s, "A" * 52 + "。")
    other = _add(s, "原来没有匹配的文件。", "对照.txt")
    assert not s.engine.sync_primary().errors
    cursor, hits, cursors = None, [], set()
    for i in range(100):
        budget = (1024, 1800, 4096)[i % 3]
        data = _find(s, "AAA", cursor=cursor, max_bytes=budget)
        assert data["offset"] == len(hits) and data["total"] == 50
        assert reading.size(data) + 64 <= budget and not data["partial"]
        hits.extend(data["hits"])
        cursor = data["next_cursor"]
        if cursor is None:
            break
        assert cursor not in cursors
        cursors.add(cursor)
    assert cursor is None and cursors and [h["start"] for h in hits] == list(range(50))
    cursor = next(iter(cursors))
    for query, args in [("AA", {}), ("AAA", {"normalized": True}), ("AAA", {"doc_filter": "记录"})]:
        with pytest.raises(InputProblem):
            _find(s, query, cursor=cursor, **args)
    with pytest.raises(InputProblem):
        _find(s, "AAA", cursor=cursor.split(":")[0] + ":0")
    other.write_text("本次也没有命中。", encoding="utf8")
    assert not s.engine.sync_primary().errors
    with pytest.raises(InputProblem):
        _find(s, "AAA", cursor=cursor)
    new = _find(s, "AAA", max_bytes=1024)["next_cursor"]
    with s.db._lock, s.db._conn:
        s.db._invalidate_research(s.project)
    with pytest.raises(InputProblem):
        _find(s, "AAA", cursor=new)
    with pytest.raises(InputProblem):
        _find(Scope(s.engine, s.core, s.index, s.project), "AAA", cursor=new)


def test_utterance_time_speaker_filters_and_publication(scoped):
    s = scoped
    _, metadata, turns = write(
        s.core, "受访者甲 00:00:10 参加甲组\n受访者乙 00:00:20 第二组没有参加\n"
        "受访者甲 00:00:30 参加丙组\n受访者甲：参加丁组", "发言.docx"
    )
    _, version = draft(s.core, "校对.txt", "新地名")
    assert not s.engine.sync_primary().errors
    assert not _find(s, "新地名")["total"]
    confirm(s, metadata)
    confirm(s, version)
    assert _find(s, "新地名")["hits"][0]["edition"] == "confirmed"
    assert _find(s, "清合社区", edition="original")["total"] == 1
    assert not _find(s, "清合社区")["total"]
    for edition in ("confirmed", "original", "auto"):
        data = _find(s, "参加", speaker="受访者甲", start_time="00:10", end_time="00:00:30",
                     edition=edition, doc_filter="发言")
        hit, = data["hits"]
        assert data["partial"] and data["unknown_segments"] == 1
        assert hit["time"] == "00:00:10" and hit["speaker"] == "受访者甲"
        assert hit["start"] == 0 and hit["segment_id"] == turns[0]["id"]
        assert hit["context"] == "参加甲组"
        assert _find(s, "参加", speaker="受访者甲", edition=edition)["total"] == 3
        assert not _find(s, "甲组第二组", normalized=True, edition=edition)["total"]
    cursor = _find(s, "参加", max_bytes=1024)["next_cursor"]
    assert cursor
    s.core.handle("unconfirm", metadata)
    with pytest.raises(InputProblem):
        _find(s, "参加", cursor=cursor)
    assert not _find(s, "参加", edition="confirmed")["total"]


def test_word_body_table_and_no_personal_notes(scoped):
    s = scoped
    doc = Document()
    p = doc.add_paragraph("试行")
    if hasattr(doc, "add_comment"):
        doc.add_comment(p.runs, text="绝密批注", author="甲")
    doc.add_paragraph("决定")
    table = doc.add_table(rows=2, cols=1)
    table.cell(0, 0).merge(table.cell(1, 0)).text = "参加"
    doc.save(s.roots["primary"] / "纪要.docx")
    assert not s.engine.sync_primary().errors
    item, = _find(s, "试行决定", normalized=True)["hits"]
    assert item["text"] == "试行\n决定" and (item["paragraph_start"], item["paragraph_end"]) == (1, 2)
    table_hit, = _find(s, "参加")["hits"]
    assert table_hit["paragraph_start"] == 3
    assert "绝密" not in str(item) and not _find(s, "绝密")["hits"]


def test_pdf_physical_pages_saved_ocr_and_unreadable_boundaries(scoped, monkeypatch):
    s = scoped
    path = s.roots["theory"] / "一册.pdf"
    with pymupdf.open() as doc:
        for body in ["Field code ABC", "123 final", "", "", "Last line"]:
            page = doc.new_page()
            if body:
                page.insert_text((30, 40), body)
        doc.save(path)
    assert not s.engine.sync_theory().errors
    version = s.catalog("theory").inspect(path.name)["source_version"]
    saved = dict(hash=version, texts={"3": "已保存的补扫"}, drafts={"4": "未确认草稿"})
    monkeypatch.setattr(s.db, "page_ocr_record", lambda *_: json.dumps(saved))
    assert not _find(s, "ABC123", "theory")["hits"]
    data = _find(s, "ABC123", "theory", normalized=True)
    h, = data["hits"]
    assert (h["page_start"], h["page_end"], h["text"]) == (1, 2, "ABC\n123")
    assert data["partial"] and data["missing_pages"] == [{"relative_path": path.name, "page": 4}]
    assert not _find(s, "未确认草稿", "theory")["total"]
    assert not _find(s, "补扫Last", "theory", normalized=True)["hits"]
    supplement, = _find(s, "补扫", "theory")["hits"]
    assert supplement["page_start"] == 3 and supplement["page_check"]
    saved["hash"] = "outdated"
    stale = _find(s, "补扫", "theory")
    assert stale["missing_page_count"] == 2 and not stale["hits"]


def test_unread_is_paginated_and_counts_are_never_assumed_complete(scoped):
    s = scoped
    original = _add(s, "过期资料开头")
    assert not s.engine.sync_primary().errors
    original.write_text("过期资料换件", encoding="utf8")
    for n in range(21):
        _add(s, "尚未同步的内容", f"未索引{n}.txt")
    skipped, cursor = [], None
    for _ in range(30):
        data = _find(s, "资料", cursor=cursor, max_bytes=1024)
        assert data["partial"] and data["unread_count"] == 22 and not data["hits"]
        assert data["scanned"] == 0 and "换件" not in str(data) and "尚未同步的内容" not in str(data)
        skipped.extend(row["relative_path"] for row in data["unread"])
        cursor = data["next_cursor"]
        if not cursor:
            break
    assert len(skipped) == len(set(skipped)) == 22 and not cursor


@pytest.mark.parametrize("bad", [
    dict(query=" "), dict(query="x" * 4097), dict(start_time="03:61"), dict(start_time=True),
    dict(start_time="00:30", end_time="00:20"), dict(max_bytes=True), dict(normalized="yes"),
    dict(edition="draft"), dict(cursor=True), dict(topic="越界"),
])
def test_invalid_params_rejected_before_reading(scoped, bad):
    with pytest.raises(InputProblem):
        literal.search(scoped.catalog("primary"), **({"query": "文字"} | bad))


def test_filter_before_reading_transcript_json_and_fail_closed_on_revocation(scoped, monkeypatch):
    s = scoped
    _add(s, "原文", "甲组/一.txt")
    assert not s.engine.sync_primary().errors
    _add(s, "[]", "甲组/不在范围.json")
    _add(s, "[]", "乙组/一.json")
    monkeypatch.setattr(literal.parsers, "is_indexable_file",
                        lambda _: pytest.fail("out of scope JSON read"))
    assert _find(s, "原文", sub_kb="甲组", doc_filter="一")["total"] == 1
    original = literal._read

    def revoke(*args):
        result = original(*args)
        with s.db._lock, s.db._conn:
            s.db._invalidate_research(s.project)
        return result

    monkeypatch.setattr(literal, "_read", revoke)
    with pytest.raises(InputProblem, match="授权"):
        _find(s, "原文", sub_kb="甲组", doc_filter="一")


def test_ocr_page_markers_are_not_evidence(scoped):
    s = scoped
    path = s.roots["theory"] / "档案.pdf"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((30, 40), "Archive")
        doc.save(path)
    _add(s, "## [原文页码 p.1]\nArchive\n", "档案.ocr.md", "theory")
    assert not s.engine.sync_theory().errors
    result = _find(s, "Archive", "theory")
    assert result["sources"] == 1 and result["files"] == result["total"] == 2
    side, = [h for h in result["hits"] if h["relative_path"].endswith(".md")]
    assert side["page_start"] == 1 and side["line_start"] == 2 and side["page_check"]
    assert not _find(s, "原文页码", "theory")["hits"]


@pytest.mark.parametrize("as_notes", [True, False])
def test_confirmed_body_selected_independent_of_subfolder_or_raw_index(scoped, as_notes):
    from tests.test_review_batch import draft
    from tests.test_research_verification import confirm

    rel = "田野笔记/甲稿.txt" if as_notes else "访谈资料/甲稿.txt"
    _, ref = draft(scoped.core, rel, "校正社区")
    if as_notes:
        assert not scoped.engine.sync_primary().errors
    confirm(scoped, ref)
    for edition in ("confirmed", "auto"):
        assert _find(scoped, "清合社区", edition=edition)["total"] == 0
        correct = _find(scoped, "校正社区", edition=edition)
        assert correct["total"] == 1 and correct["hits"][0]["edition"] == "confirmed"
        assert not _find(scoped, "校正社区", edition=edition, sub_kb="其他目录")["hits"]
        assert not _find(scoped, "校正社区", edition=edition, doc_filter="另外")["hits"]
    with scoped.index.store._lock, scoped.index.store._conn:
        scoped.index.store._conn.execute("DELETE FROM chunks_fts")
    pending = _find(scoped, "校正社区", edition="confirmed")
    assert not pending["hits"] and pending["partial"] and pending["unread_count"] == 1
