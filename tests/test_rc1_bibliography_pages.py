"""A matching DOI cannot prove where a continued article ends."""

import base64
import json

import pymupdf
import pytest

from paper_rag import bibliography
from paper_rag.feedback import InputProblem
from tests.test_v28_bibliography import app as app
from tests.test_v28_bibliography import change
from tests.test_v28_bibliography import mcp_env as mcp_env

DOI = "10.2345/sample.9876"
TITLE = "河道疏浚的协调过程"
NAME = "无印刷边码.pdf"
KEY = "journal_page_range"


def no_folios(path):
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        lines = [
            "《示例刊物》2024年第3期",
            TITLE,
            "张岚",
            "摘要：仅作合成资料。",
            "关键词：协调",
            f"DOI：{DOI}",
            *["从项目启动到工程验收。" for _ in range(7)],
        ]
        for i, line in enumerate(lines):
            page.insert_text((60, 40 + i * 36), line, fontsize=20 if i == 1 else 11, fontname="china-s")
        pdf.save(path)


@pytest.mark.parametrize(
    "filename,text,expected",
    [
        ("example.json", json.dumps([{"DOI": DOI, "page": "15-32+68"}]), "15-32+68"),
        ("example.json", json.dumps([{"DOI": DOI, "page": "15-32，68"}]), "15-32,68"),
        ("example.ris", f"TY  - JOUR\nDO  - {DOI}\nSP  - 15-32+68\nER  -\n", "15-32+68"),
        ("example.bib", "@article{example,doi={" + DOI + "},pages={15--32,68--70}}", "15-32,68-70"),
    ],
)
def test_noncontiguous_pages_cannot_be_batch_accepted(app, filename, text, expected):
    engine, _, _, api = app
    path = engine.config.theory_dir / NAME
    no_folios(path)
    before = path.read_bytes()
    assert not engine.sync_theory().errors
    preview = api(
        "preview",
        filename=filename,
        content_base64=base64.b64encode(text.encode()).decode(),
        relative_paths=[NAME],
    )
    (row,) = preview["rows"]
    assert not row["suggested_page_range"] and not row["current"].get(KEY)
    (match,) = row["matches"]
    assert row["status"] == "matched" and not match["conflicts"]
    assert match["fields"][KEY] == expected and "doi" in match["safe"] and KEY not in match["safe"]
    args = dict(
        preview_id=preview["preview_id"],
        changes=[change(NAME, doi=dict(mode="safe", id=1), journal_page_range=dict(mode="safe", id=1))],
    )
    assert "不连续刊页" in api("plan", 400, **args)["error"]
    api("apply", 400, confirmed=True, **args)
    assert not engine.studio_store.bibliography_state(NAME)
    args["changes"][0]["fields"][KEY]["mode"] = "external"
    assert api("plan", **args)["fields"] == 2
    result = api("apply", confirmed=True, **args)
    saved = json.loads(engine.studio_store.bibliography_state(NAME))
    assert saved["fields"][KEY]["value"] == expected
    api("undo", batch_id=result["batch_id"], confirmed=True)
    assert not engine.studio_store.bibliography_state(NAME) and path.read_bytes() == before


@pytest.mark.parametrize("local,guess", [("", "15-32+68"), ("15-32+68", ""), ("", "")])
def test_matching_or_absent_estimate_cannot_bypass_guard(local, guess):
    current = {"doi": DOI, KEY: local}
    row = dict(
        current=current,
        automatic=current,
        confirmed={},
        conflicts={},
        matches=[],
        status="manual",
        suggested_page_range=guess,
    )
    bibliography._matches([row], [{"doi": DOI, KEY: "15-32+68"}])
    (match,) = row["matches"]
    assert not match["conflicts"] and match["safe"] == ["doi"]
    # A stale in-memory suggestion must not authorize a write.
    match["safe"].append(KEY)
    with pytest.raises(InputProblem, match="不连续刊页"):
        bibliography._selection(row, {KEY: dict(mode="safe", id=1)}, "csl", {})


@pytest.mark.parametrize("pages", ["15-32", "98", "S1-S8", "iii-viii"])
def test_contiguous_or_single_page_still_eligible(pages):
    current = {"doi": DOI}
    row = dict(current=current, automatic=current, confirmed={}, conflicts={}, matches=[], status="manual")
    bibliography._matches([row], [{"doi": DOI, KEY: pages}])
    assert KEY in row["matches"][0]["safe"]


