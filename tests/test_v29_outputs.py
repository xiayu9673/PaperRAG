"""Synthetic evidence, template, draft import and local first-scan regressions."""

import base64
import json
from contextlib import closing

import pytest
from starlette.testclient import TestClient

from paper_rag.config import add_mounted_primary_project
from paper_rag.review_core import ReviewCore
from paper_rag.studio_db import PRIMARY_OUTPUT_SUBKB
from paper_rag.web_server import create_app
from tests.test_backup import library as library
from tests.test_backup import restore, run
from tests.test_rag_pipeline import _write_test_config
from tests.test_research_notebook import connection
from tests.test_review_jobs import BASE, OPEN, post
from tests.test_review_jobs import review as review
from tests.test_review_pipeline import make_engine
from tests.test_v27_agent_evidence import candidate, scenario
from tests.test_v27_compact_delivery import _isolated, _tools
from tests.test_v27_compact_delivery import project as project
from tests.test_v27_import_flow import claim, preview, setup_book
from tests.test_v28_material_verification import _put

ALIAS = "05_阶段成稿与分析报告"
PHRASE = "仅试行一次，尚未常态化。"


def annotate(engine, path, tags):
    engine.studio_store.upsert_annotation(kb="primary", project="Alpha", relative_path=path, tags=tags)


@pytest.mark.parametrize("folder", [ALIAS, PRIMARY_OUTPUT_SUBKB])
def test_existing_project_opt_in_and_alias_reuse(library, folder):
    engine, client, _ = library
    create = client.post("/api/project/create", json={"project": "New"}).json()
    assert len(create["created_sub_kbs"]) == 5 and create["created_sub_kbs"][-1] == PRIMARY_OUTPUT_SUBKB
    root = engine.config.primary_dir / "Alpha"
    engine.seed_primary_project_templates("Alpha", preserve_existing=True)
    assert not (root / PRIMARY_OUTPUT_SUBKB).exists()
    args = dict(kb="primary", project="Alpha", description="自定说明")
    first = client.post("/api/subkb/create", json=dict(args, sub_kb=folder)).json()
    assert first["ok"] and first["sub_kb"] == folder
    second = client.post(
        "/api/subkb/create", json=dict(args, sub_kb=PRIMARY_OUTPUT_SUBKB, description="新")
    ).json()
    assert second["ok"] and second["reused"] and second["sub_kb"] == folder
    assert not engine.seed_primary_project_templates("Alpha")
    assert [x.name for x in root.glob("05_*")] == [folder]
    settings = engine.studio_store.list_sub_kb_settings("primary", project="Alpha")
    assert [s["description"] for s in settings if s["sub_kb"] == folder] == ["自定说明"]


@pytest.mark.parametrize("light", [True, False])
def test_new_template_recognition_and_backup_do_not_change_tag(library, light):
    engine, client, _ = library
    path = PRIMARY_OUTPUT_SUBKB + "/归档/甲.md"
    src = _put(engine.config.primary_dir / "Alpha", path, PHRASE)
    assert not engine.sync_primary().errors
    assert engine.get_studio_overview()["summary"]["working_draft_count"] == 1
    assert path not in [f["rel_path"] for f in post(client, "list", dict(project="Alpha"))["files"]]
    assert not client.post(
        BASE + "job_preview", json=dict(project="Alpha", paths=[path], mode="agent", agent="codex")
    ).is_success
    annotate(engine, path, ["原始资料", "保留"])
    assert not engine.sync_primary(force_reindex=True).errors
    assert engine.get_studio_overview()["summary"]["working_draft_count"] == 0
    assert src.read_text(encoding="utf8") == PHRASE
    restore(client, run(client, "create", light=light))
    with closing(make_engine(engine.config.config_path)) as reopened:
        assert reopened.studio_store.get_annotation("primary", path, "Alpha")["tags"] == ["原始资料", "保留"]
        assert not reopened.sync_primary().errors
        assert reopened.get_studio_overview()["summary"]["working_draft_count"] == 0
        annotate(reopened, path, ["保留"])
        assert reopened.get_studio_overview()["summary"]["working_draft_count"] == 1


