"""Independent synthetic folios, cover pages, dates and reviewed-field migration."""

from __future__ import annotations

import pytest

from paper_rag import journal_index, journal_pdf
from paper_rag.journal_issue import extract_issue
from tests.test_mcp_confirmed_edition import mcp_env as mcp_env
from tests.test_v27_compact_delivery import _isolated
from tests.test_v28_bibliography import app as app
from tests.test_v28_bibliography import change, record, source
from tests.test_v28_journal_index import bib, fail, records
from tests.test_v28_journal_issue import line, page
from tests.test_v29_abstracts import document


@pytest.mark.parametrize(
    "prefix,suffix", [("总", "第45期"), ("（总第", "４５期）"), ("总第4", "5期"), ("总", "45期")]
)
def test_cumulative_number_on_a_separate_line_never_supplies_issue(prefix, suffix):
    out = extract_issue(
        [
            page(
                1,
                line("社会学研究", 30),
                line("2025年", 30, x=351),
                line(prefix, 47, x=351),
                line(suffix, 64, x=351),
            )
        ]
    )
    assert out["total_issue"] == "45" and out["year"] == "2025"
    assert "issue" not in out and not out["conflicts"]


def test_pair_only_aligned_same_column_mastheads():
    a = line("2026年第", 22, x=30, column=1)
    q = extract_issue(
        [
            page(
                1,
                a,
                line("2期", 40, x=32, column=1),
                line("总第", 57, x=33, column=1),
                line("112期", 74, x=34, column=1),
            )
        ]
    )
    assert q["year"] == "2026" and q["issue"] == "2" and q["total_issue"] == "112"
    for b in (line("2期", 40, x=340, column=2), line("2期", 420), line("2期", 40, x=30, column=2)):
        data = extract_issue([page(1, a, b)])
        assert not data.get("year") and not data.get("issue")


def front(title="基层服务的范围与边界"):
    return [
        (40, 30, 11, "政治学研究"),
        (404, 30, 10, "2026年第"),
        (404, 46, 10, "5期"),
        (404, 62, 10, "总第"),
        (404, 78, 10, "241期"),
        (81, 141, 21, title),
        (238, 180, 15, "王甲  陈乙"),
        (43, 229, 12, "摘要：原刊文字。"),
        (43, 261, 12, "关键词：议题；过程"),
        (42, 352, 10, "DOI:10.5555/issue.2021.009"),
        (283, 789, 10, "92"),
    ]


@pytest.mark.parametrize("k", [1, 2])
def test_cover_and_article_margins_have_different_coordinates(tmp_path, k):
    path = tmp_path / "首发.pdf"
    covers = [["中国知网期刊网络首发", "收稿日期：2023-12-07", "网络首发日期：2024年6月6日"]]
    if k == 2:
        covers.append(["网络出版平台", "网络首发声明"])
    document(path, *covers, front(), ["下一页。", (283, 789, 11, "93")], ["末行。", (283, 789, 11, "94")])
    result = journal_pdf.extract(path)
    meta = result["fields"]
    assert not result["conflicts"]
    assert meta["title"] == "基层服务的范围与边界" and meta["author"] == "王甲、陈乙"
    assert meta["year"] == "2026" and meta["issue"] == "5" and meta["total_issue"] == "241"
    assert meta["received_date"] == "2023-12-07" and meta["online_date"] == "2024-06-06"
    assert meta["suggested_page_range"] == "92-94" and not meta.get("journal_page_range")
    assert meta["doi"] == "10.5555/issue.2021.009" and f"第{k + 1}页" in result["provenance"]["doi"]


def test_cover_does_not_authorize_reference_or_cross_column_doi():
    cover = page(1, line("期刊网络首发", 65))
    for other in (
        page(2, line("摘要：议题。", 188), line("参考文献", 344), line("DOI:10.9999/reference", 360)),
        page(2, line("摘要：议题。", 188), line("[1] doi:10.9999/other", 300)),
        page(2, line("一、介绍", 188), line("DOI:10.9999/other", 300)),
    ):
        assert not journal_pdf._doi_candidates([cover, other])
    assert not journal_pdf._doi_candidates(
        [page(1, line("参考文献", 140)), page(2, line("DOI:10.2222/not_this", 40))]
    )


