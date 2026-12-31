from __future__ import annotations

import json

from paper_rag.research.reading import pin
from tests.test_research_scope import scoped as scoped
from tests.test_research_scope import tools
from tests.test_review_batch import draft
from tests.test_review_core import review as review
from tests.test_review_core import write


def confirm(s, scope):
    s.core.handle("confirm", scope)
    s.index.refresh(scope["project"], scope["rel_path"])


def test_same_quote_wrong_speaker_and_missing_source(scoped):
    s = scoped
    a, scope, turns = write(
        s.core, "采访者：钱各村自己出。\n受访者：只是一起开会。\n受访者：只是一起开会。", "甲卷.txt"
    )
    b, sc2, _ = write(s.core, "受访者：钱各村自己出。\n受访者：没同意过。", "乙卷.txt")
    write(s.core, "受访者：未授权的原句。", "另一个.txt", "乙")
    assert not s.engine.sync_primary().errors
    for x in (scope, sc2):
        confirm(s, x)
    call, _ = tools(s)
    src = pin(s.catalog("primary").inspect("甲卷.txt"))

    def req(text, **kw):
        return dict(quote=text, **src, **kw)

    reply = call(
        "verify_quotes",
        quotes=[
            req("钱各村自己出。", speaker_hint="受访者"),
            req("只是一起开会。"),
            req("只是一起开会。", segment_id=turns[1]["id"], speaker_hint="受访者"),
            req("没同意过。"),
            req("未授权的原句。"),
            req("钱各村自己出."),
            "钱各村自己出。",
            req("钱各村一起出。"),
        ],
    )
    assert [r["status"] for r in reply["results"]] == [
        "speaker_mismatch",
        "ambiguous",
        "exact_match",
        "other_source",
        "not_found",
        "normalized_match",
        "needs_source",
        "near_match",
    ]
    assert reply["verified"] == 1
    s.core.handle("unconfirm", scope)
    assert call("verify_quotes", quotes=[req("钱各村自己出。")])["counts"] == {"stale": 1}
    assert "另一个" not in str(reply)


def test_no_draft_without_authorization(scoped):
    s = scoped
    file, scope = draft(s.core, "访谈草稿.txt", "长堤路口")
    assert not s.engine.sync_primary().errors
    call, f = tools(s)
    q = [dict(quote="长堤路口", relative_path=file.name)]
    # Default include_unpublished_review=False never surfaces unpublished draft text
    assert call("verify_quotes", quotes=q)["verified"] == 0
    assert call("verify_quotes", quotes=q)["counts"] == {"not_found": 1}
    # Explicit include_unpublished_review=True in local direct mode reports draft_only (never verified=True)
    draft_res = call("verify_quotes", quotes=q, include_unpublished_review=True)
    assert draft_res["verified"] == 0
    assert draft_res["counts"] == {"draft_only": 1}
    assert "Studio" in draft_res["results"][0]["note"]
    assert call("verify_quotes", quotes=[dict(q[0], quote="清合社区")])["counts"] == {
        "original_only": 1
    }


def test_glossary_bibliography_and_alias(scoped):
    s = scoped
    _, scope, _ = write(s.core, "访谈员：清何村以前有水渠。")
    s.core._add_terms(
        "甲", s.roots["primary"], [dict(canonical="清河村", alias="清何村", reason="私密备注")], ""
    )
    s.core._add_terms(
        "甲",
        s.roots["primary"],
        [dict(kind="speaker", canonical="私密代号", alias="说话人1")],
        scope["rel_path"],
    )
    (s.roots["theory"] / "理论.txt").write_text("第三方协调作用。", "utf8")
    assert not s.engine.sync_theory().errors
    assert not s.engine.sync_primary().errors
    s.db.upsert_annotation(
        kb="theory",
        relative_path="理论.txt",
        author_or_role="研究者",
        year_or_date="2024",
        note="Vol.15(3):11-21 · DOI: 10.1001/test · 笔记: 私密内容",
    )
    call, f = tools(s)
    terms = call("get_project_glossary", relative_path=scope["rel_path"])
    assert "私密" not in str(terms)
    assert terms["terms"][0]["canonical"] == "清河村"
    res = call("search_primary", query="清河村", use_glossary_aliases=True, mode="keyword")
    assert any(h["alias"] and "清何村" in h["text"] for h in res["hits"])
    ref = call("get_bibliography")["entries"][0]
    assert "私密" not in str(ref)
    assert ref["doi"] == "10.1001/test" and ref["journal_page_range"] == "11-21"
    assert ref["author"] == "研究者"


