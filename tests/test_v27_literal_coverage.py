"""Synthetic R1 truth sets, paged coverage and live authority checks."""
from __future__ import annotations

import pytest

from paper_rag.feedback import InputProblem
from paper_rag.research import literal, reading
from paper_rag.research.catalog import Scope
from scripts.benchmark_literal_pages import run
from tests.test_research_scope import scoped as scoped
from tests.test_research_verification import confirm
from tests.test_review_core import review as review
from tests.test_review_core import write
from tests.test_v27_literal import _add, _find


def test_long_manuscript_offsets_and_read_accounting():
    # The two handlers read the same originals. The expected offsets are
    # recorded as the fixture is written, never taken from a search result.
    report = run(spacing=256, budget=9700)
    assert len(report["results"]) == 8
    for row in report["results"]:
        fixture = report["fixtures"][row["count"]]
        assert row["positions"] == fixture["expected"]
        assert len({tuple(p) for p in row["positions"]}) == row["count"]
        pages = row["pages"]
        assert len(pages) > 1 and pages[0]["more"] and not pages[-1]["more"]
        assert row["first_ms"] == pages[0]["elapsed_ms"] >= 0
        assert row["last_ms"] == pages[-1]["elapsed_ms"] >= 0
        for page in pages:
            assert page["scope_checks"] >= 2 and page["source_bytes_read"] >= fixture["bytes"]
            # Every page still checks the source bytes above. A second
            # full match pass over an unchanged document is now a regression.
            assert page["scans"] in (0, 1)
            assert page["scanned_chars"] == page["scans"] * fixture["chars"]
        assert sum(p["scans"] for p in pages[1:]) == 0
        if row["connection"] == "general":
            assert pages[0]["scans"] == 1


@pytest.mark.parametrize("gap", [True, False])
def test_partial_and_next_page_are_independent(scoped, gap):
    name = "复印件.ocr.md"
    second_page = 3 if gap else 2
    body = f"## [原文页码 p.1]\nAA AA AA\n## [原文页码 p.{second_page}]\nAA"
    _add(scoped, body, name, "theory")
    assert not scoped.engine.sync_theory().errors
    if gap:
        _add(scoped, "未授权作为命中依据的未同步正文 AA", "新稿.txt", "theory")
    pages, cursor = [], None
    for _ in range(8):
        data = _find(scoped, "AA", kb="theory", max_bytes=1024, cursor=cursor)
        assert reading.size(data) <= 1024 and data["scanned"] == 1 and data["total"] == 4
        assert data["partial"] is gap and data["missing_page_count"] == data["unread_count"] == int(gap)
        assert not data["unknown_segments"] and "未同步正文" not in str(data)
        pages.append(data)
        cursor = data["next_cursor"]
        if not cursor:
            break
    assert len(pages) > 1 and pages[0]["next_cursor"] and not cursor
    assert [hit["page_start"] for p in pages for hit in p["hits"]] == [1, 1, 1, second_page]
    assert [r for p in pages for r in p["missing_pages"]] == (
        [{"relative_path": name, "page": 2}] if gap else []
    )
    assert [r["relative_path"] for p in pages for r in p["unread"]] == (["新稿.txt"] if gap else [])


