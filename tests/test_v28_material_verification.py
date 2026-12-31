"""Written sources and transcripts use the same project, never the same proof by accident."""

from __future__ import annotations

import json

import pytest
from docx import Document

from paper_rag.feedback import InputProblem
from paper_rag.research import literal, verification
from paper_rag.research.reading import pin
from tests.test_research_scope import scoped as scoped
from tests.test_research_scope import tools
from tests.test_research_verification import confirm
from tests.test_review_core import review as review
from tests.test_review_core import write
from tests.test_v27_compact_delivery import _isolated, _tools, project as project


QUOTE = "临时渡口本周暂停开放。"


def _put(root, rel, text):
    path = root / rel
    path.parent.mkdir(exist_ok=True, parents=True)
    if path.suffix == ".docx":
        doc = Document()
        doc.add_paragraph(text)
        doc.save(path)
    else:
        path.write_text(text, "utf8")
    return path


def test_written_materials_verify_with_and_without_revision(tmp_path, project):
    with _isolated(tmp_path) as engine:
        root = engine.config.primary_dir / "Alpha"
        sources = {
            "自定/日志.md": "fieldnote",
            "自定/旧日志.txt": "fieldnotes",
            "自定/纪要.txt": "minutes",
            "自定/汇报.docx": "report",
            "自定/摘记.md": "other",
            "自定/通知.markdown": "policy",
            "02_田野笔记/日志.md": "fieldnote",
            "02_田野笔记/原记录.txt": "",
            "03_政策与档案/公示.txt": "",
            "03_政策与档案/会议/纪要.txt": "minutes",
            "01_访谈转录/汇报.txt": "report",
        }
        for rel, kind in sources.items():
            _put(root, rel, "记录：" + QUOTE)
            if kind:
                engine.studio_store.set_material_kind("Alpha", rel, kind)
        assert not engine.sync_primary().errors
        verify = _tools(project)["verify_quotes"]

        def run(quotes):
            return json.loads(verify(project="Alpha", quotes=quotes, max_bytes=60000))["results"]

        first = run([dict(quote=QUOTE, relative_path=rel) for rel in sources])
        second = run([dict(quote=QUOTE, **pin(item)) for item in first])
        for rows in (first, second):
            assert {r["relative_path"]: r["status"] for r in rows} == dict.fromkeys(sources, "exact_match")
            assert all(r["verified"] and r["location"] and not r["segment_id"] for r in rows)
        assert [r["proof"] for r in first] == [r["proof"] for r in second]


def test_tiers_keep_legacy_values_and_folder_priority(scoped):
    expected = [
        ("自定/观察.txt", "fieldnote", "fieldnotes"),
        ("自定/旧观察.txt", "fieldnotes", "fieldnotes"),
        ("自定/纪要.txt", "minutes", "unclassified"),
        ("自定/报告.txt", "report", "unclassified"),
        ("自定/其他.txt", "other", "unclassified"),
        ("自定/公告.txt", "policy", "policy"),
        ("03_政策与档案/日志.txt", "fieldnote", "policy"),
        ("02_田野笔记/报告.txt", "report", "fieldnotes"),
    ]
    for rel, kind, _ in expected:
        _put(scoped.roots["primary"], rel, QUOTE)
        scoped.db.set_material_kind(scoped.project, rel, kind)
    assert not scoped.engine.sync_primary().errors
    cat = scoped.catalog("primary")
    assert [cat.inspect(rel)["source_tier"] for rel, _, _ in expected] == [t for _, _, t in expected]
    call, _ = tools(scoped)
    result = call("search_primary", query=QUOTE, mode="keyword", source_tier="fieldnotes")
    assert {h["relative_path"] for h in result["hits"]} == {r for r, _, t in expected if t == "fieldnotes"}


def test_unconfirmed_interviews_never_verify_by_folder_or_missing_speaker(scoped):
    sources = {
        "01_访谈转录/原稿.txt": "interview",
        "02_田野笔记/原稿.txt": "interview",
        "自定/原稿.markdown": "interview",
        "自定/旧稿.md": "",
    }
    for rel, kind in sources.items():
        _put(scoped.roots["primary"], rel, QUOTE if kind else "访谈员：" + QUOTE)
        if kind:
            scoped.db.set_material_kind(scoped.project, rel, kind)
    tracked = "田野笔记/未标类型.txt"
    write(scoped.core, QUOTE, tracked)
    assert not scoped.engine.sync_primary().errors
    call, _ = tools(scoped)
    for rel in [*sources, tracked]:
        query = dict(quote=QUOTE, relative_path=rel)
        info = scoped.catalog("primary").inspect(rel)
        result = call("verify_quotes", quotes=[query, {**query, **pin(info)}])
        assert result["counts"] == {"original_only": 2}, (rel, result)
        assert not result["verified"]