def test_printed_doi_does_not_override_an_unresolved_cover():
    result = journal_pdf.parse_pages(
        [
            page(1, line("网络首发日期：2023-01-17", 25), line("DOI:10.1111/cover", 53)),
            page(2, line("摘要：论文。", 185), line("DOI:10.9999/body", 296)),
        ],
        2,
        "稿本.pdf",
        {},
    )
    assert set(result["conflicts"]["doi"]) == {"10.1111/cover", "10.9999/body"}
    assert not result["fields"].get("doi") and not result["fields"].get("year")


def test_v3_reuses_plain_complete_imprint_without_vectors(tmp_path, monkeypatch):
    with _isolated(tmp_path) as e:
        folder = e.config.theory_dir
        document(
            folder / "首发.pdf",
            ["中国知网 网络首发日期：2024-05-12"],
            front(),
            ["末页。", (288, 788, 11, "93")],
        )
        document(
            folder / "已完整.pdf",
            [
                (50, 34, 11, "《管理世界》2026年第9期"),
                (92, 130, 20, "条件和边界的再讨论"),
                (159, 155, 14, "周甲"),
                (40, 242, 10, "摘要：方法描述。"),
                (40, 267, 10, "关键词：复核"),
            ],
        )
        assert not e.sync_theory().errors
        store = e.theory_store
        with store._lock, store._conn:
            store._conn.execute("UPDATE journal_metadata SET parser_version=3")
        before = records(e)
        called = []
        old = journal_index.probe

        def measure(path, digest):
            called.append(path.name)
            return old(path, digest)

        monkeypatch.setattr(journal_index, "probe", measure)
        monkeypatch.setattr(e.embedder, "embed_documents", fail)
        monkeypatch.setattr(e, "_parse_chunk_embed_file", fail)
        result = e.sync_theory()
        assert not result.errors
        assert records(e) == before and result.bibliography_scanned == 1
        assert called == ["首发.pdf"]
        assert not e.sync_theory().bibliography_scanned and called == ["首发.pdf"]


def test_confirmed_external_value_manual_and_clear_all_survive_rebuild(app):
    e, p, client, api = app
    source_pdf = p.read_bytes()
    plan = api("preview", **source([record(volume="34", abstract="书目里的另一个版本。")]))
    fields = dict(
        title="人工题名",
        author="任甲、黄乙",
        year="2021",
        issue="3",
        volume=dict(mode="external", id=1),
        journal_page_range="11-17+20",
        venue="人工核实刊物",
        doi=dict(mode="clear"),
    )
    result = api("apply", preview_id=plan["preview_id"], confirmed=True, changes=[change(**fields)])
    assert result["fields"] == 8
    before = e.studio_store.bibliography_state(p.name)
    for force in (False, True):
        assert not e.sync_theory(force_reindex=force).errors
        assert e.studio_store.bibliography_state(p.name) == before and p.read_bytes() == source_pdf
        normal = bib(p)
        overview = bib(p, include_abstracts=True)
        assert len(overview["confirmed_fields"]) == 8 and not overview.get("doi")
        assert (
            overview["author"] == "任甲、黄乙" and overview["year"] == "2021" and overview["volume"] == "34"
        )
        assert overview["journal_page_range"] == "11-17+20" and "CSL" in overview["provenance"]["volume"]
        assert "print_alternatives" not in normal and not normal.get("conflicts")
        assert "2025" in overview["print_alternatives"]["year"]["values"]
        assert "书目里的另一个版本" not in str(overview)
        assert "秘密批注" not in str(overview)


@pytest.mark.parametrize(
    "value,year,volume,issue,total",
    [
        ("2024年第六期", "2024", None, "6", None),
        ("二〇二五年第十二卷第十期", "2025", "12", "10", None),
        ("二零二三年第二十一卷第十二期（总第96期）", "2023", "21", "12", "96"),
        ("总第十七期", None, None, None, "17"),
        ("第六期项目考核情况", None, None, None, None),
        ("首发于2023年第十二期", None, None, None, None),
    ],
)
def test_only_ordinal_captions_in_masthead(value, year, volume, issue, total):
    data = extract_issue([page(1, line("社会学研究", 25), line(value, 44))])
    assert [data.get(k) for k in ("year", "volume", "issue", "total_issue")] == [year, volume, issue, total]


