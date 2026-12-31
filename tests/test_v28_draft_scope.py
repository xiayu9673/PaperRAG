"""Source roles are separate from material type, edition, author or truth."""

import hashlib
import json
import re

import pytest
from starlette.testclient import TestClient

from paper_rag import source_roles, web_server
from tests.test_rag_pipeline import _make_text_pdf
from tests.test_v27_compact_delivery import _isolated, _tools
from tests.test_v27_compact_delivery import project as project

FOLDER = "02_田野笔记"
DRAFT = f"{FOLDER}/山谷案例分析报告（个人精校版）.md"
FIELD = f"{FOLDER}/值守记录.txt"
TAGGED = f"{FOLDER}/笔记二.txt"
OVERRIDE = f"{FOLDER}/水源研究报告初稿.md"
KEY = "渡口开航"


def _write(root, rel, text=KEY):
    path = root / rel
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(text, encoding="utf8")
    return path


@pytest.fixture
def scope(tmp_path):
    with _isolated(tmp_path) as e:
        alpha = e.config.primary_dir / "Alpha"
        _write(alpha, DRAFT, "受访者：" + KEY + "。作者推断。")
        _write(alpha, TAGGED, KEY + "，作者观点。")
        _write(alpha, FIELD, "船夫说：" + KEY + "仍未批准。")
        _write(alpha, OVERRIDE, KEY + "，附件。")
        _write(e.config.primary_dir / "Beta", TAGGED, KEY + "，另一项目。")
        _write(e.config.theory_dir, DRAFT, KEY + "，同名公开论文。")
        for rel, tag in ((TAGGED, "作者旧稿"), (OVERRIDE, "原始资料")):
            e.studio_store.upsert_annotation(
                kb="primary", project="Alpha", relative_path=rel, tags=[tag, "保留"]
            )
        assert not e.sync_primary().errors and not e.sync_theory().errors
        yield e


@pytest.mark.parametrize(
    "name",
    [
        "乡村案例分析报告（终稿）.docx",
        "论文初稿.md",
        "05_阶段成稿与分析报告/文稿.docx",
        "课题研究报告修订稿.pdf",
        "论文草稿/附件.txt",
        "旧稿.md",
        "引水调研报告（个人精校版）.ocr.md",
    ],
)
def test_recognition_is_conservative_and_reversible(name):
    assert source_roles.basis(name, {}) == "name"
    assert not source_roles.basis(name, {"tags": ["原始资料"]})
    assert source_roles.basis(name, {"tags": ["作者旧稿"]}) == "marked"
    for kind in ("interview", "minutes", "fieldnote", "policy"):
        assert not source_roles.basis(name, {"material_kind": kind})


@pytest.mark.parametrize(
    "name",
    [
        "调查报告.docx",
        "通讯.txt",
        "预算执行报告（修订稿）.pdf",
        "03_政策与档案/调研报告初稿.pdf",
        "手写草稿纸.txt",
        "张三-理论.docx",
        "会议纪要.txt",
        "论文初稿.srt",
        "忠实校对稿.txt",
        "村委会报告.oxr.md",
        "访谈录音转写稿.md",
        "论文初稿的讨论/通水公示.txt",
    ],
)
def test_no_automatic_demotion_from_common_words(name):
    assert not source_roles.basis(name, {"material_kind": "report", "tags": ["旧稿研究", "旧稿待查"]})


@pytest.mark.parametrize("mode", ["semantic", "keyword", "hybrid"])
@pytest.mark.parametrize("rerank", [True, False])
def test_filter_before_ranking_without_touching_sibling_project(scope, mode, rerank, monkeypatch):
    e = scope
    seen = []
    score = e.reranker.score

    def audit(query, documents):
        seen.extend(documents)
        return score(query, documents)

    monkeypatch.setattr(e.reranker, "score", audit)
    opts = dict(query=KEY, mode=mode, top_k=30, rerank=rerank)
    result = e.search_primary(**opts)
    assert {(h.project, h.relative_path) for h in result} == {
        ("Alpha", FIELD),
        ("Alpha", OVERRIDE),
        ("Beta", TAGGED),
    }
    assert all("作者" not in text for text in seen)
    assert {h.relative_path for h in e.search_primary(project="Alpha", draft_scope="only", **opts)} == {
        DRAFT,
        TAGGED,
    }
    assert len(e.search_primary(project="Alpha", draft_scope="include", **opts)) == 4
    assert not e.search_primary(project="Alpha", source_keys={("Alpha", DRAFT)}, **opts)
    assert len(e.search_theory(**opts)) == 1