def test_reclassification_withdrawal_and_source_changes(scoped):
    rel = "自定/原稿.txt"
    path, ref, _ = write(scoped.core, QUOTE, rel)
    assert not scoped.engine.sync_primary().errors
    confirm(scoped, ref)
    call, _ = tools(scoped)

    def check(**kwargs):
        q = dict(quote=QUOTE, relative_path=rel) | kwargs
        return call("verify_quotes", quotes=[q])["results"][0]

    published = check()
    assert published["verified"] and published["edition"] == "confirmed"
    scoped.core.handle("unconfirm", ref)
    assert check(**pin(published))["status"] == "stale"
    assert check()["status"] == "original_only"
    scoped.db.set_material_kind(scoped.project, rel, "report")
    written = check()
    assert written["verified"] and written["edition"] == "original"
    assert check(edition="confirmed")["status"] == "unavailable"
    scoped.db.set_material_kind(scoped.project, rel, "interview")
    assert not check(**pin(written), proof=written["proof"])["verified"]
    scoped.db.set_material_kind(scoped.project, rel, "minutes")
    path.write_text(QUOTE + "有更新。", "utf8")
    assert check(**pin(written))["status"] == "stale"
    assert not scoped.engine.sync_primary().errors
    assert check(**pin(written))["status"] == "stale"
    assert check()["verified"]


def test_written_verification_stays_project_bound_and_checks_revocation(scoped):
    rel = "自定/纪要.txt"
    other = "该项目未开放。"
    for name, text in (("甲", QUOTE), ("乙", other)):
        _put(scoped.engine.config.primary_dir / name, rel, text)
        scoped.db.set_material_kind(name, rel, "minutes")
    assert not scoped.engine.sync_primary().errors
    call, fns = tools(scoped)
    q = dict(quote=QUOTE, relative_path=rel)
    assert call("verify_quotes", quotes=[q])["verified"] == 1
    assert not call("verify_quotes", quotes=[dict(q, quote=other)])["verified"]
    assert not call("verify_quotes", quotes=[dict(q, relative_path="../乙/" + rel)])["verified"]
    assert not json.loads(fns["verify_quotes"](quotes=[dict(q, project="乙")]))["ok"]
    with scoped.db._lock, scoped.db._conn:
        scoped.db._invalidate_research(scoped.project)
    assert not json.loads(fns["verify_quotes"](quotes=[q]))["ok"]


def test_kind_change_while_matching_cannot_return_old_proof(scoped, monkeypatch):
    rel = "02_田野笔记/观察.txt"
    _put(scoped.roots["primary"], rel, QUOTE)
    scoped.db.set_material_kind(scoped.project, rel, "fieldnote")
    assert not scoped.engine.sync_primary().errors
    match = verification._match

    def reclassify(src, q):
        result = match(src, q)
        scoped.db.set_material_kind(scoped.project, rel, "interview")
        return result

    monkeypatch.setattr(verification, "_match", reclassify)
    _, fns = tools(scoped)
    reply = json.loads(fns["verify_quotes"](quotes=[dict(quote=QUOTE, relative_path=rel)]))
    assert not reply.get("verified")


def test_literal_speaker_filter_respects_explicit_kind(scoped):
    for kind in ("minutes", "interview"):
        rel = ("自定/" if kind == "minutes" else "田野笔记/") + kind + ".txt"
        _put(scoped.roots["primary"], rel, "受访者：" + QUOTE)
        scoped.db.set_material_kind(scoped.project, rel, kind)
    assert not scoped.engine.sync_primary().errors
    result = literal.search(scoped.catalog("primary"), QUOTE, speaker="受访者")
    assert [h["relative_path"] for h in result["hits"]] == ["田野笔记/interview.txt"]
    assert result["hits"][0]["segment_id"]


def test_changed_material_no_longer_advertises_a_confirmed_transcript(scoped):
    rel = "自定/早期记录.txt"
    _, ref, _ = write(scoped.core, QUOTE, rel)
    assert not scoped.engine.sync_primary().errors
    confirm(scoped, ref)
    published = scoped.catalog("primary").status(rel)
    assert published["published"]
    scoped.db.set_material_kind(scoped.project, rel, "minutes")
    cat = scoped.catalog("primary")
    status = cat.status(rel)
    assert not status["published"] and status["state"] == "original"
    assert not literal.search(cat, QUOTE, edition="confirmed")["unread_count"]
    q = dict(quote=QUOTE, **pin(published))
    assert not verification.verify(cat, [q])["verified"]
    scoped.db.set_material_kind(scoped.project, rel, "interview")
    assert verification.verify(scoped.catalog("primary"), [q])["verified"] == 1


