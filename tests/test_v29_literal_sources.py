"""Per-file expansion and cache invalidation on a completely isolated library."""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from docx import Document

from paper_rag.feedback import InputProblem
from paper_rag.research import literal, literal_cache, reading
from paper_rag.research.catalog import Scope
from tests.test_backup import library as library
from tests.test_evidence_workbench import Studio
from tests.test_rag_pipeline import _make_text_pdf
from tests.test_research_notebook import connection
from tests.test_research_scope import scoped as scoped
from tests.test_research_verification import confirm
from tests.test_review_core import review as review
from tests.test_review_core import write
from tests.test_v27_compact_delivery import _isolated, _tools
from tests.test_v27_compact_delivery import project as project
from tests.test_v27_literal import _add, _find

CONFLICT = "2023年开始夜航办理。2024年未启动夜航。终审更正：夜航申请已经撤回。"


def read_all(fn, term, *, max_bytes=1600, **params):
    cursor, values, pages = None, [], []
    for _ in range(100):
        data = fn(query=term, mode="literal", max_bytes=max_bytes, cursor=cursor, **params)
        if isinstance(data, str):
            data = json.loads(data)
        assert not data.get("error"), data
        assert reading.size(data) <= max_bytes
        assert data["offset"] == len(values)
        if "literal_view" in data:
            assert data["delivered_count"] == len(data["hits"])
        values.extend(data["hits"])
        pages.append(data)
        cursor = data["next_cursor"]
        if not cursor:
            assert len(values) == data["total"]
            return values, pages
    pytest.fail("non-advancing literal view")