def test_cross_year_cover_and_no_formal_issue_are_not_the_same(tmp_path):
    from paper_rag.bibliography import Bibliographies
    from tests.test_v27_compact_delivery import _tools
    import json

    with _isolated(tmp_path) as e:
        folder = e.config.theory_dir
        document(
            folder / "跨年.pdf",
            ["网络首发日期：2024-11-19"],
            [
                (40, 35, 11, "社会学评论"),
                (460, 35, 10, "2025 年 第"),
                (460, 52, 10, "3 期"),
                (460, 69, 10, "总第"),
                (460, 86, 10, "79期"),
                "摘要：登记按人次。",
                "关键词：口径",
            ],
        )
        document(
            folder / "待核.pdf",
            [
                (40, 35, 11, "政治学研究"),
                (462, 35, 11, "总第82期"),
                (60, 178, 11, "摘要：登记仍有例外。"),
                (60, 210, 11, "关键词：对象"),
                (60, 318, 10, "在线首发时间：2025-12-24"),
                (60, 341, 10, "收稿日期：2025-07-08"),
            ],
        )
        assert not e.sync_theory().errors
        file_names = ["跨年.pdf", "待核.pdf"]
        b = Bibliographies()
        a, y = b.run(e, "preview", dict(kb="theory", relative_paths=file_names))["rows"]
        assert a["current"]["year"] == "2025" and a["current"]["issue"] == "3"
        assert a["imprint"]["online_date"]["value"] == "2024-11-19"
        assert a["imprint"]["total_issue"]["value"] == "79"
        assert "第2页" in a["imprint"]["year"]["source"]
        assert "第1页" in a["imprint"]["online_date"]["source"]
        assert not y["current"]["year"] and not y["current"]["issue"]
        assert y["imprint"]["total_issue"]["value"] == "82"
        assert "刊年待核" in y["imprint"]["note"] and "当期期号待核" in y["imprint"]["note"]
        fn = _tools(None)["get_bibliography"]
        result = json.loads(fn(relative_paths=file_names, include_abstracts=True))
        assert "整期版" in result["entries"][0]["publication_note"]
        assert "刊年待核" in result["entries"][1]["publication_note"]
        assert not any("publication_note" in x for x in json.loads(fn(relative_paths=file_names))["entries"])
        assert not e.studio_store.bibliography_state("待核.pdf")


def test_unresolved_dates_isolate_only_conflicting_fields_from_batch_approval(app):
    e, p, client, api = app
    import json

    with e.theory_store._lock, e.theory_store._conn as db:
        raw = db.execute("SELECT payload FROM journal_metadata WHERE relative_path=?", (p.name,)).fetchone()[
            0
        ]
        old = json.loads(raw)
        for field in ("year", "issue"):
            old["fields"].pop(field, None)
            old["provenance"].pop(field, None)
        old["fields"]["total_issue"] = "82"
        old["provenance"]["total_issue"] = "PDF 第1页页眉"
        db.execute("UPDATE journal_metadata SET payload=? WHERE relative_path=?", (json.dumps(old), p.name))
    candidates = source([record(issued={"date-parts": [[2024]]}, issue="82")])
    result = api("preview", **candidates)
    row = result["rows"][0]
    (m,) = row["matches"]
    assert set(m["date_review"]) == {"year", "issue"}
    assert "year" not in m["safe"] and "issue" not in m["safe"]
    assert "doi" in m["safe"]
    saved = e.studio_store.bibliography_state(p.name)
    for key in ("year", "issue"):
        response = api(
            "apply",
            expected=400,
            preview_id=result["preview_id"],
            confirmed=True,
            changes=[change(**{key: dict(mode="safe", id=m["id"])})],
        )
        assert "error" in response and e.studio_store.bibliography_state(p.name) == saved
    preview = api("preview", **candidates)
    api(
        "apply",
        preview_id=preview["preview_id"],
        confirmed=True,
        changes=[change(year=dict(mode="manual", value="2026"), issue=dict(mode="manual", value="1"))],
    )
    approved = api("preview")["rows"][0]
    assert approved["current"]["year"] == "2026" and approved["current"]["issue"] == "1"
    assert approved["imprint"]["online_date"]["value"].startswith("2024")