def test_project_mcp_search_and_literal_modes(scope, project):
    registry = _tools(project)
    search = registry["search_primary"]

    def ranked(**kw):
        raw = search(query=KEY, mode="keyword", project="Alpha", top_k=20, rerank=False, **kw)
        if project:
            names = {h["relative_path"] for h in json.loads(raw)["hits"]}
        else:
            names = set(re.findall(r"^### .*?\(`([^`]+)`\)", raw, re.M))
        return names, raw

    for args in ({}, {"edition": "original"}, {"queries": ["批准", KEY], "group_by_source": True}):
        names, raw = ranked(**args)
        assert names == {FIELD, OVERRIDE} and "exclude_drafts" in raw
        assert "作者推断" not in raw and "另一项目" not in raw
    names, raw = ranked(exclude_drafts=False)
    assert names == {FIELD, OVERRIDE, TAGGED, DRAFT}
    assert "疑似作者旧稿" in raw and "另核原始证据" in raw
    assert ranked(source_tier="working_draft")[0] == {DRAFT, TAGGED}
    assert ranked(exclude_drafts=False, speaker="受访者")[0] == set()
    assert ranked(tag="保留")[0] == {OVERRIDE}
    result = json.loads(
        search(query=KEY, mode="keyword", project="Alpha", cross_interview=True, rerank=False)
    )
    assert all(h["relative_path"] not in {DRAFT, TAGGED} for h in result["hits"])
    assert result["excluded_drafts"] == 2
    assert "取消排除" in search(
        query=KEY, project="Alpha", exclude_drafts=True, source_tier="working_draft"
    )
    literal = dict(query=KEY, project="Alpha", mode="literal", max_bytes=20000)
    result = json.loads(search(**literal))
    assert result["total"] == 4 and {
        x["relative_path"] for x in result["hits"] if x.get("draft_basis")
    } == {DRAFT, TAGGED}
    assert json.loads(search(**literal, exclude_drafts=True))["total"] == 2
    docs = json.loads(registry["list_primary_sources"](project="Alpha"))["documents"]
    assert {d["relative_path"] for d in docs if d.get("source_tier") == "working_draft"} == {DRAFT, TAGGED}
    assert "疑似作者旧稿" in registry["read_document_excerpt"](
        project="Alpha", kb="primary", relative_path=DRAFT
    )
    assert scope.studio_store.get_annotation("primary", DRAFT, "Alpha")["tags"] == []


def test_pollution_cannot_consume_the_candidate_budget(tmp_path):
    with _isolated(tmp_path) as e:
        root = e.config.primary_dir / "Alpha"
        _write(root, FIELD, "附近村民反映" + KEY + "尚未获批。")
        for n in range(80):
            _write(root, f"作者旧稿/{n:02}.md", KEY * 8)
        assert not e.sync_primary().errors
        for connection in (None, "Alpha"):
            search = _tools(connection)["search_primary"]
            for mode in ("hybrid", "keyword"):
                answer = search(project="Alpha", query=KEY, top_k=1, mode=mode, rerank=True)
                assert FIELD in answer and "尚未获批" in answer
                assert "作者旧稿/" not in answer


def test_label_survives_sync_and_cross_library_request(scope):
    e = scope
    f = e.config.primary_dir / "Alpha" / FIELD
    before = f.read_bytes()
    with TestClient(web_server.create_app(engine=e)) as client:

        def search(**opts):
            payload = dict(query=KEY, kb="all", mode="keyword", rerank=False, top_k=25)
            payload.update(opts)
            return client.post("/api/search", json=payload)

        def annotate(tags):
            return client.put(
                "/api/annotations", json=dict(project="Alpha", kb="primary", relative_path=FIELD, tags=tags)
            )

        assert annotate(["原始资料", "作者旧稿"]).status_code == 400
        assert annotate(["保留", "作者旧稿"]).status_code == 200
        assert not e.sync_primary().errors
        info = search().json()
        assert info["drafts_excluded"]
        assert {h["relative_path"] for h in info["hits"] if h["kb"] == "theory"} == {DRAFT}
        assert FIELD not in {h["relative_path"] for h in info["hits"]}
        assert search(draft_scope="only").status_code == 400
        assert search(kb="primary", draft_scope="wrong").status_code == 400
        hits = search(kb="primary", project="Alpha", draft_scope="only").json()["hits"]
        assert {h["relative_path"] for h in hits} == {DRAFT, FIELD, TAGGED}
        assert all(h["draft_label"] for h in hits)
        assert annotate(["保留", "原始资料"]).status_code == 200
        assert FIELD in {h["relative_path"] for h in search().json()["hits"]}
        assert e.studio_store.get_annotation("primary", FIELD, "Alpha")["tags"] == ["保留", "原始资料"]
        assert f.read_bytes() == before