@pytest.mark.parametrize("kb", ["primary", "theory"])
def test_sources_byte_cursor_duplicates_correction_and_narrow_expansion(tmp_path, project, kb):
    with _isolated(tmp_path) as e:
        root = e.config.primary_dir / "Alpha"
        root.mkdir()
        target = root if kb == "primary" else e.config.theory_dir
        for n in range(6):
            (target / f"说明{n}.txt").write_text(CONFLICT + str(n // 2), "utf8")
        (e.config.primary_dir / "Beta").mkdir()
        (e.config.primary_dir / "Beta" / "同名.txt").write_text("夜航的其他项目", "utf8")
        assert not e.sync_primary().errors and not e.sync_theory().errors
        options = {"project": "Alpha"} if kb == "primary" else {}
        search = _tools(project)["search_" + kb]
        leads, pages = read_all(search, "夜航", literal_view="sources", **options)
        assert len(pages) > 1 and len(leads) == 6
        assert all((p["sources"], p["files"], p["position_count"]) == (3, 6, 18) for p in pages)
        assert len({r["source_group"] for r in leads}) == 3
        assert len({r["literal_source"] for r in leads}) == 6
        assert "其他项目" not in str(pages)
        for lead in leads:
            assert lead["occurrences"] == 3
            assert lead["context"] == "终审更正：夜航申请已经撤回。"
            assert "更正或撤回" in lead["signals"]
            assert {s["signal"] for s in lead["other_signals"]} >= {"时间", "否定或限定"}
            hits, detail = read_all(search, "夜航", literal_source=lead["literal_source"], **options)
            assert len(hits) == 3 and all(d["scanned"] == 1 for d in detail)
            assert all(r["relative_path"] == lead["relative_path"] for r in hits)
            assert [r["start"] for r in hits] == [
                i for i in range(len(CONFLICT)) if CONFLICT.startswith("夜航", i)
            ]
        bad = json.loads(search(query="夜航", mode="literal", cursor=pages[0]["next_cursor"], **options))
        assert not bad["ok"] and "hits" not in bad
        small = json.loads(
            search(query="夜航", mode="literal", literal_view="sources", max_bytes=1024, **options)
        )
        assert reading.size(small) <= 1024
        assert "更正" in small["hits"][0]["context"]
        for arg in ({"literal_view": "sources"}, {"literal_source": leads[0]["literal_source"]}):
            res = json.loads(search(query="夜航", mode="keyword", **arg, **options))
            assert not res["ok"] and "literal" in res["error"]


def test_overlaps_folded_boundaries_and_eviction(scoped, monkeypatch):
    s = scoped
    path = _add(s, "原文\r\nAAAAA\r\n夜 航。\r\n", "原文.txt", "theory")
    assert not s.engine.sync_theory().errors
    cache = s.engine.literal_cache
    hits = []
    for _ in range(2):
        info = _find(s, "aa", "theory", normalized=True, literal_view="sources")
        assert info["position_count"] == 4
        token = info["hits"][0]["literal_source"]
        hits.append(_find(s, "aa", "theory", normalized=True, literal_source=token))
        assert [r["start"] for r in hits[-1]["hits"]] == [4, 5, 6, 7]
        cache.clear()
    assert hits[0] == hits[1]
    stored = path.stat()
    path.write_text("原文\r\nBBBBB\r\n夜 航。\r\n", encoding="utf8", newline="")
    os.utime(path, ns=(stored.st_atime_ns, stored.st_mtime_ns))
    with pytest.raises(InputProblem):
        _find(s, "aa", "theory", normalized=True, literal_source=token)
    assert not s.engine.sync_theory().errors
    assert not _find(s, "aa", "theory", normalized=True)["total"]
    # Disabling storage must yield exactly the same source coordinates.
    opts = dict(kb="theory", normalized=True, literal_view="sources")
    baseline = _find(s, "夜航", **opts)
    monkeypatch.setattr(cache.parsed, "limit", 0)
    monkeypatch.setattr(cache.offsets, "limit", 0)
    cache.clear()
    assert baseline == _find(s, "夜航", **opts)
    assert cache.parsed.used == cache.offsets.used == 0


def test_no_authority_reuse_by_token_or_cache(scoped, monkeypatch):
    s = scoped
    _add(s, CONFLICT, "本组/简报.txt")
    _add(s, "夜航　未授权文档。", "邻组/另一篇.txt")
    alternate = s.engine.config.primary_dir / "乙"
    (alternate / "同名.txt").write_text("没有授权的夜航材料。", "utf8")
    assert not s.engine.sync_primary().errors
    opts = dict(sub_kb="本组")
    overview = _find(s, "夜航", literal_view="sources", **opts)
    token = overview["hits"][0]["literal_source"]
    assert "未授权" not in str(overview)
    with monkeypatch.context() as check:
        check.setattr(literal, "compute_file_sha256", lambda *_: pytest.fail("expanded broader scope"))
        for different in (
            dict(sub_kb="邻组"),
            dict(edition="original", **opts),
            dict(doc_filter="简报", **opts),
            dict(normalized=True, **opts),
            {},
            dict(exclude_drafts=True, **opts),
        ):
            with pytest.raises(InputProblem):
                _find(s, "夜航", literal_source=token, **different)
        with pytest.raises(InputProblem):
            _find(s, "另一问", literal_source=token, **opts)
        with pytest.raises(InputProblem):
            _find(Scope(s.engine, s.core, s.index, "乙"), "夜航", literal_source=token, **opts)
    s.db.upsert_annotation(kb="primary", project=s.project, relative_path="本组/简报.txt", tags=["作者旧稿"])
    with pytest.raises(InputProblem):
        _find(s, "夜航", literal_source=token, **opts)
    assert not _find(s, "夜航", exclude_drafts=True, literal_view="sources", **opts)["files"]
    fresh = _find(s, "夜航", literal_view="sources", **opts)["hits"][0]
    assert fresh["source_tier"] == "working_draft" and fresh["literal_source"] != token
    with s.db._lock, s.db._conn:
        s.db._invalidate_research(s.project)
    with pytest.raises(InputProblem, match="授权"):
        _find(s, "夜航", literal_source=fresh["literal_source"], **opts)


def test_expansion_honors_time_edition_and_withdrawal(scoped):
    s = scoped
    path, scope, _ = write(
        s.core,
        "甲 00:00:02 夜航会开。\n乙 00:00:05 夜航有保密说明。\n甲 00:00:08 取消夜航。\n甲：夜航时间不详。",
        "问答.txt",
    )
    assert not s.engine.sync_primary().errors
    confirm(s, scope)
    params = dict(start_time="00:00:01", end_time="00:00:10", speaker="甲")
    result = _find(s, "夜航", literal_view="sources", **params)
    (first,) = result["hits"]
    assert result["partial"] and result["unknown_segments"] == 1
    assert first["edition"] == "confirmed" and first["occurrences"] == 2
    assert "保密" not in str(result)
    positions = _find(s, "夜航", literal_source=first["literal_source"], **params)
    assert [e["time"] for e in positions["hits"]] == ["00:00:02", "00:00:08"]
    s.core.handle("unconfirm", scope)
    with pytest.raises(InputProblem):
        _find(s, "夜航", literal_source=first["literal_source"], **params)
    assert _find(s, "夜航", literal_view="sources", **params)["hits"][0]["edition"] == "original"


def test_pdf_reuse_and_changed_ocr_coverage(scoped, monkeypatch):
    s = scoped
    root = s.roots["theory"]
    path = root / "期刊.pdf"
    _make_text_pdf(
        path, ["This is a complete native document line. QH-71", "", "Another complete line QH-71"]
    )
    assert not s.engine.sync_theory().errors
    info = s.catalog("theory").inspect(path.name)
    raw = {"hash": info["source_version"], "texts": {}, "drafts": {"2": "保密草稿 QH-71"}}
    monkeypatch.setattr(s.db, "page_ocr_record", lambda *_: json.dumps(raw))
    count = [0]
    actual = literal._pdf

    def measure(*a, **kw):
        count[0] += 1
        return actual(*a, **kw)

    monkeypatch.setattr(literal, "_pdf", measure)
    args = dict(kb="theory", literal_view="sources")
    first = _find(s, "QH-71", **args)
    assert first["position_count"] == 2 and first["partial"]
    assert "保密" not in str(first)
    token = first["hits"][0]["literal_source"]
    assert _find(s, "QH-71", "theory", literal_source=token)["total"] == 2
    assert _find(s, "document", "theory")["total"] == 1
    assert count[0] == 1
    raw["texts"] = {"2": "核过 QH-71"}
    assert _find(s, "QH-71", **args)["position_count"] == 3 and count[0] == 2
    with pytest.raises(InputProblem):
        _find(s, "QH-71", "theory", literal_source=token)


def test_unknown_coverage_is_not_a_clean_zero(scoped):
    s = scoped
    _add(s, "## [原文页码 p.1]\n有船\n## [原文页码 p.9]\n停航\n", "志书.ocr.md", "theory")
    assert not s.engine.sync_theory().errors
    result = _find(
        s, "有船停航", "theory", normalized=True, literal_view="sources", expand_missing_pages=True
    )
    assert result["empty_reason"] == "not_fully_read" and result["partial"]
    assert not result["position_count"] and result["missing_page_count"] == 7


def test_parallel_word_and_text_views_never_share_a_filter(scoped):
    s = scoped
    doc = Document()
    doc.add_paragraph("河道整治。")
    doc.add_table(rows=1, cols=2).cell(0, 1).text = "整治班次三次。"
    doc.save(s.roots["theory"] / "材料.docx")
    _add(s, "仅在这里出现。整治。", "观察.txt", "theory")
    assert not s.engine.sync_theory().errors

    def run(i):
        word, expected = ("材料", 2) if i % 2 else ("观察", 1)
        result = _find(s, "整治", "theory", literal_view="sources", doc_filter=word)
        assert result["position_count"] == expected
        (hit,) = result["hits"]
        assert hit["relative_path"].startswith(word) and hit["occurrences"] == expected

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(run, range(16)))


def test_bounded_cache_and_expiry(monkeypatch):
    now = [1]
    monkeypatch.setattr(literal_cache, "time", type("Clock", (), {"monotonic": lambda: now[0]}))
    memo = literal_cache.MemoryWindow(1800, entries=3, lifetime=60)
    for i in range(10):
        memo.put(str(i), i, 200)
        assert memo.used <= memo.limit
    assert memo.get("0") is None and memo.get("9") == 9
    now[0] += 61
    assert memo.get("9") is None and memo.used == 0


def test_authorized_overview_only_receipts_for_returned_context(library):
    engine, client, _ = library
    root = engine.config.primary_dir / "Alpha"
    body = CONFLICT + "本句不得被算作助手已读。"
    (root / "声明.txt").write_text(body, "utf8")
    assert not engine.sync_primary().errors
    studio = Studio(client, engine.config)
    book = studio.call("research/create", title="回执")["id"]
    call = connection(client, studio, book)
    opts = dict(query="夜航", mode="literal")
    data = call("search_primary", **opts, literal_view="sources")
    (hit,) = data["hits"]
    assert hit["occurrences"] == 3 and "不得被算作" not in str(data)
    payload = engine.studio_store._conn.execute(
        "SELECT payload FROM research_entries WHERE id=?", (data["delivery_id"],)
    ).fetchone()[0]
    (loc,) = json.loads(payload)["locations"]
    assert body[loc["offset"] : loc["offset"] + loc["length"]] == hit["context"]
    assert "夜航" not in payload
    assert call("search_primary", **opts, literal_source=hit["literal_source"])["total"] == 3
    studio.call("research/revoke")
    assert not call("search_primary", **opts, literal_source=hit["literal_source"])["authorized"]


@pytest.mark.parametrize("view", ["sources", "positions"])
def test_no_match_guidance_distinguishes_missing_folder_filter_and_unread(scoped, view):
    scoped.roots["theory"].joinpath("同名").mkdir()
    folder = scoped.roots["primary"] / "现场"
    folder.mkdir()
    opts = dict(literal_view=view, max_bytes=1024)
    wrong = _find(scoped, "航线", sub_kb="同名", **opts)
    assert wrong["empty_reason"] == "no_directory" and "理论" in wrong["next_action"]
    assert wrong["scanned"] == 0 and reading.size(wrong) <= 1024 and not wrong["partial"]
    assert _find(scoped, "航线", "theory", topic="同名", **opts)["empty_reason"] == "empty"
    assert _find(scoped, "航线", sub_kb="现场", **opts)["empty_reason"] == "empty"
    _add(scoped, "航线仍待确认", "现场/清单.txt")
    unsynced = _find(scoped, "航线", sub_kb="现场", **opts)
    assert unsynced["empty_reason"] == "not_fully_read" and unsynced["partial"]
    assert "航线仍待确认" not in str(unsynced)
    assert not scoped.engine.sync_primary().errors
    miss = _find(scoped, "航线", sub_kb="现场", doc_filter="未命名", **opts)
    assert miss["empty_reason"] == "filtered" and "doc_filter" in miss["next_action"]
    assert _find(scoped, "快艇", sub_kb="现场", **opts)["empty_reason"] == "no_match"


def test_compact_edition_preserves_clock_version_and_check_first(scoped):
    _, scope, _ = write(
        scoped.core, "受访者 00:01:30 航线开了。\n受访者 00:05:20 更正：航线未开通。", "复核.txt"
    )
    assert not scoped.engine.sync_primary().errors
    confirm(scoped, scope)
    data = _find(scoped, "航线", literal_view="sources", max_bytes=1024)
    (hit,) = data["hits"]
    assert (hit["time"], hit["edition"], hit["occurrences"]) == ("00:05:20", "confirmed", 2)
    assert "更正" in hit["context"] and "未" in hit["context"]
    assert reading.size(data) <= 1024


@pytest.mark.parametrize("timing", ["ordinary", "before", "after", "temporary"])
def test_changed_during_parser_not_held_as_durable_text(scoped, monkeypatch, timing):
    target = _add(scoped, "旧区航线。", "原件.txt", "theory")
    assert not scoped.engine.sync_theory().errors
    original = literal._extract
    before = target.stat()

    if timing != "ordinary":
        # Windows may report the creation time even after a same-size overwrite.
        # Exercise the content check on all platforms, independent of timestamp resolution.
        stat = type(target).stat

        def stable(path, *args, **kwargs):
            if path == target and kwargs.get("follow_symlinks", True):
                return before
            return stat(path, *args, **kwargs)

        monkeypatch.setattr(type(target), "stat", stable)

    def parse(*args):
        previous = original(*args) if timing == "after" else None
        target.write_text("隐私航线。", "utf8")
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
        try:
            return previous or original(*args)
        finally:
            if timing == "temporary":
                target.write_text("旧区航线。", "utf8")
                os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))

    monkeypatch.setattr(literal, "_extract", parse)
    data = _find(scoped, "航线", "theory", literal_view="sources")
    assert data["partial"] and data["unread_count"] == 1 and "隐私" not in str(data)
    assert not scoped.engine.literal_cache.parsed.used
    assert not scoped.engine.literal_cache.offsets.used