def test_budget_opaque_cursor_and_order(scoped):
    s = scoped
    p = s.roots["theory"] / "长文.md"
    p.write_text(
        "\n\n".join(f"# 第{i}章\n\n" + ("联合询价与支付的决定。" * 64) for i in range(12)), "utf8"
    )
    assert not s.engine.sync_theory().errors
    call, f = tools(s)
    info = call("get_document_outline", kb="theory", relative_path=p.name)["document"]
    assert info["chunk_count"] > 10
    cursor = None
    parts = []
    for _ in range(80):
        result = f["read_document_excerpt"](**pin(info), max_bytes=3072, cursor=cursor)
        assert len(result.encode()) <= 3072
        response = json.loads(result)
        parts += response["parts"]
        if not response["next_cursor"]:
            break
        cursor = response["next_cursor"]
    assert cursor and len(set(x["chunk_index"] for x in parts)) == 10
    assert not json.loads(f["read_document_excerpt"](**pin(info), cursor=cursor, limit=2))["ok"]
    assert response["next_start_chunk"] == 10
    assert str(s.roots["theory"]) not in str(response)


def test_required_metadata_never_dropped(scoped):
    s = scoped
    _, scope, _ = write(s.core, "受访者：只是共同议事。\n采访者：没有联合支出。", "同名.txt")
    s.engine.sync_primary()
    confirm(s, scope)
    call, _ = tools(s)
    src = pin(s.catalog("primary").inspect("同名.txt"))
    q = {"quote": "只是共同议事。", **src}
    data = call(
        "verify_quotes",
        quotes=[dict(q, speaker="误用字段"), dict(q, review_version="old"), dict(q, page=-1)],
    )
    assert data["verified"] == 0
    assert data["counts"] == {"invalid_reference": 2, "stale": 1}
    result = call(
        "search_primary", query="联合支出", exact_phrase="联合支出", speaker="受访者", mode="keyword"
    )
    assert not result["hits"]


def test_wide_catalog_private_annotations_and_legacy_mode(scoped):
    s = scoped
    for i in range(80):
        (s.roots["theory"] / f"公开{i}.md").write_text("共同议事的案例材料。", encoding="utf8")
    assert not s.engine.sync_theory().errors
    call, _ = tools(s)
    listing = call("get_bibliography", limit=5)
    assert listing["total_count"] == 80 and listing["next_offset"] == 5
    assert call("get_bibliography", offset=75)["next_offset"] is None
    sk = call("search_theory", queries=["共同", "议事"], top_k=30, mode="keyword", max_bytes=2048)
    assert sk["next_cursor"] and sk["sources"] == 30