def test_ocr_and_pdf_share_use_but_not_other_projects(tmp_path):
    with _isolated(tmp_path) as e:
        folder = e.config.primary_dir / "Alpha"
        folder.mkdir()
        pdf = folder / "record.pdf"
        _make_text_pdf(pdf, ["Synthetic mainland ferry service."])
        text = "> - PaperRAG-PDF-SHA256: " + hashlib.sha256(pdf.read_bytes()).hexdigest() + "\n\n" + KEY
        _write(folder, "record.ocr.md", text)
        e.studio_store.upsert_annotation(
            kb="primary", project="Alpha", relative_path=pdf.name, tags=["作者旧稿"]
        )
        assert not e.sync_primary().errors
        assert not e.search_primary(KEY, project="Alpha", mode="keyword", rerank=False)
        hits = e.search_primary(KEY, project="Alpha", draft_scope="only", mode="keyword", rerank=False)
        assert hits and all(h.draft_basis == "marked" for h in hits)


def test_empty_project_cannot_bypass_draft_screen(scope):
    search = _tools(None)["search_primary"]
    for project_arg in (None, ""):
        actual = search(query=KEY, mode="keyword", project=project_arg, rerank=False, top_k=20)
        assert "作者推断" not in actual and "作者观点" not in actual
        assert "另一项目" in actual and "仍未批准" in actual
        only = search(query=KEY, mode="keyword", project=project_arg, rerank=False, source_tier="working_draft")
        assert "作者推断" in only and "作者观点" in only and "另一项目" not in only


def test_ordinary_quotes_come_before_drafts_and_do_not_upgrade(scope):
    from paper_rag import mcp_server
    from paper_rag.research.catalog import Scope
    from paper_rag.research.verification import lookup_unregistered_quote, verify

    folder = scope.config.primary_dir / "Alpha"
    quote = "一号仓暂时由水站管理"
    for n in range(4):
        _write(folder, f"00_论文草稿/{n}.txt", quote)
    assert not scope.sync_primary().errors
    s = Scope(scope, *mcp_server.get_review_bundle(), "Alpha")
    _write(folder, "现场档案.txt", quote)
    assert not scope.sync_primary().errors
    lead = verify(s.catalog("primary"), [quote])["results"][0]
    assert lead["status"] == "needs_source" and not lead["verified"]
    assert lead["candidates"][0]["relative_path"] == "现场档案.txt"
    assert all("疑似" in x["source_notice"] for x in lead["candidates"][1:])
    only = lookup_unregistered_quote(s, "作者观点")
    assert only["status"] == "kb_exact_match" and not only["verified"]
    assert "另核原始证据" in only["note"]


@pytest.mark.parametrize("literal", [True, False])
def test_draft_changes_invalidate_paged_search(scope, literal):
    for i in range(9):
        _write(scope.config.primary_dir / "Alpha", f"附件{i}.txt", KEY * 3)
    scope.sync_primary()
    search = _tools("Alpha")["search_primary"]
    kwargs = dict(
        query=KEY,
        project="Alpha",
        mode="literal" if literal else "keyword",
        exclude_drafts=True,
        max_bytes=1500,
        rerank=False,
    )
    first = json.loads(search(**kwargs))
    assert first.get("next_cursor")
    scope.studio_store.upsert_annotation(
        kb="primary", project="Alpha", relative_path=FIELD, tags=["作者旧稿"]
    )
    again = json.loads(search(**kwargs, cursor=first["next_cursor"]))
    assert not again.get("hits") and again.get("error")


def test_changing_role_during_inference_invalidates_delivery(scope, monkeypatch):
    from paper_rag.feedback import InputProblem

    score = scope.reranker.score

    def delayed(query, texts):
        scope.studio_store.upsert_annotation(
            kb="primary", project="Alpha", relative_path=FIELD, tags=["作者旧稿"]
        )
        return score(query, texts)

    monkeypatch.setattr(scope.reranker, "score", delayed)
    with pytest.raises(InputProblem, match="用途已变化"):
        scope.search_primary(KEY, project="Alpha", mode="keyword", rerank=True)


def test_capitalized_pdf_and_ocr_have_one_role(tmp_path):
    with _isolated(tmp_path) as e:
        root = e.config.primary_dir / "Alpha"
        root.mkdir()
        source = root / "Map.PDF"
        _make_text_pdf(source, ["Waterway profile."])
        sha = hashlib.sha256(source.read_bytes()).hexdigest()
        _write(root, "Map.ocr.md", "> - PaperRAG-PDF-SHA256: " + sha + "\n\n" + KEY)
        assert not e.sync_primary().errors
        e.studio_store.upsert_annotation(
            kb="primary", project="Alpha", relative_path=source.name, tags=["作者旧稿"]
        )
        for connection in [None, "Alpha"]:
            search = _tools(connection)["search_primary"]
            assert "Map.ocr.md" not in search(project="Alpha", query=KEY, mode="keyword", rerank=False)
            assert "Map.ocr.md" in search(
                project="Alpha", query=KEY, mode="keyword", rerank=False, exclude_drafts=False
            )
