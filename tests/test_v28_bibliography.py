"""The Studio confirmation boundary, with no account, real data or network."""

import base64
import json

import pytest
from starlette.testclient import TestClient

from paper_rag import backup, biblio_formats, bibliography
from paper_rag.web_server import create_app
from tests.test_mcp_confirmed_edition import mcp_env as mcp_env
from tests.test_v27_reading import _registry
from tests.test_v28_journal_index import bib, make, records

ROOT = "/api/bibliography/"
DOI = "10.19744/j.cnki.11-1235/f.2023.1234"
NAME = "测试.pdf"
TITLE = "港口治理与地方合作"


def source(books):
    return dict(
        filename="shelf.json",
        content_base64=base64.b64encode(json.dumps(books, ensure_ascii=False).encode()).decode(),
    )


def record(**extra):
    return {
        "title": TITLE,
        "author": [{"literal": "张岚"}, {"literal": "李川"}],
        "container-title": "管理世界",
        "issue": "6",
        "page": "43-45",
        "issued": {"date-parts": [[2025]]},
        "DOI": "https://doi.org/" + DOI,
        "note": "秘密批注",
        "file": "/private/hidden.pdf",
        "URL": "https://invalid.test",
        **extra,
    }


def change(rel=NAME, **fields):
    return dict(
        relative_path=rel,
        fields={k: dict(mode="manual", value=v) if isinstance(v, str) else v for k, v in fields.items()},
    )


@pytest.fixture
def app(mcp_env):
    e, _, _ = mcp_env
    p = e.config.theory_dir / NAME
    make(p)
    assert not e.sync_theory().errors
    with TestClient(create_app(engine=e)) as client:

        def api(action, expected=200, **kw):
            resp = client.post(
                ROOT + action,
                headers={"X-PaperRAG-Library": backup.workspace(e.config)},
                json={"kb": "theory", **kw},
            )
            assert resp.status_code == expected, resp.text[:200]
            return resp.json()

        yield e, p, client, api


def test_only_approved_fields_reach_mcp_and_repeat_import_skips(app):
    e, p, client, api = app
    st = e.studio_store
    st.upsert_annotation(kb="theory", relative_path=NAME, note="私人备忘", reading_note="保留笔记")
    before = records(e)
    pre = bib(p)
    writes = st._conn.total_changes
    original = p.read_bytes()
    payload = source([record(volume="42")])
    preview = api("preview", **payload)
    (row,) = preview["rows"]
    assert preview["unmatched_count"] == 0 and row["status"] == "matched"
    for sensitive in ("私人备忘", "秘密批注", "保留笔记", "/private", "invalid.test"):
        assert sensitive not in str(preview)
    (match,) = row["matches"]
    assert set(match["safe"]) == set(bibliography.FIELDS)
    opts = dict(
        preview_id=preview["preview_id"],
        changes=[
            change(
                volume=dict(mode="safe", id=1),
                year=dict(mode="current"),
                author="主编组、林丙",
                title="StarfishHarbour",
                journal_page_range=dict(mode="suggested"),
                issue=dict(mode="clear"),
            )
        ],
    )
    plan = api("plan", **opts)
    assert plan["fields"] == 6 and plan["changes"][0]["fields"]["issue"] == ""
    api("apply", 400, **opts)
    assert writes == st._conn.total_changes and bib(p) == pre
    done = api("apply", confirmed=True, **opts)
    api("apply", 400, confirmed=True, **opts)
    assert done["documents"] == 1 and done["fields"] == 6
    for project in (None, "Alpha"):
        b = bib(p, project)
        assert b["volume"] == "42" and b["year"] == "2025" and b["journal_page_range"] == "43-45"
        assert b["title"] == "StarfishHarbour" and b["author"] == "主编组、林丙"
        assert "issue" not in b and "issue" in b["missing_fields"]
        assert len(b["confirmed_fields"]) == 6 and "人工确认" in b["provenance"]["author"]
        assert b["revision"] == pre["revision"]
        assert not any(
            x in str(b) for x in ("私人备忘", "秘密批注", "保留笔记", "/private", "invalid.test")
        )
    assert e.search_theory("StarfishHarbour", mode="keyword", rerank=False)
    assert records(e) == before and p.read_bytes() == original
    later = api("preview", **payload)
    assert not later["rows"][0]["matches"][0]["safe"]
    assert api("preview")["last_batch"]["id"] == done["batch_id"]
    # Ordinary reading/annotation updates do not turn the overlay into the automatic baseline.
    resp = client.put(
        "/api/annotations",
        json=dict(
            kb="theory", relative_path=NAME, author_or_role="主编组、林丙", tags=["选读"], note="新备注"
        ),
    )
    assert resp.is_success
    assert not client.put(
        "/api/annotations", json=dict(kb="theory", relative_path=NAME, author_or_role="旧窗口冲突")
    ).is_success
    assert not e.sync_theory().errors
    assert not e.sync_theory(force_reindex=True).errors
    assert bib(p)["title"] == "StarfishHarbour" and bib(p)["author"] == "主编组、林丙"
    api("undo", confirmed=True, batch_id=done["batch_id"])
    assert bib(p)["title"] == TITLE and not e.search_theory("StarfishHarbour", mode="keyword", rerank=False)
    assert st.get_annotation("theory", NAME)["note"] == "新备注"
    assert st.get_annotation("theory", NAME)["reading_note"] == "保留笔记"