def test_cache_hit_skips_non_visible_matches_and_preserves_all_positions(scoped, monkeypatch):
    _add(scoped, "a" * 2001, "一个长段.txt", "theory")
    assert not scoped.engine.sync_theory().errors
    first = _find(scoped, "aa", "theory", max_bytes=60000)
    assert first["total"] == 2000 and first["next_cursor"]
    monkeypatch.setattr(literal, "_matches", lambda *_: pytest.fail("unnecessary match pass"))
    positions = [r["start"] for r in first["hits"]]
    count = 0
    hit = literal._Body.hit

    def record(self, *args, **kw):
        nonlocal count
        count += 1
        return hit(self, *args, **kw)

    monkeypatch.setattr(literal._Body, "hit", record)
    cursor = first["next_cursor"]
    while cursor:
        page = _find(scoped, "aa", "theory", max_bytes=60000, cursor=cursor)
        assert page["offset"] == len(positions)
        positions.extend(h["start"] for h in page["hits"])
        cursor = page["next_cursor"]
    assert positions == list(range(2000))
    assert count < 2000


def test_corrected_sentence_has_its_own_context_and_qualifiers_do_not_disappear(scoped):
    _add(
        scoped,
        "2020 ferry ran. Correction: ferry did not operate at 7.45. See schedule.",
        "first.md",
        "theory",
    )
    _add(scoped, "临时票可通行。现场拒绝办理临时票。", "second.md", "theory")
    assert not scoped.engine.sync_theory().errors
    result = _find(scoped, "ferry", "theory", literal_view="sources")
    (lead,) = result["hits"]
    assert lead["context"].strip() == "Correction: ferry did not operate at 7.45."
    assert set(lead["signals"]) == {"更正或撤回", "否定或限定"}
    assert lead["other_signals"][0]["signal"] == "时间"
    (refusal,) = _find(scoped, "临时票", "theory", literal_view="sources")["hits"]
    assert refusal["context"] == "现场拒绝办理临时票。" and refusal["signals"] == ["否定或限定"]