def test_readonly_output_local_override_and_cancelled_suggestions(tmp_path):
    cfg = _write_test_config(tmp_path)
    mount = tmp_path / "external"
    doc = _put(mount, "中性.md", PHRASE)
    untouched = doc.stat()
    add_mounted_primary_project(cfg, "Other", mount)
    with closing(make_engine(cfg)) as engine, TestClient(create_app(engine=engine)) as client:
        assert not client.post(
            "/api/subkb/create", json=dict(kb="primary", project="Other", sub_kb=PRIMARY_OUTPUT_SUBKB)
        ).is_success
        assert client.put(
            "/api/annotations",
            json=dict(kb="primary", project="Other", relative_path=doc.name, tags=["作者旧稿"]),
        ).is_success
        assert engine.get_studio_overview()["summary"]["working_draft_count"] == 1
        assert list(mount.iterdir()) == [doc] and doc.stat().st_mtime_ns == untouched.st_mtime_ns
        assert doc.read_text("utf8") == PHRASE
        target = engine.config.primary_dir / "Alpha"
        target.mkdir()
        result = client.post(
            "/api/file/classify",
            data={"project": "Alpha"},
            files=[("files", (name, PHRASE.encode())) for name in ("论文初稿.md", "外部调研报告.txt")],
        ).json()["items"]
        assert result[0]["suggest_output"] and not result[1].get("suggest_output")
        assert not list(target.iterdir())


@pytest.mark.parametrize("by_name", [True, False])
def test_verified_counts_candidates_and_ranking(tmp_path, project, by_name):
    with _isolated(tmp_path) as e:
        folder = e.config.primary_dir / "Alpha"
        output = (PRIMARY_OUTPUT_SUBKB + "/文稿/" if by_name else "02_田野笔记/") + "记录.md"
        original = "03_政策与档案/简报.md"
        _put(folder, output, PHRASE)
        _put(folder, original, PHRASE)
        _put(e.config.primary_dir / "Beta", "绝不跨项目.md", PHRASE)
        if not by_name:
            annotate(e, output, ["作者旧稿"])
        assert not e.sync_primary().errors
        tools = _tools(project)
        both = [dict(quote=PHRASE, relative_path=path) for path in (output, original)]
        data = json.loads(tools["verify_quotes"](quotes=both + [PHRASE], project="Alpha"))
        draft, source, lead = data["results"]
        assert data["verified"] == 1 and data["text_matches"] == 2
        assert draft["status"] == source["status"] == "exact_match"
        assert draft["text_match"] and not draft["verified"] and "proof" not in draft
        assert draft["evidence_status"] == "working_draft" and source["evidence_status"] == "verified"
        assert draft["candidates"][0]["relative_path"] == lead["candidates"][0]["relative_path"] == original
        assert "绝不跨项目" not in str(data)
        assert lead["status"] == "needs_source" and not lead["verified"]
        assert source["proof"] and source["verified"]
        search = tools["search_primary"]
        opts = dict(query=PHRASE, project="Alpha", mode="literal")
        assert json.loads(search(**opts, exclude_drafts=True))["total"] == 1
        all_hits = json.loads(search(**opts))["hits"]
        assert [x["relative_path"] for x in all_hits if x.get("source_tier") == "working_draft"] == [output]
        assert [
            h.relative_path for h in e.search_primary(PHRASE, project="Alpha", mode="keyword", rerank=False)
        ] == [original]
        assert [
            h.relative_path
            for h in e.search_primary(
                PHRASE, project="Alpha", draft_scope="only", mode="keyword", rerank=False
            )
        ] == [output]


def test_reclassify_excerpt_revokes_audit_and_invalidates_only_its_use(library):
    engine, client, _ = library
    s, uid, quote, doc = scenario(library)
    book = s.call("research/create", title="写作稿")["id"]
    entry = s.call("research/propose", book=book, kind="paraphrase", data=candidate(uid), request_id="p")[
        "id"
    ]
    s.call(
        "research/decision", book=book, entry_id=entry, decision="accepted", request_id="d", confirmed=True
    )
    manuscript = {"suffix": ".md", "data": base64.b64encode(f"受访者说：“{quote}”".encode()).decode()}
    audit = s.call("research/audit", book=book, document=manuscript)
    call = connection(client, s, book, manuscript=audit["version"], evidence="quotes")
    assert call("audit_manuscript_citations", version=audit["version"], section="quotes")["quotes"]
    annotate(engine, doc.name, ["作者旧稿"])
    assert "quotes" not in call("audit_manuscript_citations", version=audit["version"], section="quotes")
    (row,) = s.call("research/brief", book=book)["entries"]
    assert row["state"] == "needs_recheck" and row["decision"] == "accepted"
    assert row["issues"] == [{"number": 1, "reason": "working_draft"}]
    assert not s.request(
        "research/propose", book=book, kind="claim", data=candidate(uid), request_id="again"
    ).is_success
    newer = s.call("research/audit", book=book, document=manuscript)
    (hit,) = newer["quotes"]
    assert not hit["source_match"] and hit["evidence_status"] == "working_draft"
    data = s.call("output/preview", ids=[uid])
    text = s.call("output/render", ticket=data["ticket"], fmt="text")["text"]
    assert "作者旧稿" in text and "另核原始证据" in text
    annotate(engine, doc.name, ["原始资料"])
    (current,) = s.call("research/brief", book=book)["entries"]
    assert current["state"] == "accepted" and current["history"] == row["history"]