@pytest.mark.parametrize(
    "rec",
    [
        [record(), record()],
        [record(year="2025", title="另一篇文章")],
        [record(DOI="10.1000/other")],
        [record(issued={"date-parts": [[2024]]})],
        [dict(title=TITLE)],
        [record(author=[dict(literal="李川"), dict(literal="张岚")])],
    ],
)
def test_conflicts_ambiguous_keys_cannot_batch(app, rec):
    _, _, _, api = app
    preview = api("preview", **source(rec))
    (row,) = preview["rows"]
    assert row["status"] == "ambiguous" and all(not m["safe"] for m in row["matches"])
    api(
        "apply",
        400,
        confirmed=True,
        preview_id=preview["preview_id"],
        changes=[change(title=dict(mode="safe", id=1))],
    )
    api(
        "apply",
        400,
        confirmed=True,
        preview_id=preview["preview_id"],
        changes=[change(title=dict(mode="external", id=1), year=dict(mode="external", id=2))],
    )
    assert not api("preview")["last_batch"]


def test_conflicting_pages_require_single_decision_and_clear_is_sticky(app):
    e, p, _, api = app
    file = source([record(page="43-44")])
    preview = api("preview", **file)
    match = preview["rows"][0]["matches"][0]
    assert match["conflicts"] == ["journal_page_range"] and "journal_page_range" not in match["safe"]
    api(
        "apply",
        400,
        confirmed=True,
        preview_id=preview["preview_id"],
        changes=[change(journal_page_range=dict(mode="safe", id=1))],
    )
    first = api(
        "apply",
        confirmed=True,
        preview_id=preview["preview_id"],
        changes=[change(journal_page_range=dict(mode="external", id=1), doi=dict(mode="clear"))],
    )
    assert bib(p)["journal_page_range"] == "43-44"
    assert not e.sync_theory(force_reindex=True).errors
    assert "doi" not in bib(p)
    second = api(
        "apply",
        confirmed=True,
        preview_id=api("preview")["preview_id"],
        changes=[change(doi=dict(mode="reset"))],
    )
    assert bib(p)["doi"] == DOI
    api("undo", 400, confirmed=True, batch_id=first["batch_id"])
    api("undo", confirmed=True, batch_id=second["batch_id"])
    assert "doi" not in bib(p)
    api("undo", confirmed=True, batch_id=first["batch_id"])
    assert bib(p)["doi"] == DOI and "journal_page_range" not in bib(p)


def test_no_leak_across_projects_and_windows(app, monkeypatch):
    e, p, c, api = app
    assert c.post(ROOT + "preview", json={"kb": "theory"}).status_code == 409
    assert (
        c.post(ROOT + "preview", headers={"X-PaperRAG-Library": "wrong"}, json={"kb": "theory"}).status_code
        == 409
    )
    for invalid in [
        dict(kb="primary"),
        dict(project="Alpha"),
        dict(relative_paths=["../其他.pdf"]),
        dict(relative_paths=["/绝对路径.pdf"]),
        dict(relative_paths=[NAME, NAME]),
        dict(topic="../outside"),
        dict(content_base64="%%%", filename="x.ris"),
    ]:
        api("preview", 400, **invalid)
    a = api("preview")
    b = api("preview")
    api("apply", confirmed=True, preview_id=a["preview_id"], changes=[change(issue="2")])
    api("apply", 400, confirmed=True, preview_id=b["preview_id"], changes=[change(issue="3")])
    api("export", 400, format="ris", preview_id=b["preview_id"], relative_paths=[NAME])
    assert bib(p)["issue"] == "2"
    new = api("preview")
    api("close", preview_id=new["preview_id"])
    api("plan", 400, preview_id=new["preview_id"], changes=[change(issue="3")])
    other = api("preview")
    monkeypatch.setattr(bibliography, "TTL", -1)
    expired = api("preview")
    api("plan", 400, preview_id=expired["preview_id"], changes=[change(issue="3")])
    assert api("plan", preview_id=other["preview_id"], changes=[change(issue="3")])["documents"] == 1