def test_cached_offsets_require_the_original_parsed_entry(scoped, monkeypatch):
    _add(scoped, "AAAA试题", "同一版本.txt", "theory")
    assert not scoped.engine.sync_theory().errors
    data = _find(scoped, "AA", "theory")
    cache = scoped.engine.literal_cache
    assert data["total"] == 3 and cache.offsets.used and cache.parsed.used
    cache.parsed.clear()
    calls = []
    original = literal._matches

    def record(*args):
        calls.append(1)
        return original(*args)

    monkeypatch.setattr(literal, "_matches", record)
    assert _find(scoped, "AA", "theory") == data
    assert len(calls) == 1
    assert _find(scoped, "AA", "theory") == data
    assert len(calls) == 1


@pytest.mark.parametrize("budget", [1024, 1100, 1280, 1500])
def test_minimal_overview_preserves_nearby_correction_and_unmodified_coordinates(scoped, budget):
    text = "夜航已开始。" + "前" * 120 + "终审更正：从未开展夜航" + "后" * 130 + "。"
    _add(scoped, text, "年报.txt", "theory")
    assert not scoped.engine.sync_theory().errors
    page = _find(scoped, "夜航", "theory", max_bytes=budget, literal_view="sources")
    (hit,) = page["hits"]
    assert reading.size(page) <= budget
    assert hit["excerpt"] and hit["occurrences"] == 2
    assert "更正：从未开展夜航" in hit["context"]
    assert hit["start"] == text.rindex("夜航")
    assert hit["end"] - hit["start"] == len("夜航")
    assert text[hit["context_start"] :].startswith(hit["context"])
    assert hit["context"].index("夜航") == hit["start"] - hit["context_start"]


def test_position_budget_keeps_the_closest_negation_without_an_overview(scoped):
    content = "前" * 72 + "更正：未开放夜航。" + "后" * 50
    _add(scoped, content, "档案" * 13 + ".txt", "theory")
    assert not scoped.engine.sync_theory().errors
    page = _find(scoped, "夜航", "theory", max_bytes=1024)
    (hit,) = page["hits"]
    assert reading.size(page) <= 1024 and "未开放夜航" in hit["context"]
    assert content[hit["context_start"] :].startswith(hit["context"])