def test_unknown_type_does_not_turn_raw_speech_into_a_verified_document(scoped):
    rel = "自定/未识别类型.txt"
    _put(scoped.roots["primary"], rel, "受访者：" + QUOTE)
    scoped.db.set_material_kind(scoped.project, rel, "unknown")
    assert not scoped.engine.sync_primary().errors
    call, _ = tools(scoped)
    result = call("verify_quotes", quotes=[dict(quote=QUOTE, relative_path=rel)])
    assert not result["verified"]


def test_literal_cursor_rejects_type_change_in_same_folder(scoped):
    rel = "02_田野笔记/记录.txt"
    _put(scoped.roots["primary"], rel, QUOTE * 20)
    scoped.db.set_material_kind(scoped.project, rel, "fieldnote")
    assert not scoped.engine.sync_primary().errors
    first = literal.search(scoped.catalog("primary"), QUOTE, max_bytes=1800)
    assert first["next_cursor"] and first["total"] == 20
    # The same bytes, tier and hit count now refer to turns instead of document lines.
    scoped.db.set_material_kind(scoped.project, rel, "interview")
    with pytest.raises(InputProblem, match="第一页"):
        literal.search(scoped.catalog("primary"), QUOTE, max_bytes=1800, cursor=first["next_cursor"])


_PRIVATE = "供应商内部备注"
_STRUCTURED = {
    "srt": f"1\n00:00:01,100 --> 00:00:03,000\n受访者：{QUOTE}\n",
    "vtt": f"WEBVTT\n\nNOTE {_PRIVATE}\n\n00:01.100 --> 00:03.000\n<v 受访者>{QUOTE}</v>\n",
    "json": json.dumps({
        "private": _PRIVATE,
        "segments": [{"start": 1.1, "end": 3, "speaker": "受访者", "text": QUOTE, "other": _PRIVATE}],
    }, ensure_ascii=False),
}


@pytest.mark.parametrize("folder,kind,ext", [
    ("自定", "minutes", "srt"),
    ("02_田野笔记", "fieldnote", "vtt"),
    ("自定", "fieldnotes", "json"),
    ("自定", "other", "json"),
    ("自定", "report", "vtt"),
    ("03_政策与档案", "policy", "json"),
])
def test_written_structured_original_only(scoped, folder, kind, ext):
    rel = f"{folder}/档案.{ext}"
    _put(scoped.roots["primary"], rel, _STRUCTURED[ext])
    scoped.db.set_material_kind(scoped.project, rel, kind)
    assert not scoped.engine.sync_primary().errors
    call, _ = tools(scoped)

    def find(query, **filters):
        return call("search_primary", mode="literal", query=query, **filters)

    data = find(QUOTE)
    assert not data["partial"] and data["total"] == 1
    hit, = data["hits"]
    assert hit["text"] == hit["context"] == QUOTE
    assert hit["segment_id"] and hit["edition"] == "original"
    assert _PRIVATE not in str(data) and "受访者" not in str(data)
    for token in (_PRIVATE, "受访者", "00:01"):
        assert find(token)["total"] == 0
    for filters in (dict(speaker="受访者"), dict(start_time="00:00"), dict(edition="confirmed")):
        assert not find(QUOTE, **filters)["hits"]

    q = dict(relative_path=rel, quote=QUOTE)
    literal_q = dict(quote=QUOTE, **pin(hit), segment_id=hit["segment_id"])
    checks = call("verify_quotes", quotes=[
        q, literal_q, {**q, "quote": _PRIVATE}, {**q, "speaker_hint": "受访者"},
    ])
    assert not checks["verified"] and _PRIVATE not in str(checks)
    assert [i["status"] for i in checks["results"]] == [
        "original_only", "original_only", "not_found", "unknown_speaker",
    ]
    with pytest.raises(InputProblem):
        scoped.core.handle("open", dict(project=scoped.project, rel_path=rel))
    resolver = verification.Resolver(scoped.engine, scoped.core, scoped.project)
    for edition in ("original", "confirmed"):
        with pytest.raises(InputProblem):
            resolver.read("primary", rel, edition)


def test_structured_old_confirmation_stays_inactive_after_reclassification(scoped):
    rel = "自定/转写.json"
    _, ref, _ = write(scoped.core, _STRUCTURED["json"], rel)
    assert not scoped.engine.sync_primary().errors
    confirm(scoped, ref)
    call, _ = tools(scoped)
    q = dict(quote=QUOTE, relative_path=rel)
    published, = call("verify_quotes", quotes=[q])["results"]
    assert published["verified"] and published["edition"] == "confirmed"
    scoped.db.set_material_kind(scoped.project, rel, "report")
    result = call("verify_quotes", quotes=[q, {**q, **pin(published)}], include_unpublished_review=True)
    assert result["counts"] == {"original_only": 1, "stale": 1}
    assert not result["verified"] and not scoped.core.published(scoped.project, rel)