def test_replaced_pdf_rollback_whole_batch_and_keep_old_history(app, monkeypatch):
    e, p, _, api = app
    q = e.config.theory_dir / "第二份.pdf"
    make(q, variant="补编")
    assert not e.sync_theory().errors
    a = api("preview", **source([record()]))
    assert all(r["status"] == "ambiguous" for r in a["rows"])
    opts = dict(
        preview_id=a["preview_id"], changes=[change(title="新题名"), change(q.name, venue="测试期刊")]
    )
    original = bibliography._persist

    def fail(*args, **kw):
        original(*args, **kw)
        if args[2] == q.name:
            raise ValueError("模拟中断")

    with monkeypatch.context() as tx:
        tx.setattr(bibliography, "_persist", fail)
        api("apply", 400, confirmed=True, **opts)
    assert not api("preview")["last_batch"] and bib(p)["title"] == TITLE
    assert not e.studio_store.bibliography_state(NAME)
    raw = p.read_bytes()
    done = api("apply", confirmed=True, **opts)
    assert not api("preview", relative_paths=[q.name])["last_batch"]
    assert bib(p)["title"] == "新题名"
    p.write_bytes(q.read_bytes())
    api("undo", 400, confirmed=True, batch_id=done["batch_id"])
    assert bib(q)["venue"] == "测试期刊"
    assert not e.sync_theory().errors
    assert "confirmed_fields" not in bib(p) and bib(q)["venue"] == "测试期刊"
    p.write_bytes(raw)
    assert not e.sync_theory().errors
    assert bib(p)["title"] == "新题名"
    api("undo", confirmed=True, batch_id=done["batch_id"])
    assert bib(p)["title"] == TITLE


@pytest.mark.parametrize("fmt,suffix", [("ris", "ris"), ("bibtex", "bib"), ("csl", "json"), ("csv", "csv")])
def test_output_selection_is_strict_and_preview_is_not_exported(app, fmt, suffix):
    e, p, _, api = app
    e.studio_store.upsert_annotation(kb="theory", relative_path=NAME, note="秘密材料")
    a = api("preview", **source([record(volume="42")]))
    req = dict(relative_paths=[NAME], preview_id=a["preview_id"], format=fmt)
    api("export", 400, **req, confirmed_only=True)
    initial = api("export", **req)
    exported = base64.b64decode(initial["content_base64"]).decode("utf-8-sig")
    assert "秘密" not in exported and "/Users/" not in exported
    api(
        "apply",
        confirmed=True,
        preview_id=a["preview_id"],
        changes=[change(title={"mode": "current"}, volume=dict(mode="safe", id=1))],
    )
    req["preview_id"] = api("preview")["preview_id"]
    data = api("export", confirmed_only=True, **req)
    assert data["count"] == 1 and data["filename"].endswith("." + suffix)
    content = base64.b64decode(data["content_base64"])
    assert b"/Users/" not in content and "私人" not in content.decode("utf-8-sig")
    if fmt != "csv":
        assert biblio_formats.parse_bibliography("out." + suffix, content) == [
            {"title": TITLE, "volume": "42"}
        ]
    api("export", 400, **dict(req, relative_paths=["陌生文件.pdf"]))


def test_clear_propagates_to_heading_and_legacy_locators_across_reindex(app):
    e, p, _, api = app
    st = e.studio_store
    st.upsert_annotation(kb="theory", relative_path=NAME, note="原刊 · Vol.3(4):1-7 · DOI: 10.1234/old")
    original = records(e)
    api(
        "apply",
        preview_id=api("preview")["preview_id"],
        confirmed=True,
        changes=[
            change(
                title={"mode": "clear"},
                author={"mode": "clear"},
                doi={"mode": "clear"},
                journal_page_range="25-44",
                year={"mode": "clear"},
                venue="海岸学刊",
            )
        ],
    )
    assert original == records(e)
    for force in (False, True):
        assert not e.sync_theory(force_reindex=force).errors
        doc = e.theory_store.indexed_source(str(p.resolve()))
        assert doc["title"] == p.stem and not doc["author"]
        item = bib(p)
        assert not item["title"] and not item["author"] and not item["year"] and "doi" not in item
        t = _registry()
        listing = t["list_theory_sources"]()
        hit = t["search_theory"](query="对照记录", mode="keyword", rerank=False)
        for message in [listing, hit]:
            assert "10.1234/old" not in message and "海岸学刊" in message and "25-44" in message
        assert "10.1234/old" in st.get_annotation("theory", NAME)["note"]


