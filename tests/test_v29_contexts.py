"""Quote leads and actual delivered locations survive a scoped research handoff."""

from __future__ import annotations

import json

import pytest

from paper_rag import mcp_server
from paper_rag.research import reading
from tests.test_backup import library as library
from tests.test_evidence_workbench import Studio
from tests.test_research_notebook import connection
from tests.test_v27_compact_delivery import _isolated, _tools
from tests.test_v27_compact_delivery import kb as kb
from tests.test_v27_compact_delivery import project as project
from tests.test_v29_abstracts import document


def open_notes(e, c):
    studio = Studio(c, e.config)
    book = studio.call("research/create", title="双点对照")["id"]
    return studio, book


def test_cross_session_reading_evidence_and_scope(library):
    e, c, _ = library
    studio, book = open_notes(e, c)
    p = e.config.theory_dir / "比较.md"
    p.write_text("# 城区观察\n\n## 站点\n\n第一份台账尚未实施。\n\n## 对照\n\n郊区已经实施。", "utf8")
    assert not e.sync_theory().errors
    call = connection(c, studio, book, evidence="quotes")
    doc = call("get_document_outline", kb="theory", documents=[p.name])["documents"][0]["document"]
    work = [dict(doc, section_filter=name) for name in ("站点", "对照")]
    got = call("read_document_excerpt", kb="theory", ranges=work)
    assert not got["partial"] and got["delivery_id"]
    did = got["delivery_id"]
    ref = call("get_research_brief", view="reading", entry_id=did)
    assert ref["view"] == "reading" and ref["total"] == 4 and ref["evidence_access"] == "quotes"
    assert {x["source_block"] for x in ref["locations"]} == {1, 2, 3, 4}
    assert all(x["relative_path"] == p.name and not x["needs_recheck"] for x in ref["locations"])
    assert "郊区已经实施" not in str(ref)
    base = dict(title="台账核验", statement="需要核对两个时间范围", deliveries=[did])
    assert not call("save_research_entry", kind="counter", data=base, request_id="negative")["ok"]
    quote = dict(doc, quote="郊区已经实施。")
    (proof,) = call("verify_quotes", kb="theory", quotes=[quote])["results"]
    assert proof["verified"]
    for kind in ("counter", "checkpoint"):
        evidence = [dict(quote, proof=proof["proof"], role="反例")] if kind == "counter" else []
        result = call(
            "save_research_entry", kind=kind, data=dict(base, references=evidence), request_id=kind + "14"
        )
        assert result.get("submitted_as") == "ai_proposed", result
    other = connection(c, studio, book, readonly=True, submit=False, evidence="sources")
    assert call("get_research_brief", view="reading", entry_id=did)["authorized"] is False
    narrow = other("get_research_brief", view="reading", entry_id=did)
    assert narrow["total"] == 4 and "relative_path" not in str(narrow) and p.name not in str(narrow)
    assert {r["kind"] for r in other("get_research_brief")["entries"]} == {"counter", "checkpoint"}
    assert "delivery_id" not in other("read_document_excerpt", kb="theory", ranges=work)
    denied = connection(c, studio, book, readonly=True, submit=False, evidence="none")
    assert not denied("get_research_brief", view="reading")["ok"]
    newer = connection(c, studio, book, evidence="quotes")
    assert newer("get_research_brief", view="reading")["delivery_id"] == did
    p.write_text("# 新稿\n\n变更后的内容。", "utf8")
    assert not e.sync_theory().errors
    after = newer("get_research_brief", view="reading", entry_id=did)
    assert all(row["needs_recheck"] for row in after["locations"])
    assert "变更后的内容" not in str(after)
    studio.call("research/revoke")
    assert not newer("get_research_brief", view="reading", entry_id=did)["authorized"]


