"""Compact literal, per-speaker and cross-interview results retain the alignment of the original."""

from __future__ import annotations

import json

import pytest

from paper_rag.feedback import InputProblem
from paper_rag.research import brief
from paper_rag.research.tools import Local
from tests.test_research_scope import scoped as scoped
from tests.test_research_verification import confirm
from tests.test_review_core import review as review
from tests.test_review_core import write
from tests.test_v27_compact_delivery import _isolated, _tools
from tests.test_v27_compact_delivery import kb as kb
from tests.test_v27_compact_delivery import project as project
from tests.test_v27_interviews import registry as registry
from tests.test_v27_literal import _add, _find
from tests.test_v29_brief import full_text, pages, search
from tests.test_v29_literal_sources import CONFLICT, read_all


def expanded(page):
    for row in brief.unpack_hits(page):
        if row.get("text_in_context"):
            assert "text" not in row
            row["text"] = row["context"][
                row["start"] - row["context_start"] : row["end"] - row["context_start"]
            ]
        yield row


@pytest.mark.parametrize("view", ["sources", "positions"])
def test_literal_exact_original_position_counts_scope_and_tokens(tmp_path, project, kb, view):
    with _isolated(tmp_path) as e:
        root = e.config.primary_dir / "Alpha"
        root.mkdir()
        dest = root if kb == "primary" else e.config.theory_dir
        for n in range(5):
            (dest / f"航次{n}.txt").write_text(CONFLICT + str(n // 2), "utf8")
        assert not e.sync_primary().errors and not e.sync_theory().errors
        fn = _tools(project)["search_" + kb]
        opts = dict(project="Alpha") if kb == "primary" else {}
        original, parts = read_all(fn, "夜航", literal_view=view, max_bytes=60000, **opts)
        args = dict(query="夜航", mode="literal", literal_view=view, **opts)
        for limit in (1024, 1200, 8192):
            result = list(pages(fn, args, limit))
            assert all(
                (p["files"], p["sources"], p["scanned"], p["position_count"]) == (5, 3, 5, 15) for p in result
            )
            assert all(not p["partial"] and not p["unread_count"] for p in result)
            assert sum(p["delivered_count"] for p in result) == len(original)
            actual = [r for p in result for r in expanded(p)]
            assert len(actual) == len(original)
            for h, source in zip(actual, original):
                for k in (
                    "kb",
                    "edition",
                    "layout",
                    "revision",
                    "source_group",
                    "location",
                    "text",
                    "start",
                    "end",
                    "relative_path",
                ):
                    assert h[k] == source[k]
                if limit == 8192:
                    assert h["context"] == source["context"]
                if view == "sources":
                    assert h["occurrences"] == 3 and h["literal_source"] == source["literal_source"]
                    assert "撤回" in h["context"] and "更正" in h["context"]
                    if limit == 8192:
                        assert h["other_signals"] == source["other_signals"]
                    else:
                        assert h.get("other_signals") or h.get("check_other_positions")
            if limit == 1024:
                cursor = result[0]["next_cursor"]
                assert cursor
                blocked = json.loads(fn(**args, cursor=cursor))
                assert not blocked["ok"] and "hits" not in blocked
        if view == "sources":
            detail = list(
                pages(
                    fn, dict(args, literal_view="positions", literal_source=actual[0]["literal_source"]), 1024
                )
            )
            assert all(p["scanned"] == 1 and p["position_count"] == 3 for p in detail)
            assert {r["relative_path"] for p in detail for r in expanded(p)} == {original[0]["relative_path"]}


def test_literal_long_unicode_and_ocr_boundaries(scoped):
    s = scoped
    needle = "Ａｂ😀" + "补助未发放，仍待核查。" * 9
    _add(s, "手续。" + needle + "结束。", "超长.txt")
    _add(
        s,
        "## [原文页码 p.1]\n开会\n## [原文页码 p.2]\n" + "并非通过" * 15 + "\n## [原文页码 p.8]\n待核。",
        "校核.ocr.md",
        "theory",
    )
    assert not s.engine.sync_theory().errors and not s.engine.sync_primary().errors
    page = _find(s, needle, brief=True)
    (h,) = page["hits"]
    assert h.get("text_in_context")
    (row,) = expanded(page)
    assert row["text"] == needle
    find = "开会" + "并非通过" * 14
    for expand in (True, False):
        page = _find(s, find, "theory", brief=True, normalized=True, expand_missing_pages=expand)
        assert page["partial"] and page["missing_page_count"] == 5 and page["position_count"] == 1
        (h,) = page["hits"]
        assert h["page_start"] == 1 and h["page_end"] == 2 and "原文页码" in h["context"]
        assert "原文页码" not in h["text"] and "text_in_context" not in h
        assert len(page["missing_pages"]) == (5 if expand else 1)
    missing = _find(s, "未出现", kb="theory", brief=True)
    assert (
        missing["partial"] and missing["empty_reason"] == "not_fully_read" and not missing["position_count"]
    )


def test_confirmed_speaker_time_filtered_positions_and_revocation(scoped):
    s = scoped
    path, scope, _ = write(
        s.core,
        "甲 00:00:01 登记夜航许可。\n乙 00:00:05 内部谈话不纳入。\n甲 00:00:09 已撤销夜航许可。\n甲：夜航时间未定。",
    )
    assert not s.engine.sync_primary().errors
    confirm(s, scope)
    reader = Local(s, write=False)

    def call(**opts):
        return reader("search_primary", dict(query="夜航", speaker="甲", detail="brief", **opts))

    args = dict(mode="literal", start_time="00:00:00", end_time="00:00:11")
    part = call(literal_view="sources", **args)
    assert part["partial"] and part["unknown_segments"] == 1 and part["position_count"] == 2
    (row,) = expanded(part)
    assert row["review_version"] and row["edition"] == "confirmed" and "内部谈话" not in str(part)
    details = call(literal_source=row["literal_source"], **args)
    assert len(details["hits"]) == 2 and all(h.get("segment_id") for h in details["hits"])
    results = call(mode="keyword", rerank=False, edition="confirmed")
    assert (
        "登记夜航" in full_text([results])
        and "已撤销" in full_text([results])
        and "内部谈话" not in str(results)
    )
    assert all(r["speaker_filtered"] and r["segment_id"] for r in results["hits"])
    assert all(r["edition"] == "confirmed" and r["review_version"] for r in expanded(results))
    with s.db._lock, s.db._conn:
        s.db._invalidate_research(s.project)
    with pytest.raises(InputProblem):
        call(literal_source=row["literal_source"], **args)


def test_original_speaker_omits_other_voice_and_keeps_unstitched_coordinates(scoped):
    s = scoped
    path, _, _ = write(
        s.core, "甲 00:00:01 早班轮渡通过。\n乙 00:00:05 乙的私人限定。\n甲 00:00:08 早班轮渡未实际通航。"
    )
    assert not s.engine.sync_primary().errors
    args = dict(query="早班轮渡", mode="keyword", rerank=False, detail="brief", edition="original")
    result = Local(s)("search_primary", dict(args, speaker="甲"))
    text = full_text([result])
    assert "未实际通航" in text and "通过" in text and "乙的私人" not in str(result)
    assert sum(len(h["segments"]) for h in result["hits"]) >= 2
    for r in result["hits"]:
        pieces = r["segments"]
        assert all(i + len(t) < j for (i, t), (j, _) in zip(pieces, pieces[1:]))


@pytest.mark.parametrize("limit", [1024, 1620, 8192])
def test_interview_support_counter_evidence_and_visibility(registry, project, limit):
    fn = registry[project]
    args = search("primary", query="轮值员与保管员", top_k=2, cross_interview=True)
    result = list(pages(fn, args, limit))
    actual = full_text(result)
    assert "排班表没改动" in actual and "撤回了旧排班表" in actual
    assert "补充判断" not in str(result) and "不在本项目" not in str(result)
    assert {r["relative_path"] for p in result for r in expanded(p)} == {"轮值员访谈.txt", "保管员访谈.txt"}
    for p in result:
        interview = p["interview"]
        text = full_text([p])
        assert interview["not_visible"] == [
            i + 1 for i, q in enumerate(interview["queries"]) if q not in text
        ]
    assert sum(p["delivered_count"] for p in result) == 2


def test_brief_draft_and_role_no_implicit_widening(tmp_path, project):
    with _isolated(tmp_path) as e:
        folder = e.config.primary_dir / "Alpha" / "05_阶段学术成果"
        folder.mkdir(parents=True)
        (folder / "旧稿.md").write_text("杜撰的开航引文。", "utf8")
        assert not e.sync_primary().errors
        fn = _tools(project)["search_primary"]
        for args in (search("primary", query="开航"), dict(query="开航", project="Alpha", mode="literal")):
            if args["mode"] == "literal":
                # A verbatim inventory includes drafts by default, always labelled.
                default = list(pages(fn, args))
                assert default[0]["working_draft_sources"] == 1
                args["exclude_drafts"] = True
            hidden = list(pages(fn, args))
            assert not hidden[0]["hits"] and hidden[0]["excluded_drafts"] == 1
            assert hidden[0]["empty_reason"] == "filtered"
            assert "杜撰" not in str(hidden)
            shown = list(pages(fn, dict(args, exclude_drafts=False)))
            (h,) = expanded(shown[0])
            assert h["source_tier"] == "working_draft" and h["source_notice"] and "杜撰" in str(h)
        if not project:
            assert not json.loads(fn(detail="brief", query="开航"))["ok"]


def test_proofread_word_minimum_budget_withdrawal_and_source_picker(scoped):
    s = scoped
    name = "2024年春季的第一次现场访谈文字稿.docx"
    path, scope, _ = write(
        s.core,
        "说话人 1 00:00:01\n夜航许可已经回收，后续未发船。\n说话人 2 00:01:01\n我只看到那一张夜航许可。",
        name,
    )
    assert not s.engine.sync_primary().errors
    confirm(s, scope)
    for view in ("sources", "positions"):
        result = _find(s, "夜航许可", literal_view=view, brief=True, max_bytes=1024)
        row = next(expanded(result))
        assert row["edition"] == "confirmed" and row["review_version"] and row["layout"]
        assert row["time"] == "00:00:01" and row["location"].startswith("¶")
        assert row["speaker"] == "说话人 1" and "未发船" in row["context"]
        assert result["position_count"] == 2 and row["relative_path"] == name
    path.write_bytes(b"replaced original")
    with pytest.raises(InputProblem):
        _find(s, "夜航许可", brief=True, cursor=result["next_cursor"])


def test_confirmed_long_turn_additional_slices_expire_after_republication(scoped):
    from tests.test_v29_decisions import add, proposal
    from tests.test_review_core import apply

    s = scoped
    f, scope, turns = write(
        s.core,
        "说话人 1 00:01:16\n新街开工初报。" + "道路施工另存档案。" * 150 + "秋季复核，南门道路未能开工。",
    )
    original = f.read_bytes()
    assert not s.engine.sync_primary().errors
    confirm(s, scope)

    def fn(**args):
        return Local(s, write=False)("search_primary", args)

    params = dict(
        mode="keyword",
        rerank=False,
        queries=["新街开工", "南门道路"],
        group_by_source=True,
        top_k=1,
        edition="confirmed",
    )
    parts = list(pages(fn, params, 1500))
    assert len(parts) >= 2 and parts[0]["next_cursor"]
    hits = [h for p in parts for h in expanded(p)]
    assert len({r["chunk_index"] for r in hits}) >= 2
    assert {h["segment_id"] for h in hits} == {turns[0]["id"]}
    assert len({h["review_version"] for h in hits}) == 1
    assert all(h["edition"] == "confirmed" for h in hits)
    assert "未能开工" in full_text(parts)
    add(s.core, scope, proposal(turns[0], "南门", "南闸"))
    item = s.core.handle("open", scope)["proposals"][0]
    apply(s.core, scope, item)
    confirm(s, scope)
    with pytest.raises(InputProblem):
        fn(**params, detail="brief", cursor=parts[0]["next_cursor"])
    updated = list(pages(fn, dict(params, queries=["新街开工", "南闸道路"])))
    assert "南闸道路" in full_text(updated) and "南门道路" not in full_text(updated)
    assert f.read_bytes() == original


@pytest.mark.parametrize("project_scoped", [False, True])
def test_weak_unranked_neighbour_has_reread_pointer_but_denial_is_delivered(tmp_path, project_scoped):
    from tests.test_v27_compact_delivery import _read

    with _isolated(tmp_path) as e:
        root = e.config.primary_dir / "Alpha"
        root.mkdir()
        folder = e.config.theory_dir
        # Force a new chunk at a paragraph boundary.
        start = "海峡奖学金试行办法。" + "办理清单另行归档。" * 55
        content = "统计口径由本组另行制定。" + "相关事项登记在册。" * 34
        for name, more in [("旁注", ""), ("回收", "实际并未执行。")]:
            (folder / (name + ".md")).write_text(start + "\n\n" + content + more, "utf8")
        assert not e.sync_theory().errors
        tools = _tools("Alpha" if project_scoped else None)
        args = search("theory", query="海峡奖学金", exact_phrase="海峡奖学金", top_k=1)
        records = list(pages(tools["search_theory"], dict(args, doc_filter="旁注")))
        d = records[0]["documents"]["d1"]
        assert d["review_chunks"] == [1] and "统计口径" not in full_text(records)
        detail = _read(
            tools,
            dict(
                kb="theory",
                **{k: d[k] for k in ("relative_path", "edition", "revision", "layout")},
                chunk_index=d["review_chunks"][0],
                window=0,
            ),
        )
        assert "统计口径" in str(detail)
        records = list(pages(tools["search_theory"], dict(args, doc_filter="回收")))
        assert "实际并未执行" in full_text(records)
        assert records[0]["delivered_count"] == 1 and any(
            h.get("kind") == "check" for h in records[0]["hits"]
        )