def test_import_never_upgrades_an_author_draft(library):
    engine, _, _ = library
    s, book = setup_book(library)
    annotate(engine, "地方纪要.md", ["作者旧稿"])
    (item,) = preview(s, book, claim())["rows"]
    assert item["status"] != "verified"
    assert "另核原始证据" in item["locators"][0]["note"]


def test_first_scan_can_initialize_but_never_reopens_a_revision_without_proof(review):
    client, engine, provider, source = review
    first = post(client, "scan", OPEN)
    assert first["version"] and first["version"] == post(client, "open", OPEN)["version"]
    refused = client.post(BASE + "scan", json=OPEN)
    assert not refused.is_success and "已有校对记录" in refused.text
    second = post(client, "scan", dict(OPEN, version=first["version"]))
    assert second["added"] == 0
    source.write_text("新文件。", encoding="utf8")
    assert not client.post(BASE + "scan", json=dict(OPEN, version=first["version"])).is_success
    assert not provider.calls
    assert post(client, "open", OPEN)["stale"]


def test_first_scan_must_not_adopt_a_replacement_or_wrong_version(review):
    client, engine, _, path = review
    assert not engine.sync_primary().errors
    assert not client.post(BASE + "scan", json=dict(OPEN, version="unexpected")).is_success
    path.write_text("覆盖。", encoding="utf8")
    assert not client.post(BASE + "scan", json=OPEN).is_success
    assert not ReviewCore(engine).handle("list", {"project": "Alpha"})["counts"]["proposals"]


def test_policy_role_cannot_override_explicit_author_classification(review):
    from paper_rag.review_policy import PolicyLibrary

    client, engine, _, transcript = review
    folder = transcript.parent
    rel = "03_政策与档案/甲地公告.md"
    _put(folder, rel, "青何村供水工程试行。")
    assert not engine.sync_primary().errors
    archive = PolicyLibrary(engine, "Alpha")
    assert archive.search("青何村")
    annotate(engine, rel, ["作者旧稿"])
    assert not archive.search("青何村")
    assert not PolicyLibrary(engine, "Alpha").search("青何村")
    assert post(client, "list", {"project": "Alpha"})["policy_count"] == 0


def test_raw_authored_and_published_quotes_remain_distinct(tmp_path):
    from paper_rag import mcp_server

    with _isolated(tmp_path) as engine:
        root = engine.config.primary_dir / "Alpha"
        raw = "01_访谈转录/问答.txt"
        _put(root, raw, "说话人 1 00:00:00\n" + PHRASE)
        engine.studio_store.set_material_kind("Alpha", raw, "interview")
        assert not engine.sync_primary().errors
        core, index = mcp_server.get_review_bundle()
        ref = dict(project="Alpha", rel_path=raw)
        doc = core.handle("open", ref)
        tool = _tools(None)["verify_quotes"]

        def verify(edition):
            return json.loads(
                tool(
                    project="Alpha",
                    edition=edition,
                    quotes=[dict(relative_path=raw, speaker_hint="说话人 1", quote=PHRASE)],
                )
            )["results"][0]

        original = verify("original")
        assert original["text_match"] and not original["verified"]
        assert original["evidence_status"] == original["status"] == "original_only"
        core.handle("confirm", dict(ref, version=doc["version"]))
        index.refresh("Alpha", raw)
        assert verify("confirmed")["verified"]
        annotate(engine, raw, ["作者旧稿"])
        assert verify("original")["status"] == "original_only"
        draft = verify("confirmed")
        assert not draft["verified"] and draft["evidence_status"] == "working_draft"
        assert core.published("Alpha", raw)
        annotate(engine, raw, [])
        assert verify("confirmed")["verified"]


def test_ledger_paraphrase_does_not_promote_raw_speech_on_manuscript_audit(library):
    from tests.test_evidence_workbench import Studio

    engine, client, _ = library
    s = Studio(client, engine.config)
    quote = "原来叫青何村。"
    key = s.save("甲.txt", quote, edition="original")
    book = s.call("research/create", title="核对来源")["id"]
    proposal = dict(title="名称", statement="访谈提及旧称。", evidence=[dict(id=key, role="支持")])
    eid = s.call("research/propose", book=book, kind="paraphrase", request_id="note", data=proposal)["id"]
    s.call(
        "research/decision", book=book, entry_id=eid, confirmed=True, decision="accepted", request_id="adopt"
    )
    md = dict(suffix=".md", data=base64.b64encode(f"受访者说：“{quote}”".encode()).decode())
    (row,) = s.call("research/audit", book=book, document=md)["quotes"]
    assert row["in_ledger"] and row["text_match"] and not row["source_match"]
    assert row["evidence_status"] == "original_only"