def test_bibliography_receipt_rechecks_current_edition_and_new_grant(library):
    e, c, _ = library
    studio, book = open_notes(e, c)
    f = e.config.theory_dir / "文献.pdf"
    document(f, ["摘要：整合后仍有困难。", "关键词：合作"])
    assert not e.sync_theory().errors
    writer = connection(c, studio, book, evidence="quotes")
    result = writer("get_bibliography", relative_paths=[f.name], include_abstracts=True)
    did = result["delivery_id"]
    view = writer("get_research_brief", view="reading", entry_id=did)
    assert len(view["locations"]) == 2 and all(
        row["page"] == 1 and not row["needs_recheck"] for row in view["locations"]
    )
    second = studio.call("research/create", title="另一种解释")["id"]
    denied = connection(c, studio, second, evidence="quotes")
    assert "locations" not in denied("get_research_brief", view="reading", entry_id=did)


def test_quote_context_does_not_change_decisions_or_merge_speakers(tmp_path, project):
    with _isolated(tmp_path) as e:
        folder = e.config.primary_dir / "Alpha"
        folder.mkdir()
        path = folder / "两人.txt"
        path.write_text(
            "说话人 1 00:01:10\n这笔费用没有到账。\n说话人 2 00:01:46\n已向他们发出通知。\n说话人 2 00:03:00\n只有村干部签收。\n说话人 1 00:04:20\n对。\n说话人 2 00:04:35\n对。",
            "utf8",
        )
        private = e.config.primary_dir / "Beta"
        private.mkdir()
        (private / path.name).write_text("未经许可的外部材料。", "utf8")
        assert not e.sync_primary().errors
        core, index = mcp_server.get_review_bundle()
        ref = dict(project="Alpha", rel_path=path.name)
        opened = core.handle("open", ref)
        api = _tools(project)

        def verify(*texts, **opts):
            return json.loads(
                api["verify_quotes"](
                    project="Alpha",
                    quotes=[dict(relative_path=path.name, quote=x) for x in texts],
                    max_bytes=60000,
                    **opts,
                )
            )

        texts = [
            "这笔费用没有到账。",
            "这笔费用已到账。",
            "这笔费用没有到账。已向他们发出通知。",
            "已向他们发出通知。只有村干部签收。",
            "对。",
            "未经许可的外部材料。",
        ]
        for confirmed in (False, True):
            if confirmed:
                core.handle("confirm", dict(ref, version=opened["version"]))
                index.refresh("Alpha", path.name)
            base = verify(*texts)
            data = verify(*texts, include_context=True)
            assert data["include_context"] and "未经许可" not in str(data)
            assert [r["status"] for r in data["results"]] == [r["status"] for r in base["results"]]
            assert data["verified"] == base["verified"] == int(confirmed)
            exact, near, speakers, turns, repeated, no = data["results"]
            assert exact["edition"] == ("confirmed" if confirmed else "original")
            assert exact["status"] == ("exact_match" if confirmed else "original_only")
            assert exact["context"][0]["segment_start"] == "00:01:10"
            assert near["status"] == "near_match" and "没有到账" in near["context"][0]["text"]
            assert speakers["context_kind"] == "cross_speaker" and turns["context_kind"] == "cross_turn"
            assert all(
                not item["verified"] and "proof" not in item for item in (speakers, turns, repeated, near, no)
            )
            assert [x["speaker"] for x in speakers["context"]] == ["说话人 1", "说话人 2"]
            assert speakers["context"][1]["segment_start"] == "00:01:46"
            assert all(texts[2] not in x["text"] for x in speakers["context"])
            assert repeated["status"] == "ambiguous" and len(repeated["context"]) == 2
            assert no["context_kind"] == "no_anchor"
        raw = verify(texts[0], edition="original", include_context=True)
        assert raw["results"][0]["status"] == "original_only" and not raw["verified"]