def test_bibliography_legacy_locators_and_single_pages(scoped):
    s = scoped
    # The old importer shared its unlabelled publication slot with free-form
    # notes. Even a familiar journal title has no independent provenance here.
    samples = [
        ("a.txt", "中南民族大学学报（人文社会科学版） · Vol.38(2):78-83", "38", "2", "78-83", None),
        ("b.txt", "农村工作通讯 · (17):3", None, "17", "3", None),
        ("c.txt", "管理世界 · (5):12-28 · DOI: 10.19744/j.cnki.11-1235/f.2025.001", None, "5", "12-28", "10.19744/j.cnki.11-1235/f.2025.001"),
        ("d.txt", "Journal of Rural Studies · Vol.88(1):1-12", "88", "1", "1-12", None),
        ("e.txt", "人文地理", None, None, None, None),
        ("f.txt", "广东财经大学学报 · DOI: 10.20209/j.gcxb.2026.001", None, None, None, "10.20209/j.gcxb.2026.001"),
        ("g.txt", ":3 · DOI: 10.28439/n.cnki.njlbr.2026.001", None, None, "3", "10.28439/n.cnki.njlbr.2026.001"),
        ("h.txt", "纯手写私人备忘：这篇讲了某某村的私密想法。", None, None, None, None),
    ]
    for name, note, *_ in samples:
        (s.roots["theory"] / name).write_text("理论研究内容。", encoding="utf8")
    assert not s.engine.sync_theory().errors
    for name, note, *_ in samples:
        s.db.upsert_annotation(kb="theory", relative_path=name, author_or_role="作者", year_or_date="2025", note=note)
    call, _ = tools(s)
    entries = {e["relative_path"]: e for e in call("get_bibliography", limit=20)["entries"]}
    for name, note, vol, iss, pages, doi in samples:
        e = entries[name]
        assert "venue" in e["missing_fields"] and "venue" not in e["provenance"]
        assert "venue" not in e
        if not note.startswith(":"):
            assert note.split(" · ")[0] not in str(e)
        assert e.get("volume") == vol, (name, e)
        assert e.get("issue") == iss, (name, e)
        assert e.get("journal_page_range") == pages, (name, e)
        assert e.get("doi") == doi, (name, e)
    assert "私密" not in str(entries["h.txt"])


def test_pdf_bookmark_section_filter_and_local_manuscript_kb_fallback(scoped, tmp_path):
    import pymupdf

    s = scoped
    pdf_path = s.roots["theory"] / "范文书签.pdf"
    doc = pymupdf.open()
    for idx, label in enumerate(
        [
            "Cover Page Introduction " + ("Background context paragraph. " * 24),
            "Abstract Section Governance " + ("Collaborative mechanism findings. " * 24),
            "Chapter One Problem Statement " + ("Institutional analysis details. " * 24),
        ],
        1,
    ):
        pg = doc.new_page()
        pg.insert_textbox(pymupdf.Rect(50, 50, 540, 760), f"Page {idx}\n{label}")
    doc.set_toc([[1, "摘  要", 2], [1, "第一章 引言", 3]])
    doc.save(str(pdf_path))
    doc.close()

    _, scope, _ = write(s.core, "受访者：我们村先招商再动工，避免盲目建设。", "访谈A.txt")
    assert not s.engine.sync_theory().errors
    assert not s.engine.sync_primary().errors
    confirm(s, scope)

    call, _ = tools(s)
    outline = call("get_document_outline", kb="theory", relative_path="范文书签.pdf")
    bm = next(sec for sec in outline["sections"] if sec.get("origin") == "bookmark")
    # Passing exact bookmark title AND whitespace-collapsed title both work!
    for sec_name in (bm["section"], bm["section"].replace(" ", "")):
        rd = call(
            "read_document_excerpt",
            kb="theory",
            relative_path="范文书签.pdf",
            edition=outline["document"]["edition"],
            revision=outline["document"]["revision"],
            section_filter=sec_name,
        )
        assert rd["parts"] and "Page 2" in rd["parts"][0]["text"]

    # Local read-only audit_manuscript_citations checks unregistered quotes directly against KB!
    md_file = tmp_path / "draft.md"
    md_file.write_text(
        "依据国发[2024]12号文件[1]，该村坚持“精准”施策。\n"
        "受访者回忆“我们村先招商再动工，避免盲目建设。”，另有未入库引语“这是一句完全不存在的虚构原话”。\n"
        "参考文献\n"
        "[1] 李四. 协同治理[J]. 管理世界, 2025(1): 1-10.\n",
        encoding="utf8",
    )
    audit = call("audit_manuscript_citations", file_path=str(md_file), section="quotes")
    assert audit["missing_references"] == []
    by_q = {q["quote"]: q for q in audit["quotes"]}
    assert by_q["精准"]["status"] == "short_term"
    assert by_q["我们村先招商再动工，避免盲目建设。"]["status"] == "kb_exact_match"
    assert by_q["我们村先招商再动工，避免盲目建设。"]["source_match"] is True
    assert by_q["这是一句完全不存在的虚构原话"]["status"] == "not_found_in_kb"
