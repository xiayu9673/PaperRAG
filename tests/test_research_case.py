"""One synthetic argument from discovery through handoff and blind spots."""

import base64
import io

from docx import Document

from paper_rag.research.reading import pin
from tests.test_backup import library as library
from tests.test_evidence_workbench import Studio
from tests.test_research_notebook import connection
from tests.test_review_pipeline import approve, post


def manuscript(statement):
    doc = Document()
    doc.add_heading("议事与支配权", 1)
    doc.add_paragraph(statement + "参与讨论。地址为“青河村”。")
    out = io.BytesIO()
    doc.save(out)
    return dict(suffix=".docx", data=base64.b64encode(out.getvalue()).decode())


def test_single_claim_select_review_change_recheck(library):
    engine, c, _ = library
    s = Studio(c, engine.config)
    root = engine.config.primary_dir / "Alpha"
    (root / "审批记录.md").write_text("# 支出\n\n联席会议可以讨论，仍由各村单独审批。", "utf8")
    (engine.config.theory_dir / "界定.md").write_text("# 定义\n\n议事权与最终否决权不同。", "utf8")
    assert not engine.sync_primary().errors and not engine.sync_theory().errors
    scope = approve(c)
    post(c, "confirm", scope)
    book = s.call("research/create", title="审批权", question="谁决定付款？", works=["正文", "报告"])[
        "id"
    ]
    call = connection(c, s, book)
    definition = call("search_theory", query="否决权", mode="keyword", rerank=False)
    assert definition["hits"]
    excerpt = call("search_primary", queries=["青河村", "单独审批"], mode="keyword", rerank=False)
    assert len(excerpt["hits"]) >= 2
    counter = next(x for x in excerpt["hits"] if x["relative_path"] == "审批记录.md")
    site = next(x for x in excerpt["hits"] if x["edition"] == "confirmed")
    refs = []
    for h, q, role in [(counter, "仍由各村单独审批。", "反例"), (site, "青河村", "背景")]:
        src = pin(h)
        ev = call("get_chunk_context", **src, chunk_index=h["chunk_index"])
        assert q in str(ev)
        args = {"quote": q, **src}
        if h is site:
            args["speaker_hint"] = "说话人 2"
        res = call("verify_quotes", quotes=[args])["results"][0]
        assert res["verified"], res
        refs.append({**args, "proof": res["proof"], "role": role})
    data = dict(
        title="不能由议事推断支配权",
        statement="有共同讨论的记录，审批权转移仍待补证。",
        scope_limit="仅本次采购",
        references=refs,
        work="正文",
        paragraph="第 2 段",
        deliveries=[definition["delivery_id"], excerpt["delivery_id"]],
    )
    candidate = call("save_research_entry", kind="claim", request_id="claim1", data=data)
    assert candidate.get("id"), candidate
    s.call(
        "research/decision",
        book=book,
        decision="accepted",
        entry_id=candidate["id"],
        request_id="author1",
        confirmed=True,
    )
    updated = manuscript("全部村庄")
    report = s.call(
        "research/audit", book=book, document=updated, baseline=manuscript("部分村庄"), work="正文"
    )
    assert report["quotes"][0]["source_match"] and not report["affected"]
    reviewer = connection(c, s, book, manuscript=report["version"])
    change = reviewer("audit_manuscript_citations", version=report["version"])
    assert "范围" in str(change["changes"])
    assert reviewer("get_research_brief")["entries"][0]["state"] == "accepted"
    post(c, "unconfirm", scope)
    assert reviewer("get_research_brief")["entries"][0]["state"] == "needs_recheck"
    report = s.call("research/audit", book=book, document=updated, baseline=updated, work="正文")
    assert report["affected"] and not report["quotes"][0]["source_match"]


def test_scanned_supplement_context_does_not_wrap(tmp_path):
    from starlette.testclient import TestClient

    from paper_rag import backup
    from paper_rag.research.catalog import Scope
    from paper_rag.review_core import ReviewCore
    from paper_rag.review_index import ReviewIndex
    from paper_rag.web_server import create_app
    from tests.test_page_ocr import FINAL, NAME, OCR, accepted, mixed
    from tests.test_rag_pipeline import _write_test_config
    from tests.test_research_scope import tools
    from tests.test_review_pipeline import make_engine

    engine = make_engine(_write_test_config(tmp_path))
    core = ReviewCore(engine)
    idx = ReviewIndex(engine, core)
    try:
        project = engine.config.primary_dir / "Alpha"
        project.mkdir()
        path = project / NAME
        mixed(path)
        assert not engine.sync_primary().errors
        with TestClient(
            create_app(engine=engine, local_ocr_override=lambda images: [OCR] * len(images))
        ) as c:
            c.headers.update({"X-PaperRAG-Library": backup.workspace(engine.config)})
            scope = dict(kb="primary", project="Alpha", rel_path=NAME)
            opened = accepted(c, "open", **scope)
            accepted(c, "ocr", token=opened["token"], page=2)
            accepted(c, "save", token=opened["token"], confirmed=True, pages=[2], texts={"2": FINAL})
            call, _ = tools(Scope(engine, core, idx, "Alpha"))
            hit = call("search_primary", mode="keyword", query=FINAL, exact_phrase=FINAL)["hits"][0]
            page = call("read_document_excerpt", **pin(hit), page_start=2, page_end=2)
            assert FINAL in str(page) and "Last page" not in str(page)
            near = call("get_chunk_context", **pin(hit), chunk_index=hit["chunk_index"], window=8)
            assert FINAL in str(near) and "Last page" not in str(near)
    finally:
        idx.close()
        engine.close()