def test_draft_and_same_doc_context_cannot_create_quote_proofs(tmp_path, project):
    with _isolated(tmp_path) as e:
        p = e.config.primary_dir / "Alpha"
        p.mkdir()
        (p / "中性.txt").write_text("作者原先的论述存在偏差。", "utf8")
        assert not e.sync_primary().errors
        e.studio_store.upsert_annotation(
            kb="primary", project="Alpha", relative_path="中性.txt", tags=["作者旧稿"]
        )
        fn = _tools(project)["verify_quotes"]
        params = dict(project="Alpha", include_context=True)
        data = json.loads(fn(**params, quotes=[dict(quote="作者原先的论述", relative_path="中性.txt")]))
        (item,) = data["results"]
        assert item["text_match"] and not item["verified"] and item["evidence_status"] == "working_draft"
        assert "proof" not in item and item["context"][0]["text"]
        no = json.loads(fn(**params, quotes=["作者原先的论述"]))
        assert no["results"][0]["status"] == "needs_source" and "context" not in no["results"][0]


@pytest.mark.parametrize("file,kind", [("试验.pdf", "cross_page"), ("试验.md", "cross_paragraph")])
def test_page_breaks_context_and_separate_units(tmp_path, file, kind):
    with _isolated(tmp_path) as e:
        path = e.config.theory_dir / file
        if path.suffix == ".pdf":
            document(path, ["登记了五户。"], ["收到款的只有两户。"])
        else:
            path.write_text("登记了五户。\n\n收到款的只有两户。", "utf8")
        assert not e.sync_theory().errors
        fn = _tools(None)["verify_quotes"]
        q = dict(relative_path=file, quote="登记了五户。收到款的只有两户。")
        result = json.loads(fn(kb="theory", include_context=True, quotes=[q]))
        (part,) = result["results"]
        assert part["context_kind"] == kind and not part["verified"]
        assert [r["unit"] for r in part["context"]] == [0, 1]
        assert all(r["text"] != q["quote"] for r in part["context"])
        limited = json.loads(fn(kb="theory", include_context=True, quotes=[q], max_bytes=1024))
        assert reading.size(limited) <= 1024


def test_overview_source_folders_and_page_gaps(tmp_path, project, kb):
    with _isolated(tmp_path) as e:
        root = e.config.primary_dir / "Alpha"
        root.mkdir()
        folder = (root if kb == "primary" else e.config.theory_dir) / "材料"
        folder.mkdir()
        document(folder / "旧档.pdf", ["Front cover"], [], ["Findings"], [])
        (folder / "旧档.oxr.md").write_text(
            "## [原文页码 p.1]\n保留文字。\n## [原文页码 p.4]\n识别稿的结尾。", "utf8"
        )
        (folder / "未读.txt").write_text("没有授权跨组读取的内部文字。", "utf8")
        assert not e.sync_primary().errors and not e.sync_theory().errors
        fn = _tools(project)["list_kb_overview"]
        opts = dict(detail="sources", kb=kb)
        if kb == "primary":
            opts.update(project="Alpha", sub_kb="材料")
        else:
            opts.update(topic="材料")
        summary = json.loads(fn(**opts))
        assert (
            summary["total"] == 2
            and summary["participant_count"] is None
            and summary["interview_count"] is None
        )
        group = next(r for r in summary["sources"] if r["recognition_files"])
        assert group["has_original"] and group["files"] == 2
        detail = json.loads(fn(**opts, relative_path=group["relative_path"]))
        assert detail["partial"] and len(detail["members"]) == 2
        assert all(text not in str(detail) for text in ("内部文字", "识别稿的结尾", "保留文字", "未读.txt"))
        rows = {r["role"]: r for r in detail["members"]}
        assert rows["original"]["missing_page_count"] == rows["recognition"]["missing_page_count"] == 2
        assert rows["recognition"]["paired"]
        assert {tuple(x.values()) for x in detail["missing_ranges"]} == {(0, 2, 2), (0, 4, 4), (1, 2, 3)}
        denied = json.loads(fn(**opts, relative_path="其他/旧档.pdf"))
        assert not denied["ok"] and "members" not in denied
        invalid = json.loads(fn(**(opts | dict(detail="brief")), relative_path="材料/旧档.pdf"))
        assert not invalid["ok"]