def test_safe_batch_revalidates_unselected_sources_and_file_set(app):
    e, p, _, api = app
    another = e.config.theory_dir / "其他文件.pdf"
    make(another, variant="的续篇")
    assert not e.sync_theory().errors
    payload = source(
        [
            dict(
                title=TITLE,
                issued={"date-parts": [[2025]]},
                author=[{"literal": "张岚"}, {"literal": "李川"}],
                volume="23",
            )
        ]
    )
    first = api("preview", **payload)
    firstrow = next(row for row in first["rows"] if row["relative_path"] == NAME)
    assert "volume" in firstrow["matches"][0]["safe"]
    api(
        "apply",
        confirmed=True,
        preview_id=api("preview")["preview_id"],
        changes=[change(another.name, title=TITLE)],
    )
    cmd = dict(
        confirmed=True, preview_id=first["preview_id"], changes=[change(volume=dict(mode="safe", id=1))]
    )
    api("apply", 400, **cmd)
    assert "volume" not in bib(p)
    assert all(r["status"] == "ambiguous" for r in api("preview", **payload)["rows"])


def test_latin_word_boundaries_and_page_disagreement():
    def match(current, external):
        row = dict(
            current=current, automatic=current, confirmed={}, conflicts={}, matches=[], status="manual"
        )
        bibliography._matches([row], [external])
        return row

    original = dict(title="Now Here", author="van der Meer, Ellen", year="2025", journal_page_range="1-8")
    assert match(original, dict(original, title="Nowhere"))["status"] == "unmatched"
    assert match(original, dict(original, author="Vandermeer, Ellen"))["status"] == "ambiguous"
    different = match(original, dict(original, doi="10.1234/other", journal_page_range="55-70"))
    assert different["status"] == "ambiguous" and not different["matches"][0]["safe"]


def test_sole_online_first_year_is_not_a_safe_overwrite(app):
    e, p, _, api = app
    st = e.studio_store
    st.upsert_annotation(kb="theory", relative_path=NAME, year_or_date="2024")
    with e.theory_store._conn as db:
        db.execute("UPDATE journal_metadata SET payload=json_remove(payload,'$.fields.year')")
    row = api("preview", **source([record()]))["rows"][0]
    assert not row["current"]["year"] and "year" in row["conflicts"]
    assert "year" not in row["matches"][0]["safe"]


def test_identical_book_reloads_as_link_without_private_key_or_overwriting(app):
    e, p, _, api = app
    first = api("preview", **source([record(volume="37", id="private-zotero-key")]))
    api(
        "apply",
        preview_id=first["preview_id"],
        confirmed=True,
        changes=[change(volume={"mode": "safe", "id": 1})],
    )
    state = e.studio_store.bibliography_state(NAME)
    assert "private-zotero-key" not in state and "秘密批注" not in state
    assert json.loads(state)["fields"]["volume"]["source"] == "csl"
    second = api("preview", **source([record(volume="37", id="different-id")]))
    m = second["rows"][0]["matches"][0]
    assert "曾采用" in m["reason"] and "volume" not in m["safe"]
    assert "_links" not in str(second) and "private-zotero-key" not in str(second)
    assert bib(p)["volume"] == "37"


def test_match_shortcut_does_not_admit_unsupported_edition_or_project(app):
    e, p, _, api = app
    a = api("preview", **source([record(), record(volume="28")]))
    assert a["rows"][0]["status"] == "ambiguous"
    for fields in (
        {"note": {"mode": "manual", "value": "不能保存到私人列"}},
        {"issue": {"mode": "external", "id": True}},
        {"issue": {"mode": "external", "id": 1}, "volume": {"mode": "external", "id": 2}},
        {"issue": {"mode": "safe", "id": 2}},
        {"title": {"mode": "manual", "value": "标题"}},
        {"doi": {"mode": "suggested"}},
    ):
        api(
            "apply",
            400,
            confirmed=True,
            preview_id=a["preview_id"],
            changes=[dict(relative_path=NAME, fields=fields)],
        )
    assert not e.studio_store.bibliography_state(NAME)
    assert "confirmed_fields" not in bib(p)


def test_undo_removes_only_new_empty_annotation(app):
    e, p, _, api = app
    db = e.studio_store
    db.delete_annotation("theory", NAME)
    first = api("preview")
    batch = api(
        "apply", preview_id=first["preview_id"], confirmed=True, changes=[change(venue="回退测试期刊")]
    )
    api("undo", batch_id=batch["batch_id"], confirmed=True)
    assert ("", NAME) not in db.list_annotations("theory")