def test_only_start_page_is_not_safely_confirmable_for_long_pdf(app):
    e, _, _, api = app
    path = e.config.theory_dir / NAME
    no_folios(path)
    with pymupdf.open(path) as document:
        document.new_page().insert_text((60, 60), "Further discussion.")
        document.saveIncr()
    assert not e.sync_theory().errors
    raw = json.dumps([{"DOI": DOI, "page": "56", "volume": 7}]).encode()
    preview = api(
        "preview",
        filename="example.json",
        content_base64=base64.b64encode(raw).decode(),
        relative_paths=[NAME],
    )
    (row,) = preview["rows"]
    (match,) = row["matches"]
    assert row["pdf_page_count"] == 2 and not row["suggested_page_range"]
    assert "只有起页" in match["page_warning"]
    assert KEY not in match["safe"] and "volume" in match["safe"]
    api(
        "apply",
        400,
        confirmed=True,
        preview_id=preview["preview_id"],
        changes=[change(NAME, journal_page_range=dict(mode="safe", id=1))],
    )
    assert not e.studio_store.bibliography_state(NAME)


def test_two_engines_rebuild_cannot_replay_withdrawn_manual_title(tmp_path):
    from contextlib import closing

    from tests.test_rag_pipeline import _make_text_pdf, _write_test_config
    from tests.test_review_pipeline import make_engine

    config = _write_test_config(tmp_path)
    with closing(make_engine(config)) as studio, closing(make_engine(config)) as worker:
        pdf = studio.config.theory_dir / "original.pdf"
        _make_text_pdf(pdf, ["The native publication report.\nAnother line detailing the case."])
        original = pdf.read_bytes()
        assert not studio.sync_theory().errors
        service = bibliography.Bibliographies()

        def api(action, **args):
            return service.run(studio, action, dict(kb="theory", **args))

        title = "ManualOverride732"
        initial = api("preview")
        saved = api(
            "apply",
            preview_id=initial["preview_id"],
            confirmed=True,
            changes=[change(pdf.name, title=title)],
        )
        preview = api("preview")
        checked = []

        def pause(evt):
            if evt.get("substage") != "parsing" or checked:
                return
            checked.append(True)
            with pytest.raises(InputProblem, match="正在同步"):
                api("undo", confirmed=True, batch_id=saved["batch_id"])
            with pytest.raises(InputProblem, match="正在同步"):
                api(
                    "apply",
                    confirmed=True,
                    preview_id=preview["preview_id"],
                    changes=[change(pdf.name, title="OtherTitle")],
                )

        # Propagate failed assertions in event callbacks even if a file error was collected.
        assert not worker.sync_theory(force_reindex=True, event_cb=pause).errors and checked
        assert studio.search_theory(title, mode="keyword", rerank=False)
        api("undo", confirmed=True, batch_id=saved["batch_id"])
        assert not worker.sync_theory().errors
        assert not studio.search_theory(title, mode="keyword", rerank=False)
        assert api("preview")["rows"][0]["current"]["title"] == initial["rows"][0]["current"]["title"]
        assert pdf.read_bytes() == original


def test_fallback_filename_is_not_a_title_key_or_exported_reference(app):
    from tests.test_v28_bibliography import source

    e, _, _, api = app
    pdf = e.config.theory_dir / "本机扫描编号.pdf"
    with pymupdf.open() as doc:
        for _ in range(e.config.parsing.auto_local_ocr_max_pages + 1):
            doc.new_page()
        doc.set_metadata({"title": "Job_356.PS"})
        doc.save(pdf)
    assert not e.sync_theory().errors
    options = dict(relative_paths=[pdf.name], **source([{"title": pdf.stem, "DOI": DOI}]))
    preview = api("preview", **options)
    (row,) = preview["rows"]
    assert row["filename_title"] and row["status"] == "unmatched" and not row["matches"]
    api("export", 400, relative_paths=[pdf.name], format="csl", preview_id=preview["preview_id"])
    # Researchers can still explicitly decide the title is correct.
    api(
        "apply",
        confirmed=True,
        preview_id=preview["preview_id"],
        changes=[change(pdf.name, title={"mode": "current"})],
    )
    checked = api("preview", **options)
    assert len(checked["rows"][0]["matches"]) == 1
    out = api("export", relative_paths=[pdf.name], format="csl", preview_id=checked["preview_id"])
    assert json.loads(base64.b64decode(out["content_base64"]))[0]["title"] == pdf.stem