@pytest.mark.parametrize("edition", ["original", "confirmed"])
def test_unresolved_turns_page_without_contents_or_guessed_times(scoped, edition):
    path, ref, _ = write(
        scoped.core, "匿名秘密\n受访者甲 00:00:10 轮值\n受访者甲 00:00:08 倒序秘密\n"
        "受访者甲：缺时秘密\n受访者甲 00:99:01 错时秘密\n受访者乙：乙秘密\n"
        "00:00:18\n无名秘密\n00:00:30\n界外秘密",
    )
    assert not scoped.engine.sync_primary().errors
    if edition == "confirmed":
        confirm(scoped, ref)
    opts = dict(edition=edition, start_time="00:10", end_time="00:30", speaker="受访者甲")
    rows, hits, cursor = [], [], None
    for _ in range(8):
        data = _find(scoped, "轮值", max_bytes=1024, cursor=cursor, **opts)
        assert data["partial"] and data["unknown_segments"] == 5
        assert not data["unread_count"] and not data["missing_page_count"]
        assert data["offset"] == len(hits) and data["total"] == 1 and reading.size(data) <= 1024
        assert "秘密" not in str(data)
        rows.extend(data["unknown_ranges"])
        hits.extend(data["hits"])
        cursor = data["next_cursor"]
        if not cursor:
            break
    assert not cursor and len(hits) == 1 and hits[0]["time"] == "00:00:10"
    assert [(r["segment_id"], r["location"], r["time"], r["reason"]) for r in rows] == [
        ("S000001", "L1", None, "缺少发言人、缺少起始时码"),
        ("S000003", "L3", None, "时码有误"),
        ("S000004", "L4", None, "缺少起始时码"),
        ("S000005", "L5", None, "时码有误"),
        ("S000007", "L7-L8", "00:00:18", "缺少发言人"),
    ]
    for row in rows:
        assert row["relative_path"] == path.name and row["edition"] == edition
        assert row["revision"] == hits[0]["revision"] and "text" not in row
        assert row["requested_start"] == "00:00:10" and row["requested_end"] == "00:00:30"
    no_match = _find(scoped, "不存在", start_time="00:10", edition=edition)
    assert no_match["partial"] and not no_match["next_cursor"] and not no_match["total"]
    assert all(r["requested_end"] is None for r in no_match["unknown_ranges"])


def test_cursor_rechecks_project_revision_and_revocation(scoped, monkeypatch):
    body = "同号编号 " * 40
    path = _add(scoped, body)
    (scoped.engine.config.primary_dir / "乙" / path.name).write_bytes(body.encode())
    assert not scoped.engine.sync_primary().errors
    other = Scope(scoped.engine, scoped.core, scoped.index, "乙")
    opts = dict(normalized=True, max_bytes=1500)
    cursor = _find(scoped, "编号", **opts)["next_cursor"]
    assert cursor
    with pytest.raises(InputProblem, match="第一页"):
        _find(other, "编号", cursor=cursor, **opts)
    path.write_bytes(body.replace("同号", "新稿").encode())
    assert not scoped.engine.sync_primary().errors
    with pytest.raises(InputProblem, match="第一页"):
        _find(scoped, "编号", cursor=cursor, **opts)
    cursor = _find(scoped, "编号", **opts)["next_cursor"]
    with scoped.db._lock, scoped.db._conn:
        scoped.db._invalidate_research(scoped.project)
    with monkeypatch.context() as guard:
        guard.setattr(literal, "_read", lambda *_: pytest.fail("Read after revocation"))
        with pytest.raises(InputProblem, match="授权"):
            _find(scoped, "编号", cursor=cursor, **opts)
    new_scope = Scope(scoped.engine, scoped.core, scoped.index, scoped.project)
    with pytest.raises(InputProblem, match="第一页"):
        _find(new_scope, "编号", cursor=cursor, **opts)


def test_long_normalized_runs_match_single_character_folding():
    # Include ideographic space, CRLF, punctuation, ASCII controls and Han
    # boundaries. A source span must survive a change in folding strategy.
    text = ("\u3400\u4dbf\u4e00\u9fff“”‘’，。！？：；、　《》【】" + "".join(map(chr, range(128)))) * 4
    expected = [(c, i) for i, source in enumerate(text) for c in literal._fold(source)[0]]
    folded, origins, ends = literal._fold(text)
    assert not ends and list(zip(folded, origins, strict=True)) == expected
    prefix = "甲" * 300
    for suffix, query in [("AA，\r\n甲", "aa,甲"), ("CAFÉ", "café"), ("Cafe\u0301", "café"),
                          ("ＡＢＣ", "abc"), ("Straße", "strasse")]:
        assert list(literal._matches(prefix + suffix, query, True)) == [(300, 300 + len(suffix))]
    assert list(literal._matches(prefix + "AAA", "aa", True)) == [(300, 302), (301, 303)]
